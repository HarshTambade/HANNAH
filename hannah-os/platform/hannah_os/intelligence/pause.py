"""The global assistant pause: a per-user switch meant to stop HANNAH planning or running anything.

    hannah-os assistant pause [--reason TEXT]    (no panel switch runs this yet)
    hannah-os assistant resume
    hannah-os assistant status [--json]

The state is one file per user, $XDG_STATE_HOME/hannah/assistant-paused.json
(~/.local/state/hannah/..., the directory created 0700 when pause() makes it
(an existing directory keeps its mode), the file 0600; HANNAH_OS_PAUSE_FILE
moves it for tests). It lives in the state directory rather than the runtime
directory on purpose: a pause survives a reboot and is lifted only by resume.

While the file exists the assistant is paused. The pause is read from disk on
every check, so it takes effect at once without restarting anything, and the
check fails closed: a pause file that can't be read, isn't a regular file, or
belongs to someone else still counts as paused.

Where it is enforced today: only the hannah-os CLI (cli.py) checks it, before
ask, again before approve, and before a scheduled request runs, whether it
talks to the Intelligence Service or runs the pipeline in-process.
NOT enforced yet: the Intelligence Service itself (server.py's RPC handlers,
pipeline.py's Intelligence.ask and approve) doesn't call check(), so a request
from the HANNAH app or any other client of the service still plans and runs
while paused. Calling check() at the top of Intelligence.ask and approve is
pending with the pipeline/server owner; until then the pause must not be
described as stopping everything.
"""
from __future__ import annotations

import json
import os
import re
import stat
import time
from typing import Optional

MAX_REASON = 200


class AssistantPaused(Exception):
    """Raised by check() while the assistant is paused."""

    code = "paused"

    def __init__(self, state: dict):
        self.state = state
        reason = f" ({state['reason']})" if state.get("reason") else ""
        super().__init__(f"HANNAH is paused{reason}. Nothing is planned or run here until you resume it "
                         "(hannah-os assistant resume).")


def state_home() -> str:
    return os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")


def default_path() -> str:
    return os.environ.get("HANNAH_OS_PAUSE_FILE") or os.path.join(state_home(), "hannah", "assistant-paused.json")


def _clean_reason(reason: Optional[str]) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(reason or "")).strip()
    return text[:MAX_REASON]


def status(path: Optional[str] = None) -> dict:
    """{"paused", "reason", "since", "by", "path"}; paused is True whenever the file is there, even unreadable."""
    path = path or default_path()
    out = {"paused": False, "reason": None, "since": None, "by": None, "path": path}
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return out
    except OSError as error:
        return {**out, "paused": True, "reason": f"the pause file can't be checked ({error.strerror})"}
    out["paused"] = True
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        out["reason"] = "the pause file isn't a regular file of yours; remove it to resume"
        return out
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, encoding="utf-8") as handle:
            data = json.loads(handle.read(65536) or "{}")
    except (OSError, ValueError, UnicodeDecodeError):
        out["reason"] = "the pause file can't be read; resume to clear it"
        return out
    if isinstance(data, dict):
        out["reason"] = _clean_reason(data.get("reason")) or None
        out["since"] = data.get("since") if isinstance(data.get("since"), (int, float)) else None
        out["by"] = data.get("by") if isinstance(data.get("by"), str) else None
    return out


def is_paused(path: Optional[str] = None) -> bool:
    return status(path)["paused"]


def check(path: Optional[str] = None) -> None:
    """Raise AssistantPaused while paused (meant for the top of Intelligence.ask and approve; not called there yet)."""
    state = status(path)
    if state["paused"]:
        raise AssistantPaused(state)


def pause(reason: Optional[str] = None, path: Optional[str] = None, by: str = "user", now: Optional[float] = None) -> dict:
    """Pause the assistant (again, with a new reason, when it already is). Written atomically, 0600."""
    path = path or default_path()
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, mode=0o700, exist_ok=True)
    data = {"paused": True, "reason": _clean_reason(reason) or None, "since": time.time() if now is None else now,
            "by": _clean_reason(by)[:32] or "user"}
    temp = os.path.join(folder, f".{os.path.basename(path)}.{os.getpid()}.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, json.dumps(data, sort_keys=True).encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(temp, 0o600)
    os.replace(temp, path)
    return status(path)


def resume(path: Optional[str] = None) -> dict:
    """Lift the pause. Resuming when not paused is fine."""
    path = path or default_path()
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    return status(path)
