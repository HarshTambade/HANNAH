"""Desktop entries (freedesktop Desktop Entry Specification 1.5), linked to their packages.

Only the [Desktop Entry] group is read, and only the keys HANNAH shows: Name,
Exec, Icon, NoDisplay, Hidden, Categories, Type, plus X-Flatpak and
X-SnapInstanceName, which name the package. Localised keys (Name[de]) are
ignored; the plain key is the fallback the spec requires anyway.

Search order is the spec's: $XDG_DATA_HOME, then each of $XDG_DATA_DIRS. The
first entry with a given desktop-file id wins (an entry in ~/.local/share
overrides the system's). Snap and Flatpak export directories are added when
the session's XDG_DATA_DIRS doesn't already contain them, because the broker
and services don't run with a login session's environment.
"""
from __future__ import annotations

import glob
import os
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Optional

SNAP_DESKTOP_DIR = "/var/lib/snapd/desktop"
FLATPAK_SYSTEM_EXPORTS = "/var/lib/flatpak/exports/share"
MAX_ENTRY_BYTES = 256 * 1024


@dataclass
class DesktopEntry:
    id: str                       # desktop-file id: path below applications/, "/" replaced by "-"
    path: str
    name: str
    exec: str = ""
    icon: str = ""
    categories: List[str] = field(default_factory=list)
    no_display: bool = False
    hidden: bool = False
    source: str = "unknown"       # deb | snap | flatpak | local | unknown
    package: Optional[str] = None

    def to_json(self) -> dict:
        return asdict(self)


def _unescape(value: str) -> str:
    out, i = [], 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append({"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}.get(nxt, "\\" + nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_desktop_entry(text: str) -> Optional[Dict[str, str]]:
    """The [Desktop Entry] group as a dict, or None when the file has none."""
    group, values, seen = None, {}, False
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            group = line[1:-1]
            seen = seen or group == "Desktop Entry"
            continue
        if group != "Desktop Entry" or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if "[" in key:            # localised variant
            continue
        values.setdefault(key, _unescape(value.strip()))
    return values if seen else None


def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() == "true"


def data_dirs(environ: Optional[Dict[str, str]] = None, home: Optional[str] = None) -> List[str]:
    env = os.environ if environ is None else environ
    home = home or env.get("HOME") or os.path.expanduser("~")
    first = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    rest = [item for item in (env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if item]
    for extra in (os.path.join(home, ".local/share/flatpak/exports/share"), FLATPAK_SYSTEM_EXPORTS, SNAP_DESKTOP_DIR):
        if extra not in rest:
            rest.append(extra)
    ordered: List[str] = []
    for item in [first] + rest:
        if item not in ordered:
            ordered.append(item)
    return ordered


def deb_desktop_owners(info_dir: str = "/var/lib/dpkg/info") -> Dict[str, str]:
    """Map every .desktop file dpkg installed to the package that owns it."""
    owners: Dict[str, str] = {}
    for listing in glob.glob(os.path.join(info_dir, "*.list")):
        package = os.path.basename(listing)[:-5].split(":", 1)[0]
        try:
            with open(listing, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    line = line.rstrip("\n")
                    if line.endswith(".desktop") and "/applications/" in line:
                        owners[line] = package
        except OSError:
            continue
    return owners


def _link(path: str, values: Dict[str, str], applications_root: str, owners: Dict[str, str], home: str) -> tuple:
    if values.get("X-Flatpak"):
        return "flatpak", values["X-Flatpak"]
    if values.get("X-SnapInstanceName"):
        return "snap", values["X-SnapInstanceName"]
    if "/snapd/desktop/" in applications_root:
        return "snap", os.path.basename(path).split("_", 1)[0]
    if "/flatpak/exports/" in applications_root:
        return "flatpak", os.path.basename(path)[: -len(".desktop")]
    if path in owners:
        return "deb", owners[path]
    real = os.path.realpath(path)
    if real in owners:
        return "deb", owners[real]
    if path.startswith(home + os.sep) or path.startswith("/usr/local/"):
        return "local", None
    return "unknown", None


def desktop_entries(dirs: Optional[Iterable[str]] = None, owners: Optional[Dict[str, str]] = None,
                    home: Optional[str] = None, include_hidden: bool = False) -> List[DesktopEntry]:
    home = home or os.path.expanduser("~")
    dirs = list(dirs) if dirs is not None else data_dirs(home=home)
    owners = deb_desktop_owners() if owners is None else owners
    found: Dict[str, DesktopEntry] = {}
    for base in dirs:
        root = os.path.join(base, "applications")
        if not os.path.isdir(root):
            continue
        for folder, _subdirs, files in os.walk(root):
            for name in sorted(files):
                if not name.endswith(".desktop"):
                    continue
                path = os.path.join(folder, name)
                entry_id = os.path.relpath(path, root).replace(os.sep, "-")
                if entry_id in found:
                    continue
                try:
                    if os.path.getsize(path) > MAX_ENTRY_BYTES:
                        continue
                    with open(path, encoding="utf-8", errors="replace") as handle:
                        values = parse_desktop_entry(handle.read())
                except OSError:
                    continue
                if values is None or values.get("Type", "Application") != "Application" or not values.get("Name"):
                    continue
                source, package = _link(path, values, root, owners, home)
                entry = DesktopEntry(
                    id=entry_id, path=path, name=values["Name"], exec=values.get("Exec", ""), icon=values.get("Icon", ""),
                    categories=[item for item in values.get("Categories", "").split(";") if item],
                    no_display=_truthy(values.get("NoDisplay")), hidden=_truthy(values.get("Hidden")),
                    source=source, package=package,
                )
                found[entry_id] = entry   # a Hidden entry still shadows lower ones, as the spec says
    entries = sorted(found.values(), key=lambda item: item.name.lower())
    if not include_hidden:
        entries = [item for item in entries if not item.hidden]
    return entries
