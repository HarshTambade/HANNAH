"""deb, snap and Flatpak: the commands that ask each source, and parsers for their output.

Every parser takes the text a tool prints with the exact arguments given here
(tests/fixtures holds real samples). Rows that don't fit the format are
skipped, never guessed at.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
from typing import Dict, List, Optional

from .. import syscmd

# Package ids, per source. A parameter must match one of these in full.
APT_ID = r"[a-z0-9][a-z0-9+.-]{1,62}"
SNAP_ID = r"[a-z0-9-]{2,40}"
FLATPAK_ID = r"[A-Za-z_][A-Za-z0-9_-]*(\.[A-Za-z_][A-Za-z0-9_-]*){2,}"
ID_PATTERNS = {"apt": APT_ID, "snap": SNAP_ID, "flatpak": FLATPAK_ID}
SEARCH_QUERY = r"[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63}"

DPKG_FORMAT = "${Package}\\t${Version}\\t${Architecture}\\t${db:Status-Abbrev}\\t${Priority}\\t${Essential}\\t${binary:Summary}\\n"
DPKG_LIST = ["dpkg-query", "-W", "-f=" + DPKG_FORMAT]
SNAP_LIST = ["snap", "list", "--unicode=never"]
FLATPAK_LIST = ["flatpak", "list", "--app", "--columns=application,name,version,origin,installation"]
SNAPD_SOCKET = "/run/snapd.socket"


def id_problem(source: str, package_id: str) -> Optional[str]:
    pattern = ID_PATTERNS.get(source)
    if pattern is None:
        return f"Unknown source {source!r}."
    if not isinstance(package_id, str) or len(package_id) > 255 or not re.fullmatch(pattern, package_id):
        return f"{package_id!r} isn't a valid {source} package id."
    if source == "snap" and (package_id.startswith("-") or package_id.endswith("-") or "--" in package_id or package_id.isdigit()):
        return f"{package_id!r} isn't a valid snap name."
    return None


# ---------------------------------------------------------------- deb

def parse_dpkg(text: str, installed_only: bool = True) -> List[dict]:
    rows = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 7 or not parts[0]:
            continue
        name, version, arch, status, priority, essential, summary = parts
        state = status.strip()
        installed = len(state) >= 2 and state[1] == "i"
        if installed_only and not installed:
            continue
        rows.append({"source": "deb", "id": name, "version": version, "arch": arch, "status": state,
                     "installed": installed, "priority": priority or None, "essential": essential.strip() == "yes",
                     "summary": summary})
    return rows


def dpkg_status_argv(package: str) -> List[str]:
    return ["dpkg-query", "-W", "-f=" + DPKG_FORMAT, "--", package]


def parse_apt_search(text: str, limit: int = 50) -> List[dict]:
    """`apt-cache search --names-only` prints "name - summary" per line."""
    rows = []
    for line in text.splitlines():
        name, sep, summary = line.partition(" - ")
        if sep and re.fullmatch(APT_ID, name.strip()):
            rows.append({"source": "apt", "id": name.strip(), "summary": summary.strip()})
        if len(rows) >= limit:
            break
    return rows


def parse_apt_simulation(text: str) -> Dict[str, List[dict]]:
    """`apt-get -s ...` lines: Inst name [old] (new suite [arch]) / Remv name [old] / Conf ..."""
    out: Dict[str, List[dict]] = {"install": [], "remove": [], "upgrade": []}
    pattern = re.compile(r"^(Inst|Remv|Purg)\s+(\S+)(?:\s+\[([^\]]*)\])?(?:\s+\((\S+)(?:\s+([^\[\)]*?))?(?:\s+\[([^\]]*)\])?\))?")
    for line in text.splitlines():
        match = pattern.match(line.strip())
        if not match:
            continue
        verb, name, old, new, suite, arch = match.groups()
        name = name.split(":", 1)[0]
        if verb in ("Remv", "Purg"):
            out["remove"].append({"id": name, "version": old})
        elif old:
            out["upgrade"].append({"id": name, "from": old, "to": new, "suite": (suite or "").strip() or None, "arch": arch})
        else:
            out["install"].append({"id": name, "version": new, "suite": (suite or "").strip() or None, "arch": arch})
    return out


# ---------------------------------------------------------------- snap

def _snap_table(text: str) -> List[Dict[str, str]]:
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines or not lines[0].startswith("Name"):
        return []
    header = lines[0].split()
    rows = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < len(header) - 1:
            continue
        if len(parts) > len(header):  # only the last column (Summary/Notes) may contain spaces
            parts = parts[:len(header) - 1] + [" ".join(parts[len(header) - 1:])]
        rows.append(dict(zip(header, parts)))
    return rows


def _publisher(value: str) -> tuple:
    verified = value.endswith("**") or value.endswith("*")
    return value.rstrip("*"), ("verified" if value.endswith("**") else "starred" if value.endswith("*") else "unproven")


def parse_snap_list(text: str) -> List[dict]:
    rows = []
    for row in _snap_table(text):
        publisher, validation = _publisher(row.get("Publisher", "-"))
        notes = [item for item in row.get("Notes", "-").split(",") if item and item != "-"]
        rows.append({"source": "snap", "id": row["Name"], "version": row.get("Version"), "revision": row.get("Rev"),
                     "channel": None if row.get("Tracking") in (None, "-") else row["Tracking"],
                     "publisher": publisher, "publisherValidation": validation, "notes": notes,
                     "disabled": "disabled" in notes, "kind": "base" if "base" in notes else "snapd" if "snapd" in notes else "app"})
    return rows


def parse_snap_find(text: str, limit: int = 50) -> List[dict]:
    rows = []
    for row in _snap_table(text):
        publisher, validation = _publisher(row.get("Publisher", "-"))
        rows.append({"source": "snap", "id": row["Name"], "version": row.get("Version"), "publisher": publisher,
                     "publisherValidation": validation, "summary": row.get("Summary", "")})
        if len(rows) >= limit:
            break
    return rows


def parse_snapd_snaps(body: dict) -> List[dict]:
    """The result of GET /v2/snaps (snapd REST API)."""
    if not isinstance(body, dict) or body.get("type") != "sync" or not isinstance(body.get("result"), list):
        raise ValueError("snapd didn't answer with a sync result")
    rows = []
    for snap in body["result"]:
        publisher = snap.get("publisher") or {}
        rows.append({"source": "snap", "id": snap.get("name"), "title": snap.get("title") or snap.get("name"),
                     "version": snap.get("version"), "revision": str(snap.get("revision", "")),
                     "channel": snap.get("tracking-channel") or snap.get("channel") or None,
                     "publisher": publisher.get("username"), "publisherValidation": publisher.get("validation", "unproven"),
                     "confinement": snap.get("confinement"), "kind": snap.get("type", "app"),
                     "disabled": snap.get("status") != "active", "summary": snap.get("summary", ""),
                     "desktopFiles": [app["desktop-file"] for app in snap.get("apps") or [] if app.get("desktop-file")]})
    return rows


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def snapd_get(path: str, socket_path: str = SNAPD_SOCKET, timeout: float = 10.0) -> dict:
    """GET a snapd REST endpoint over its Unix socket (http.client handles chunked replies)."""
    connection = _UnixHTTPConnection(socket_path, timeout)
    try:
        connection.request("GET", path, headers={"Accept": "application/json", "User-Agent": "hannah-os"})
        response = connection.getresponse()
        body = response.read(16 * 1024 * 1024 + 1)
        if len(body) > 16 * 1024 * 1024:
            raise ValueError("snapd's answer is too large")
        data = json.loads(body.decode("utf-8"))
        if response.status != 200:
            message = (data.get("result") or {}).get("message") if isinstance(data, dict) else None
            raise ValueError(f"snapd answered {response.status}: {message or response.reason}")
        return data
    finally:
        connection.close()


# ---------------------------------------------------------------- flatpak

def parse_flatpak_list(text: str) -> List[dict]:
    rows = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 5 or not re.fullmatch(FLATPAK_ID, parts[0]):
            continue
        app, name, version, origin, installation = parts
        rows.append({"source": "flatpak", "id": app, "name": name, "version": version or None,
                     "origin": origin, "installation": installation})
    return rows


FLATPAK_SEARCH_COLUMNS = "application,name,version,remotes,description"


def parse_flatpak_search(text: str, limit: int = 50) -> List[dict]:
    rows = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 5 or not re.fullmatch(FLATPAK_ID, parts[0]):
            continue
        app, name, version, remotes, description = parts
        rows.append({"source": "flatpak", "id": app, "name": name, "version": version or None,
                     "remotes": [item for item in remotes.split(",") if item], "summary": description})
        if len(rows) >= limit:
            break
    return rows


# ---------------------------------------------------------------- everything

def discover(runner: Optional[syscmd.Runner] = None, snapd_socket: str = SNAPD_SOCKET, desktop: bool = True,
             desktop_dirs: Optional[List[str]] = None, dpkg_info: str = "/var/lib/dpkg/info",
             home: Optional[str] = None) -> dict:
    """Everything installed, by source, with what couldn't be read said plainly."""
    from .desktop import deb_desktop_owners, desktop_entries

    run = runner or syscmd.runner()
    out: dict = {"deb": [], "snap": [], "flatpak": [], "desktop": [], "unavailable": {}}
    if run.which("dpkg-query"):
        result = run.run(DPKG_LIST, timeout=60)
        if result.returncode == 0:
            out["deb"] = parse_dpkg(result.stdout)
        else:
            out["unavailable"]["deb"] = result.stderr.strip()[:300] or "dpkg-query failed"
    else:
        out["unavailable"]["deb"] = "dpkg isn't installed"
    snaps = None
    if os.path.exists(snapd_socket):
        try:
            snaps = parse_snapd_snaps(snapd_get("/v2/snaps", snapd_socket))
        except (OSError, ValueError) as error:
            out.setdefault("notes", []).append(f"snapd's socket didn't answer ({error}); used the snap command")
    if snaps is None and run.which("snap"):
        result = run.run(SNAP_LIST, timeout=60)
        snaps = parse_snap_list(result.stdout) if result.returncode == 0 else None
    if snaps is None:
        out["unavailable"]["snap"] = "snapd isn't installed or isn't running"
    out["snap"] = snaps or []
    if run.which("flatpak"):
        result = run.run(FLATPAK_LIST, timeout=60)
        if result.returncode == 0:
            out["flatpak"] = parse_flatpak_list(result.stdout)
        else:
            out["unavailable"]["flatpak"] = result.stderr.strip()[:300] or "flatpak list failed"
    else:
        out["unavailable"]["flatpak"] = "flatpak isn't installed"
    if desktop:
        owners = deb_desktop_owners(dpkg_info)
        out["desktop"] = [entry.to_json() for entry in desktop_entries(desktop_dirs, owners, home=home)]
    return out
