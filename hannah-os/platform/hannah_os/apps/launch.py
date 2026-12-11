"""apps.launch: open an installed application in the person's own desktop session.

Where it runs, and why not in the broker
----------------------------------------
apps.launch is in the action registry (catalog/apps.py), so the planners, the
broker's catalog and the app all see one description of it: risk "user",
parameter {desktop_id}. But it is registered with runs_as="never", so the
broker refuses to run it. The broker can't start an app in a session:

- it runs as a system service; even dropped to the caller's uid (runs_as=
  "caller") the process would live in hannah-broker.service's cgroup and die
  with it, not in the person's session;
- its scrubbed environment has the session bus but no WAYLAND_DISPLAY or
  DISPLAY, so a GUI app has no screen to open on;
- it waits for every command and captures stdout/stderr through pipes, which a
  launched app inherits and keeps open for as long as it runs.

So the per-user Intelligence Service (already running as that person, in their
session, with their environment) runs it: intelligence/pipeline.py hands a
plan step for apps.launch to Launcher.run instead of the broker, after the same
approval (plan hash and all) as any other step. That call is

- allowlisted: only a desktop-file id that resolves, right now, to an
  Application entry in the XDG data directories (desktop.py), not Hidden and
  not NoDisplay. It never takes a command line, an Exec line, arguments, URIs
  or environment from the caller; the argv is built here:
      gtk-launch <desktop-id>          (GLib launches the entry's own Exec)
      flatpak run <app-id>             (an entry Flatpak exported, X-Flatpak)
  wrapped in `systemd-run --user --scope` when it exists, so the app gets its
  own scope in the user manager rather than living in the service's cgroup;
- user risk only: it runs as the caller, never as root, and needs no polkit;
- audited: every attempt, allowed or refused, is appended to a hash-chained
  audit log of this user's session actions
  ($XDG_STATE_HOME/hannah/audit/session-actions.jsonl, audit.AuditLog) and
  logged to the journal through the service's logger.

"Done" here means the launcher was started and either exited 0 or is still
running a few seconds later; HANNAH doesn't watch for the window itself, and
the verification says so. None of this has been run on a real GNOME session
yet (this repository's tests use fakes): it is unverified on Linux.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .. import syscmd
from ..audit import AuditLog
from .desktop import DesktopEntry, data_dirs, desktop_entries
from .sources import FLATPAK_ID

log = logging.getLogger("hannah_os.apps.launch")
audit_log = logging.getLogger("hannah_os.apps.launch.audit")

ACTION_ID = "apps.launch"
# A desktop-file id: letters, digits and . _ - + only (no "/", no leading "-"), ending in .desktop.
DESKTOP_ID = r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,200}\.desktop"
SESSION_ENV_KEYS = ("WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE",
                    "XDG_SESSION_DESKTOP", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "DESKTOP_SESSION")
WAIT_SECONDS = 3.0

Spawn = Callable[[List[str], Dict[str, str], float], Tuple[Optional[int], str]]


def id_problem(desktop_id: object) -> Optional[str]:
    if not isinstance(desktop_id, str) or not re.fullmatch(DESKTOP_ID, desktop_id) or ".." in desktop_id:
        return f"{str(desktop_id)[:80]!r} isn't a desktop-file id (like org.gnome.TextEditor.desktop)."
    return None


def resolve(desktop_id: str, dirs: Optional[Sequence[str]] = None, home: Optional[str] = None) -> Tuple[Optional[DesktopEntry], Optional[str]]:
    """The installed, visible Application entry with this id, or (None, why not)."""
    problem = id_problem(desktop_id)
    if problem:
        return None, problem
    home = home or os.path.expanduser("~")
    search = list(dirs) if dirs is not None else data_dirs(home=home)
    entries = desktop_entries(search, owners={}, home=home, include_hidden=True)
    entry = next((item for item in entries if item.id == desktop_id), None)
    if entry is None:
        return None, f"No installed application has the desktop entry {desktop_id}."
    if entry.hidden:
        return None, f"{desktop_id} is hidden (Hidden=true), so it isn't offered to open."
    if entry.no_display:
        return None, f"{desktop_id} isn't an app you open from the launcher (NoDisplay=true)."
    return entry, None


def command(entry: DesktopEntry) -> List[str]:
    """The argv that opens this entry. Built from the resolved entry only, never from anything a caller sent."""
    if entry.source == "flatpak" and entry.package and re.fullmatch(FLATPAK_ID, entry.package):
        return ["flatpak", "run", entry.package]
    return ["gtk-launch", entry.id]


def scoped(argv: List[str], desktop_id: str, which: Callable[[str], Optional[str]]) -> List[str]:
    if not which("systemd-run"):
        return argv
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", desktop_id[: -len(".desktop")])[:80]
    unit = f"app-hannah-{stem}-{uuid.uuid4().hex[:8]}"
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--unit={unit}", "--", *argv]


def session_environment(base: Optional[Dict[str, str]] = None, runner: Optional[syscmd.Runner] = None) -> Dict[str, str]:
    """The service's environment, with the display variables from the user manager when the service lacks them."""
    env = dict(os.environ if base is None else base)
    if env.get("WAYLAND_DISPLAY") or env.get("DISPLAY"):
        return env
    run = runner or syscmd.runner()
    if not run.which("systemctl"):
        return env
    result = run.run(["systemctl", "--user", "show-environment"], timeout=10)
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            key, sep, value = line.partition("=")
            if sep and key in SESSION_ENV_KEYS and key not in env:
                env[key] = value
    return env


def default_spawn(argv: List[str], env: Dict[str, str], wait: float) -> Tuple[Optional[int], str]:
    """Start argv in a new session without pipes the app could hold open; (exit status or None if still running, stderr)."""
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors, env=env,
                                       close_fds=True, start_new_session=True, shell=False, cwd=env.get("HOME") or "/")
        except FileNotFoundError:
            return 127, f"{argv[0]} isn't installed."
        except OSError as error:
            return 126, f"{argv[0]} couldn't be started: {error.strerror}."
        try:
            code: Optional[int] = process.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            code = None
        errors.seek(0)
        return code, errors.read(4096).decode("utf-8", "replace")


def default_audit_path() -> str:
    state = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(state, "hannah", "audit", "session-actions.jsonl")


class Launcher:
    """Runs apps.launch for the Intelligence Service, as the person it belongs to."""

    def __init__(self, audit_path: Optional[str] = None, spawn: Optional[Spawn] = None,
                 which: Optional[Callable[[str], Optional[str]]] = None, dirs: Optional[Sequence[str]] = None,
                 home: Optional[str] = None, environment: Optional[Dict[str, str]] = None, wait: float = WAIT_SECONDS):
        self.audit_path = audit_path or default_audit_path()
        self.spawn = spawn or default_spawn
        self.which = which or shutil.which
        self.dirs = dirs
        self.home = home
        self.environment = environment
        self.wait = wait
        self._audit: Optional[AuditLog] = None

    def check(self, params: dict) -> List[str]:
        """Schema and resolution problems (empty when the id names an installed, visible app)."""
        if not isinstance(params, dict) or set(params) != {"desktop_id"}:
            return ["apps.launch takes exactly {desktop_id}."]
        _entry, problem = resolve(params["desktop_id"], self.dirs, self.home)
        return [problem] if problem else []

    def _record(self, **fields) -> Optional[dict]:
        try:
            if self._audit is None:
                directory = os.path.dirname(self.audit_path)
                os.makedirs(directory, mode=0o700, exist_ok=True)
                self._audit = AuditLog(self.audit_path)
            record = self._audit.append("run", uid=os.getuid(), action=ACTION_ID, runs_as="session", **fields)
        except OSError as error:
            log.warning("the session audit log couldn't be written: %s", error)
            record = {"seq": None, **fields}
        audit_log.info(json.dumps(record, sort_keys=True, default=str))
        return record

    def run(self, params: dict, plan_hash: Optional[str] = None, request_id: Optional[str] = None) -> dict:
        """Same shape as BrokerLink.run: {ok, result, verification, error}. Never raises for a failed launch."""
        started = time.monotonic()
        base = {"params": params if isinstance(params, dict) else None, "plan_hash": plan_hash, "request_id": request_id}
        problems = self.check(params)
        entry = None
        if not problems:
            # Resolved once more for the run; the entry can have been removed since check() looked.
            entry, problem = resolve(params["desktop_id"], self.dirs, self.home)
            problems = [problem] if entry is None else []
        if problems:
            record = self._record(decision="denied", status="invalid-params", error=problems[0], **base)
            return {"ok": False, "result": None, "verification": None,
                    "error": {"code": "invalid-params", "message": problems[0], "data": {"auditSeq": record.get("seq")}}}
        argv = scoped(command(entry), entry.id, self.which)
        env = session_environment(self.environment)
        code, stderr = self.spawn(argv, env, self.wait)
        running = code is None
        ok = running or code == 0
        detail = (f"Started {entry.name} ({entry.id}) in your session"
                  + ("; it was still running after a few seconds." if running else "; the launcher finished without an error.")
                  + " HANNAH doesn't watch for the window itself.") if ok else \
            f"{argv[0]} exited with status {code}" + (f": {stderr.strip()[-300:]}" if stderr.strip() else ".")
        status = "done" if ok else "failed"
        record = self._record(decision="allowed", status=status, commands=[argv], returncodes=[code],
                              duration_ms=int((time.monotonic() - started) * 1000), error=None if ok else detail, **base)
        result = {"desktopId": entry.id, "name": entry.name, "source": entry.source, "package": entry.package,
                  "command": argv, "auditSeq": record.get("seq")}
        if not ok:
            return {"ok": False, "result": result, "verification": None, "error": {"code": "failed", "message": detail, "data": result}}
        return {"ok": True, "result": result, "verification": {"verified": True, "detail": detail, "observed": {"returncode": code}},
                "error": None}
