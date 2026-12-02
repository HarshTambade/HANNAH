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


# ---------------------------------------------------------------- where a package comes from

# The sources HANNAH installs from without question. Anything else (a PPA, a third-party apt
# repository, a Flatpak remote other than Flathub, or a "flathub" remote that points somewhere
# else) is unverified: apps.install refuses it, and apps.info says so.
FLATHUB_URL = "https://dl.flathub.org/repo/"
VERIFIED_FLATPAK_REMOTES = {"flathub": FLATHUB_URL}
OFFICIAL_APT_HOSTS = ("archive.ubuntu.com", "security.ubuntu.com", "ports.ubuntu.com", "snapshot.ubuntu.com",
                      "deb.debian.org", "security.debian.org", "packages.ros.org")
FLATPAK_REMOTES = ["flatpak", "remotes", "--system", "--columns=name,url"]


def apt_policy_argv(package: str) -> List[str]:
    return ["apt-cache", "policy", "--", package]


def apt_show_argv(package: str) -> List[str]:
    return ["apt-cache", "show", "--no-all-versions", "--", package]


def _host(url: str) -> str:
    match = re.match(r"^[a-z][a-z0-9+.-]*://(?:[^@/]*@)?([^/:]+)", url or "", re.IGNORECASE)
    return match.group(1).lower() if match else ""


def apt_origin_verified(url: str) -> bool:
    """An official archive (Ubuntu, Debian, or the ROS archive the robot edition adds). A PPA never is."""
    host = _host(url)
    if not host or host.endswith("launchpadcontent.net") or host.endswith("launchpad.net"):
        return False
    return any(host == official or host.endswith("." + official) for official in OFFICIAL_APT_HOSTS)


def parse_apt_policy(text: str) -> dict:
    """`apt-cache policy -- NAME`: the installed and candidate versions and where each version comes from."""
    out: dict = {"installed": None, "candidate": None, "versions": []}
    current: Optional[dict] = None
    for line in text.splitlines():
        stripped = line.strip()
        for label in ("Installed", "Candidate"):
            if stripped.startswith(label + ":"):
                value = stripped.split(":", 1)[1].strip()
                out[label.lower()] = None if value in ("(none)", "") else value
                break
        else:
            if not stripped or stripped.endswith(":") or stripped.startswith("Version table"):
                continue
            tokens = stripped.split()
            marker = tokens[0] == "***"
            if marker:
                tokens = tokens[1:]
            if len(tokens) >= 2 and (tokens[1].startswith("/") or "://" in tokens[1]) and re.fullmatch(r"-?\d+", tokens[0]):
                if current is None:
                    continue
                url = tokens[1]
                local = url.startswith("/")
                current["origins"].append({"priority": int(tokens[0]), "url": url, "suite": tokens[2] if len(tokens) > 2 else None,
                                           "local": local, "verified": local or apt_origin_verified(url),
                                           "ppa": "launchpad" in _host(url)})
            elif len(tokens) == 2 and re.fullmatch(r"-?\d+", tokens[1]):
                current = {"version": tokens[0], "priority": int(tokens[1]), "installed": marker, "origins": []}
                out["versions"].append(current)
    return out


def parse_apt_policies(text: str) -> Dict[str, dict]:
    """`apt-cache policy -- A B C`: one parse_apt_policy result per package, keyed by name (":arch" dropped)."""
    blocks: Dict[str, List[str]] = {}
    current: Optional[List[str]] = None
    for line in text.splitlines():
        if line and not line[0].isspace() and line.rstrip().endswith(":"):
            current = blocks.setdefault(line.rstrip()[:-1].split(":", 1)[0], [])
        elif current is not None:
            current.append(line)
    return {name: parse_apt_policy("\n".join(lines)) for name, lines in blocks.items()}


def apt_simulate_install_argv(package: str) -> List[str]:
    """What `apt-get install` would do, without root and without changing anything."""
    return ["apt-get", "-s", "-q", "install", "--no-install-recommends", "--", package]


def apt_candidate_origins(policy: dict) -> List[dict]:
    """Where the version apt would install comes from (the local dpkg status line left out)."""
    for version in policy.get("versions") or []:
        if version["version"] == policy.get("candidate"):
            return [origin for origin in version["origins"] if not origin["local"]]
    return []


def apt_source_problem(package: str, policy: dict) -> Optional[str]:
    """Why installing this deb would use an unverified source, or None when it comes from an official archive."""
    if policy.get("candidate") is None:
        return f"apt has no installable version of {package}."
    origins = apt_candidate_origins(policy)
    if not origins:
        if policy.get("installed") == policy.get("candidate"):
            return None
        return f"apt can't say where {package} {policy['candidate']} would come from."
    if any(origin["verified"] for origin in origins):
        return None
    bad = origins[0]["url"]
    kind = "a PPA" if any(origin["ppa"] for origin in origins) else "a repository that isn't an official archive"
    return f"{package} {policy['candidate']} would come from {kind} ({bad}); HANNAH only installs from verified sources."


def parse_deb822(text: str) -> Dict[str, str]:
    """The first stanza of `apt-cache show` (deb822); continuation lines are joined with newlines."""
    fields: Dict[str, str] = {}
    key = None
    for line in text.splitlines():
        if not line.strip():
            if fields:
                break
            continue
        if line[:1] in (" ", "\t") and key:
            fields[key] += "\n" + ("" if line.strip() == "." else line.strip())
            continue
        name, sep, value = line.partition(":")
        if not sep or not re.fullmatch(r"[A-Za-z0-9-]+", name):
            key = None
            continue
        key = name
        fields[key] = value.strip()
    return fields


def _int(value: Optional[str]) -> Optional[int]:
    return int(value) if value and value.strip().isdigit() else None


def parse_apt_show(text: str) -> Optional[dict]:
    fields = parse_deb822(text)
    if not fields.get("Package"):
        return None
    summary, _, body = fields.get("Description", "").partition("\n")
    installed_kib = _int(fields.get("Installed-Size"))
    return {"id": fields["Package"], "version": fields.get("Version"), "architecture": fields.get("Architecture"),
            "section": fields.get("Section"), "priority": fields.get("Priority"), "origin": fields.get("Origin"),
            "maintainer": fields.get("Maintainer"), "homepage": fields.get("Homepage"), "summary": summary.strip(),
            "description": body.strip() or None,
            "installedSizeBytes": installed_kib * 1024 if installed_kib is not None else None,
            "downloadSizeBytes": _int(fields.get("Size")),
            "depends": [item.strip() for item in fields.get("Depends", "").split(",") if item.strip()]}


def parse_copyright_licences(text: str) -> List[str]:
    """The License: names of a machine-readable debian/copyright file (DEP-5), once each; [] for free-form files."""
    if not re.match(r"^Format:", text.lstrip()):
        return []
    found: List[str] = []
    for line in text.splitlines():
        if line.startswith("License:"):
            name = line.split(":", 1)[1].strip()
            if name and name not in found:
                found.append(name)
    return found


_SIZE_UNITS = {"bytes": 1, "b": 1, "kb": 1000, "mb": 1000 ** 2, "gb": 1000 ** 3, "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3,
               "k": 1000, "m": 1000 ** 2, "g": 1000 ** 3}


def parse_human_size(value: Optional[str]) -> Optional[int]:
    """"412.3 MB", "412,3 MB" or "330MB" -> bytes (flatpak and snap print decimal units)."""
    match = re.fullmatch(r"\s*([\d.,]+)\s*([A-Za-z]+)\s*", value or "")
    if not match or match.group(2).lower() not in _SIZE_UNITS:
        return None
    try:
        number = float(match.group(1).replace(" ", "").replace(",", "."))
    except ValueError:
        return None
    return int(number * _SIZE_UNITS[match.group(2).lower()])


_FLATPAK_INFO_KEYS = ("ID", "Ref", "Arch", "Branch", "Version", "License", "Origin", "Collection", "Installation", "Installed",
                      "Download", "Runtime", "Sdk", "Commit", "Date", "Subject", "Parent", "Alt-id", "End-of-life",
                      "End-of-life-rebase")


def parse_flatpak_info(text: str) -> Optional[dict]:
    """`flatpak info` and `flatpak remote-info`: a "Name - summary" line, then "Key: value" lines."""
    fields: Dict[str, str] = {}
    title = None
    for line in text.splitlines():
        match = re.match(r"^\s*([A-Za-z][A-Za-z-]*):\s+(.*)$", line)
        if match and match.group(1) in _FLATPAK_INFO_KEYS:
            fields.setdefault(match.group(1), match.group(2).strip())
        elif line.strip() and title is None and not fields:
            title = line.strip()
    if not fields.get("ID") and not fields.get("Ref"):
        return None
    ref = fields.get("Ref", "")
    app_id = fields.get("ID") or (ref.split("/")[1] if ref.count("/") >= 3 else None)
    name, _, summary = (title or "").partition(" - ")
    return {"id": app_id, "ref": ref or None, "name": name.strip() or None, "summary": summary.strip() or None,
            "version": fields.get("Version"), "branch": fields.get("Branch"), "arch": fields.get("Arch"),
            "license": fields.get("License"), "origin": fields.get("Origin"), "collection": fields.get("Collection"),
            "installation": fields.get("Installation"), "runtime": fields.get("Runtime"), "sdk": fields.get("Sdk"),
            "installedSizeBytes": parse_human_size(fields.get("Installed")),
            "downloadSizeBytes": parse_human_size(fields.get("Download")),
            "date": fields.get("Date"), "endOfLife": fields.get("End-of-life")}


_BROAD_FILESYSTEMS = ("host", "host-os", "host-etc", "home", "~")


def parse_flatpak_permissions(text: str) -> dict:
    """`flatpak info --show-permissions`, or the metadata `flatpak remote-info --show-metadata` prints (a GKeyFile)."""
    out: dict = {"shared": [], "sockets": [], "devices": [], "features": [], "filesystems": [], "persistent": [],
                 "sessionBus": {}, "systemBus": {}, "environment": {}}
    group = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            group = line[1:-1]
            continue
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if group == "Context" and key in ("shared", "sockets", "devices", "features", "filesystems", "persistent"):
            out[key] = [item for item in value.split(";") if item]
        elif group == "Session Bus Policy":
            out["sessionBus"][key] = value
        elif group == "System Bus Policy":
            out["systemBus"][key] = value
        elif group == "Environment":
            out["environment"][key] = value
    out["broad"] = flatpak_permissions_broad(out)
    out["summary"] = flatpak_permission_words(out)
    return out


def flatpak_permissions_broad(perms: dict) -> bool:
    """More than the app's own sandbox: host or home files, every device, a whole bus, or a way out of the sandbox."""
    files = [item.partition(":")[0] for item in perms.get("filesystems", [])]
    return any(name in _BROAD_FILESYSTEMS for name in files) or "all" in perms.get("devices", []) \
        or any(item in ("session-bus", "system-bus") for item in perms.get("sockets", [])) \
        or perms.get("sessionBus", {}).get("org.freedesktop.Flatpak") == "talk"


_SOCKET_WORDS = {"x11": "Shows windows through X11, where it can see other X11 apps' input.", "fallback-x11": "Uses X11 when Wayland isn't there.",
                 "wayland": "Shows windows through Wayland.", "pulseaudio": "Plays and records sound.", "cups": "Prints.",
                 "pcsc": "Uses smart cards.", "gpg-agent": "Uses your GnuPG agent."}
_DEVICE_WORDS = {"dri": "Uses the graphics card.", "kvm": "Can run virtual machines (KVM).", "shm": "Uses shared memory.",
                 "input": "Reads input devices directly."}
_FILE_WORDS = {"host": "all your files and most of the system", "host-os": "the system's programs and libraries",
               "host-etc": "the system's configuration (/etc)", "home": "your whole home folder", "~": "your whole home folder"}


def flatpak_permission_words(perms: dict) -> List[str]:
    """Each permission in plain words, the ones that reach furthest first."""
    broad: List[str] = []
    words: List[str] = []
    for item in perms.get("filesystems", []):
        name, _, mode = item.partition(":")
        verb = "read" if mode == "ro" else "read and change"
        if name in _FILE_WORDS:
            broad.append(f"Can {verb} {_FILE_WORDS[name]}.")
        elif not name.startswith("!"):
            words.append(f"Can {verb} {name}.")
    for device in perms.get("devices", []):
        if device == "all":
            broad.append("Can use every device (cameras, USB, game controllers and more).")
        else:
            words.append(_DEVICE_WORDS.get(device, f"Uses the device {device}."))
    for name in perms.get("sockets", []):
        if name in ("session-bus", "system-bus"):
            broad.append(f"Can talk to every service on the {name.split('-')[0]} bus.")
        elif name == "ssh-auth":
            broad.append("Can use your SSH keys through ssh-agent.")
        else:
            words.append(_SOCKET_WORDS.get(name, f"Uses {name}."))
    if "network" in perms.get("shared", []):
        words.append("Uses the network.")
    if perms.get("sessionBus", {}).get("org.freedesktop.Flatpak") == "talk":
        broad.append("Can start commands outside its sandbox (org.freedesktop.Flatpak).")
    for name, policy in sorted(perms.get("systemBus", {}).items()):
        if policy in ("talk", "own"):
            broad.append(f"Can {policy} to {name} on the system bus.")
    return broad + words


def parse_flatpak_remotes(text: str) -> Dict[str, str]:
    """`flatpak remotes --columns=name,url`: remote name -> URL."""
    out: Dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and re.fullmatch(r"[A-Za-z0-9._-]+", parts[0].strip()):
            out[parts[0].strip()] = parts[1].strip()
    return out


def flatpak_remote_problem(remote: str, remotes: Dict[str, str]) -> Optional[str]:
    """Why this remote isn't a verified source, or None. `remotes` is what the system has configured (name -> URL)."""
    expected = VERIFIED_FLATPAK_REMOTES.get(remote)
    if expected is None:
        return f"The Flatpak remote {remote!r} isn't a verified source (only Flathub is)."
    configured = remotes.get(remote)
    if configured is not None and configured.rstrip("/") != expected.rstrip("/"):
        return f"The Flatpak remote {remote!r} on this computer points to {configured}, not {expected}; HANNAH won't install from it."
    return None


def parse_snap_info(text: str) -> Optional[dict]:
    """`snap info NAME`: its top-level "key: value" lines (the channel and description blocks are skipped)."""
    fields: Dict[str, str] = {}
    for line in text.splitlines():
        if not line or line[0] in (" ", "\t"):
            continue
        key, sep, value = line.partition(":")
        if sep and re.fullmatch(r"[a-z-]+", key):
            fields.setdefault(key, value.strip())
    if not fields.get("name"):
        return None
    raw_publisher = re.sub(r"\s*\(.*\)$", "", fields.get("publisher", "")).replace("✓", "**").replace("✪", "*")
    publisher, validation = _publisher(raw_publisher)
    match = re.match(r"^(\S+)\s+\((\d+)\)\s+(\S+)", fields.get("installed", ""))
    return {"id": fields["name"], "summary": fields.get("summary"), "publisher": publisher or None,
            "publisherValidation": validation, "license": None if fields.get("license") in (None, "", "unset") else fields["license"],
            "storeUrl": fields.get("store-url"), "contact": fields.get("contact"),
            "version": match.group(1) if match else None, "revision": match.group(2) if match else None,
            "installedSizeBytes": parse_human_size(match.group(3)) if match else None,
            "tracking": fields.get("tracking"), "installed": bool(match)}
