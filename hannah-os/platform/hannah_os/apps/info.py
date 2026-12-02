"""One package, described before anyone installs, opens or removes it: apps.info.

For each source the facts come from the source's own tool, run with fixed
arguments (no shell, the id validated by sources.id_problem first):

    apt      apt-cache policy -- ID            installed/candidate version, the archive it comes from
             apt-cache show --no-all-versions -- ID   size, homepage, maintainer, summary
             /usr/share/doc/ID/copyright       licences, when it's installed and machine-readable
    flatpak  flatpak info ID                    (installed) version, origin remote, licence, size
             flatpak info --show-permissions ID         the sandbox permissions
             flatpak remote-info --system flathub ID   (not installed) the same from Flathub
             flatpak remote-info --system --show-metadata flathub ID   its permissions
             flatpak remotes --system --columns=name,url               is the remote really Flathub?
    snap     snap info --unicode=never -- ID    publisher and its validation, licence, version, size
             snap connections -- ID             (installed) the interfaces it is connected to

Anything a tool didn't say is left as None and named in "unknown"; nothing is
guessed. "verified" is True only for an official archive (apt), Flathub at its
real URL (flatpak) or the Snap Store; False for a PPA or any other source;
None when it couldn't be told.
"""
from __future__ import annotations

import os
import re
from typing import Dict, List, Optional

from .. import syscmd
from . import sources
from .desktop import data_dirs, deb_desktop_owners, desktop_entries

SOURCE_ALIASES = {"deb": "apt", "apt": "apt", "snap": "snap", "flatpak": "flatpak"}
DOC_DIR = "/usr/share/doc"
FIELDS = ("name", "summary", "version", "installedVersion", "origin", "originUrl", "license", "homepage",
          "installedSizeBytes", "downloadSizeBytes", "publisher")
DEB_NOTE = ("Debian packages aren't sandboxed: once installed, the program runs with all of your user's rights "
            "(and its install scripts run as root).")
SNAP_NOTE = "Snaps are confined by their interfaces; these are the ones connected now."


def normalize_source(source: str) -> Optional[str]:
    return SOURCE_ALIASES.get(source)


def _blank(source: str, package_id: str) -> dict:
    return {"source": source, "id": package_id, "installed": None, "verified": None, "sourceProblem": None,
            "permissions": None, "permissionsNote": None, "desktopEntries": [], "errors": {},
            **{field: None for field in FIELDS}}


def _finish(info: dict) -> dict:
    info["unknown"] = [field for field in FIELDS if info.get(field) is None]
    return info


def _tail(result) -> str:
    return (result.stderr or result.stdout or "").strip()[-300:] or f"{result.argv[0]} exited with status {result.returncode}"


def _apt(info: dict, package_id: str, run: syscmd.Runner, doc_dir: str) -> None:
    if not run.which("apt-cache"):
        info["errors"]["apt"] = "apt-cache isn't installed."
        return
    policy_result = run.run(sources.apt_policy_argv(package_id), timeout=60)
    policy = sources.parse_apt_policy(policy_result.stdout) if policy_result.returncode == 0 else None
    if policy is None or (policy["candidate"] is None and policy["installed"] is None and not policy["versions"]):
        info["errors"]["policy"] = _tail(policy_result) if policy_result.returncode else f"apt doesn't know {package_id}."
        info["installed"] = False if policy is not None else None
    else:
        info["installed"] = policy["installed"] is not None
        info["installedVersion"] = policy["installed"]
        info["version"] = policy["candidate"] or policy["installed"]
        origins = sources.apt_candidate_origins(policy)
        if origins:
            info["originUrl"] = origins[0]["url"] + (f" {origins[0]['suite']}" if origins[0]["suite"] else "")
        problem = sources.apt_source_problem(package_id, policy)
        info["sourceProblem"] = problem
        info["verified"] = None if (problem and "can't say" in problem) or policy["candidate"] is None else problem is None
        info["policy"] = policy["versions"]
    show_result = run.run(sources.apt_show_argv(package_id), timeout=60)
    shown = sources.parse_apt_show(show_result.stdout) if show_result.returncode == 0 else None
    if shown is None:
        info["errors"].setdefault("show", _tail(show_result) if show_result.returncode else f"apt has no description of {package_id}.")
    else:
        for key in ("summary", "homepage", "installedSizeBytes", "downloadSizeBytes", "origin"):
            info[key] = shown.get(key) if shown.get(key) not in ("", None) else info.get(key)
        info["version"] = info["version"] or shown["version"]
        info["name"] = shown["id"]
        info["maintainer"] = shown.get("maintainer")
        info["section"] = shown.get("section")
    if info["installed"]:
        path = os.path.join(doc_dir, package_id, "copyright")
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                licences = sources.parse_copyright_licences(handle.read(512 * 1024))
            info["license"] = ", ".join(licences) if licences else None
        except OSError:
            pass
    info["permissionsNote"] = DEB_NOTE


def _flatpak(info: dict, package_id: str, run: syscmd.Runner) -> None:
    if not run.which("flatpak"):
        info["errors"]["flatpak"] = "flatpak isn't installed."
        return
    remotes_result = run.run(sources.FLATPAK_REMOTES, timeout=30)
    remotes = sources.parse_flatpak_remotes(remotes_result.stdout) if remotes_result.returncode == 0 else {}
    installed = run.run(["flatpak", "info", package_id], timeout=30)
    details = sources.parse_flatpak_info(installed.stdout) if installed.returncode == 0 else None
    if details is not None:
        info["installed"] = True
        perms = run.run(["flatpak", "info", "--show-permissions", package_id], timeout=30)
        if perms.returncode == 0:
            info["permissions"] = sources.parse_flatpak_permissions(perms.stdout)
        else:
            info["errors"]["permissions"] = _tail(perms)
    else:
        info["installed"] = False
        remote = "flathub"
        remote_info = run.run(["flatpak", "remote-info", "--system", remote, package_id], timeout=60)
        details = sources.parse_flatpak_info(remote_info.stdout) if remote_info.returncode == 0 else None
        if details is None:
            info["errors"]["remote"] = _tail(remote_info) if remote_info.returncode else f"Flathub has no {package_id}."
        else:
            details["origin"] = details.get("origin") or remote
            metadata = run.run(["flatpak", "remote-info", "--system", "--show-metadata", remote, package_id], timeout=60)
            if metadata.returncode == 0:
                info["permissions"] = sources.parse_flatpak_permissions(metadata.stdout)
            else:
                info["errors"]["permissions"] = _tail(metadata)
    if details is not None:
        for key in ("name", "summary", "version", "license", "origin", "installedSizeBytes", "downloadSizeBytes"):
            info[key] = details.get(key)
        info["ref"] = details.get("ref")
        info["runtime"] = details.get("runtime")
        info["installation"] = details.get("installation")
        if info["installed"]:
            info["installedVersion"] = details.get("version")
        if details.get("endOfLife"):
            info["endOfLife"] = details["endOfLife"]
    if info["origin"]:
        info["originUrl"] = remotes.get(info["origin"])
        problem = sources.flatpak_remote_problem(info["origin"], remotes)
        info["sourceProblem"] = problem
        info["verified"] = problem is None


def parse_snap_connections(text: str) -> List[dict]:
    """`snap connections NAME`: Interface, Plug, Slot, Notes columns."""
    rows = []
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines or not lines[0].startswith("Interface"):
        return rows
    for line in lines[1:]:
        parts = line.split()
        if len(parts) >= 3:
            rows.append({"interface": parts[0], "plug": parts[1], "slot": None if parts[2] == "-" else parts[2],
                         "notes": None if len(parts) < 4 or parts[3] == "-" else " ".join(parts[3:])})
    return rows


def _snap(info: dict, package_id: str, run: syscmd.Runner) -> None:
    if not run.which("snap"):
        info["errors"]["snap"] = "snapd isn't installed."
        return
    result = run.run(["snap", "info", "--unicode=never", "--", package_id], timeout=60)
    details = sources.parse_snap_info(result.stdout) if result.returncode == 0 else None
    if details is None:
        info["errors"]["snap"] = _tail(result) if result.returncode else f"The Snap Store has no {package_id}."
        return
    info.update({"summary": details["summary"], "license": details["license"], "publisher": details["publisher"],
                 "publisherValidation": details["publisherValidation"], "installed": details["installed"],
                 "installedVersion": details["version"], "version": details["version"],
                 "installedSizeBytes": details["installedSizeBytes"], "name": details["id"],
                 "origin": "Snap Store", "originUrl": details["storeUrl"], "verified": True})
    if details["installed"]:
        connections = run.run(["snap", "connections", "--", package_id], timeout=30)
        if connections.returncode == 0:
            rows = parse_snap_connections(connections.stdout)
            info["permissions"] = {"interfaces": rows,
                                   "summary": [f"{row['interface']} ({'connected to ' + row['slot'] if row['slot'] else 'not connected'})" for row in rows]}
            info["permissionsNote"] = SNAP_NOTE
        else:
            info["errors"]["permissions"] = _tail(connections)


def _desktop(info: dict, desktop_dirs: Optional[List[str]], home: Optional[str], dpkg_info: str) -> None:
    owners = deb_desktop_owners(dpkg_info) if info["source"] == "apt" else {}
    wanted = {"apt": "deb", "snap": "snap", "flatpak": "flatpak"}[info["source"]]
    try:
        entries = desktop_entries(desktop_dirs if desktop_dirs is not None else data_dirs(home=home), owners, home=home)
    except OSError:
        return
    info["desktopEntries"] = [{"id": entry.id, "name": entry.name, "icon": entry.icon}
                              for entry in entries if entry.source == wanted and entry.package == info["id"] and not entry.no_display]


def package_info(source: str, package_id: str, runner: Optional[syscmd.Runner] = None, doc_dir: str = DOC_DIR,
                 desktop_dirs: Optional[List[str]] = None, home: Optional[str] = None,
                 dpkg_info: str = "/var/lib/dpkg/info") -> dict:
    """Everything known about one package. Raises ValueError for an unknown source or an invalid id."""
    normal = normalize_source(source)
    if normal is None:
        raise ValueError(f"Unknown source {source!r}.")
    problem = sources.id_problem(normal, package_id)
    if problem:
        raise ValueError(problem)
    run = runner or syscmd.runner()
    info = _blank(normal, package_id)
    {"apt": lambda: _apt(info, package_id, run, doc_dir), "flatpak": lambda: _flatpak(info, package_id, run),
     "snap": lambda: _snap(info, package_id, run)}[normal]()
    _desktop(info, desktop_dirs, home, dpkg_info)
    return _finish(info)


def summary(info: dict) -> Dict[str, object]:
    """What an approval card shows for a package: where it comes from and what it may do."""
    perms = info.get("permissions") if isinstance(info.get("permissions"), dict) else None
    return {"source": info.get("source"), "id": info.get("id"), "name": info.get("name"), "version": info.get("version"),
            "origin": info.get("origin"), "originUrl": info.get("originUrl"), "verified": info.get("verified"),
            "sourceProblem": info.get("sourceProblem"), "publisher": info.get("publisher"),
            "publisherValidation": info.get("publisherValidation"), "license": info.get("license"),
            "installedSizeBytes": info.get("installedSizeBytes"), "downloadSizeBytes": info.get("downloadSizeBytes"),
            "permissions": (perms or {}).get("summary") if perms else None,
            "broadPermissions": bool(perms.get("broad")) if perms and "broad" in perms else None,
            "permissionsNote": info.get("permissionsNote")}


def describe(info: dict) -> str:
    """One paragraph in plain words."""
    name = info.get("name") or info.get("id")
    parts = [f"{name} ({info.get('source')} {info.get('id')})"]
    if info.get("version"):
        parts.append(f"version {info['version']}")
    where = info.get("origin") or info.get("originUrl")
    if where:
        parts.append(f"from {where}" + (" (verified)" if info.get("verified") else " (NOT a verified source)" if info.get("verified") is False else ""))
    text = ", ".join(parts) + "."
    if info.get("installed") is not None:
        text += " Installed." if info["installed"] else " Not installed."
    perms = info.get("permissions")
    if isinstance(perms, dict) and perms.get("summary"):
        text += " Permissions: " + " ".join(perms["summary"][:12])
    elif info.get("permissionsNote"):
        text += " " + info["permissionsNote"]
    if info.get("sourceProblem"):
        text += " " + info["sourceProblem"]
    return re.sub(r"\s+", " ", text).strip()
