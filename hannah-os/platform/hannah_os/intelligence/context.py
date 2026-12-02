"""Active-app context: which app and window the person is using, only when they said HANNAH may know.

The person turns sharing on and off with "Share active app with HANNAH" in
the HANNAH panel menu (the GNOME Shell extension hannah@os.hannah, see
hannah-os/adr/0012-desktop-alpha-shell-layer.md). The switch is stored in
$XDG_STATE_HOME/hannah/context-sharing.json (mode 0600), and it is off until
the person turns it on. While it is on the panel shows an indicator.

    context_snapshot(reader) -> {"shared": False}                      sharing off (the default)
                             -> {"shared": True, "appId": "org.gnome.Nautilus.desktop",
                                 "windowTitle": "Documents"}           sharing on
                             -> {"shared": True, "available": False,
                                 "reason": "..."}                      on, but nothing could be read

The reader is injected. In the image it is busctl_reader(), which reads the
extension's D-Bus properties (org.hannah.Shell, /org/hannah/Shell,
org.hannah.Shell.Context: FocusedAppId, FocusedWindowTitle). Tests pass a
fake. The reader is never called while sharing is off, so nothing about the
focused window is read at all in that state.

The switch file is trusted only when it is a regular file owned by this user
with no group or other permissions; anything else counts as "off".

Not wired yet: nothing in the platform calls context_snapshot() or
busctl_reader() today. The Intelligence Service (intelligence/server.py,
pipeline.py) does not attach this snapshot to requests, so the active-app
context the extension publishes reaches no part of HANNAH. Wiring it in, with
a test that a request carries {"shared": False} by default, is a follow-up
for the Intelligence Service; it is outside the GNOME package (P09) that
added this module.

The extension (hannah@os.hannah) watches the switch file and applies the same
rule (regular, owned by the user, no group/other bits), so set_sharing() here
and the panel switch stay in step.

While sharing is on, the D-Bus properties are readable by any client on the
person's session bus, not only by HANNAH: window titles can hold document
names or email subjects. The file check here protects only HANNAH's reader.

Not verified in a GNOME session: neither the extension nor busctl_reader has
run on a real GNOME 50 desktop. Only the logic here is unit-tested, with fakes.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
from typing import Any, Callable, Dict, Optional

MAX_FIELD = 200
STATE_NAME = "context-sharing.json"
BUS_NAME = "org.hannah.Shell"
OBJECT_PATH = "/org/hannah/Shell"
INTERFACE = "org.hannah.Shell.Context"

Reader = Callable[[], Optional[Dict[str, Any]]]


def state_home() -> str:
    return os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")


def state_path() -> str:
    return os.path.join(state_home(), "hannah", STATE_NAME)


def sharing_enabled(path: Optional[str] = None) -> bool:
    """True only when the person turned sharing on and the switch file is private to them."""
    path = path or state_path()
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        return False
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        return False
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("shareActiveApp") is True


def set_sharing(enabled: bool, path: Optional[str] = None) -> None:
    """Write the switch (0600, replaced atomically). The extension writes the same file from the panel."""
    path = path or state_path()
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"shareActiveApp": bool(enabled)}, handle)
            handle.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _clean(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = "".join(ch if ch.isprintable() else " " for ch in value).strip()
    return text[:MAX_FIELD]


def context_snapshot(reader: Reader, path: Optional[str] = None) -> Dict[str, Any]:
    """The focused app id and window title when sharing is on; {"shared": False} otherwise."""
    if not sharing_enabled(path):
        return {"shared": False}
    try:
        data = reader()
    except Exception as error:  # the reader talks to D-Bus or a fake; any failure means "unavailable"
        return {"shared": True, "available": False, "reason": f"could not read the active app: {error}"}
    if not isinstance(data, dict):
        return {"shared": True, "available": False, "reason": "the desktop reported no active app"}
    app_id, title = _clean(data.get("appId")), _clean(data.get("windowTitle"))
    if not app_id and not title:
        return {"shared": True, "available": False, "reason": "no window has focus"}
    return {"shared": True, "appId": app_id, "windowTitle": title}


def _busctl_property(run, name: str, timeout: float) -> str:
    argv = ["busctl", "--user", "--json=short", "get-property", BUS_NAME, OBJECT_PATH, INTERFACE, name]
    result = run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or "").strip() or f"busctl exited {result.returncode}")
    value = json.loads(result.stdout).get("data")
    return value if isinstance(value, str) else ""


def busctl_reader(run=subprocess.run, timeout: float = 2.0) -> Reader:
    """A reader for the extension's D-Bus properties, through busctl (an argument vector, never a shell)."""
    def read() -> Dict[str, str]:
        return {"appId": _busctl_property(run, "FocusedAppId", timeout),
                "windowTitle": _busctl_property(run, "FocusedWindowTitle", timeout)}
    return read
