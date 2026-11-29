"""Updates: which method applies to this system, and reading each method's answers.

The edition file
----------------
/etc/hannah/edition.json is written by the image build (and by the installer
when it puts an image on a disk). It says what kind of HANNAH OS this is:

    {
      "edition": "desktop",        desktop | server | iot | edge | robot
      "image_based": true,         true: an A/B image updated by systemd-sysupdate;
                                   false: a package-based install updated with apt
      "version": "26.04.1",        the HANNAH OS release (IMAGE_VERSION in os-release on image-based editions)
      "base": "ubuntu-26.04",      optional: the Ubuntu release it is built on
      "channel": "stable",         optional: stable | beta | dev
      "installed_at": 1764400000,  optional: seconds since 1970, set by the installer
      "installed_to": "/dev/nvme0n1"  optional: set by the installer
    }

An example is in data/edition.example.json. A missing or unreadable file means
a package-based system (an Ubuntu install with HANNAH added), never an image.
HANNAH_OS_EDITION_FILE moves it for tests.

Methods
-------
image    systemd-sysupdate (A/B root partitions + a UKI with boot counting;
         transfers in /usr/lib/sysupdate.d). Check: `--json=short check-new`
         ({"available": version|null}, exit 0 in JSON mode) and `--json=short list`
         ({"current", "all", ...}). Apply: `update`; the new version runs after a
         reboot, and systemd-boot falls back to the old one if it never reaches
         boot-complete.target (bootcheck.py).
apt      `apt list --upgradable` (as of the last `apt update`, which Ubuntu's
         apt-daily timer runs) and `apt-get -s full-upgrade`; apply with
         `apt-get -y full-upgrade` (non-interactive, keeping changed config files).
Snaps (`snap refresh --list`) and Flatpaks (`flatpak remote-ls --updates`) are
checked on both, when installed.
"""
from __future__ import annotations

import json
import os
import re
from typing import List, Optional

EDITIONS = ("desktop", "server", "iot", "edge", "robot")
DEFAULT_EDITION_FILE = "/etc/hannah/edition.json"


def edition_file() -> str:
    return os.environ.get("HANNAH_OS_EDITION_FILE", DEFAULT_EDITION_FILE)


def read_edition(path: Optional[str] = None) -> dict:
    """The edition file, checked; a package-based default when it's missing or wrong."""
    path = path or edition_file()
    fallback = {"edition": "desktop", "image_based": False, "version": None, "source": "default"}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return fallback
    if not isinstance(data, dict) or data.get("edition") not in EDITIONS or not isinstance(data.get("image_based"), bool):
        return {**fallback, "problem": f"{path} isn't a valid edition file"}
    return {**data, "source": path}


def method(edition: Optional[dict] = None) -> str:
    return "image" if (edition or read_edition()).get("image_based") else "apt"


def os_release(path: str = "/etc/os-release") -> dict:
    values = {}
    for candidate in (path, "/usr/lib/os-release"):
        try:
            with open(candidate, encoding="utf-8") as handle:
                for line in handle:
                    if "=" in line and not line.lstrip().startswith("#"):
                        key, _, value = line.strip().partition("=")
                        values[key] = value.strip().strip('"').strip("'")
            return values
        except OSError:
            continue
    return values


def version_key(version: str) -> tuple:
    """Order versions like systemd's strverscmp_improved, closely enough for release ids: digit runs as numbers."""
    parts = re.findall(r"\d+|[A-Za-z]+|[~^]", version or "")
    key = []
    for part in parts:
        if part == "~":
            key.append((-1, 0, ""))
        elif part.isdigit():
            key.append((2, int(part), ""))
        else:
            key.append((1, 0, part))
    return tuple(key)


def newer(a: Optional[str], b: Optional[str]) -> bool:
    """Is version a newer than version b?"""
    if not a:
        return False
    if not b:
        return True
    return version_key(a) > version_key(b)


# ---------------------------------------------------------------- parsers

def parse_sysupdate_check_new(text: str) -> Optional[str]:
    data = json.loads(text or "{}")
    available = data.get("available") if isinstance(data, dict) else None
    return available if isinstance(available, str) and available else None


def parse_sysupdate_list(text: str) -> dict:
    data = json.loads(text or "{}")
    if not isinstance(data, dict):
        raise ValueError("systemd-sysupdate list didn't answer with an object")
    versions = [item for item in data.get("all") or [] if isinstance(item, str)]
    return {"current": data.get("current"), "versions": sorted(versions, key=version_key, reverse=True)}


_APT_LIST = re.compile(r"^(?P<name>[a-z0-9][a-z0-9+.-]*)/(?P<suites>\S+)\s+(?P<new>\S+)\s+(?P<arch>\S+)\s+\[upgradable from:\s+(?P<old>[^\]]+)\]")


def parse_apt_upgradable(text: str) -> List[dict]:
    rows = []
    for line in text.splitlines():
        match = _APT_LIST.match(line.strip())
        if match:
            rows.append({"id": match["name"], "from": match["old"].strip(), "to": match["new"],
                         "suites": match["suites"].split(","), "arch": match["arch"],
                         "security": any(s.endswith("-security") for s in match["suites"].split(","))})
    return rows


def parse_snap_refresh_list(text: str) -> List[dict]:
    from .apps.sources import _publisher, _snap_table

    rows = []
    for row in _snap_table(text):
        publisher, _ = _publisher(row.get("Publisher", "-"))
        rows.append({"id": row["Name"], "to": row.get("Version"), "revision": row.get("Rev"), "size": row.get("Size"), "publisher": publisher})
    return rows


def parse_flatpak_updates(text: str) -> List[dict]:
    rows = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) == 4 and "." in parts[0]:
            rows.append({"id": parts[0], "to": parts[1] or None, "branch": parts[2], "origin": parts[3]})
    return rows


def reboot_required_apt(flag: str = "/run/reboot-required", pkgs: str = "/run/reboot-required.pkgs") -> dict:
    required = os.path.exists(flag)
    packages = []
    if required:
        try:
            with open(pkgs, encoding="utf-8") as handle:
                packages = sorted({line.strip() for line in handle if line.strip()})
        except OSError:
            pass
    return {"required": required, "packages": packages}


def apt_lists_age(lists_dir: str = "/var/lib/apt/lists", now: Optional[float] = None) -> Optional[int]:
    import time

    try:
        newest = max((os.path.getmtime(os.path.join(lists_dir, name)) for name in os.listdir(lists_dir)
                      if name.endswith(("Release", "InRelease"))), default=None)
    except OSError:
        return None
    return None if newest is None else int((now or time.time()) - newest)
