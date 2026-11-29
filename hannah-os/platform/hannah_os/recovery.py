"""Recovery: the boot entries, falling back to a known-good one, factory reset, and where data lives.

Boot counting
-------------
An image-based edition boots with systemd-boot. systemd-sysupdate installs each
new version's unified kernel image as EFI/Linux/<name>_<version>+3-0.efi: three
tries left, none done. systemd-boot counts a try down on every boot of that
entry; when the boot reaches boot-complete.target, systemd-bless-boot renames
the file without the counter and the entry is good. hannah-boot-check.service
(bootcheck.py) is required by boot-complete.target, so a boot where the broker
or a core service isn't running never completes, and after the last try
systemd-boot sorts the entry as bad and boots the previous one.

    good           no counter (blessed)
    indeterminate  tries left > 0 (new, still being tried)
    bad            0 tries left: systemd-boot skips it unless chosen by hand

rollback() makes the newest good entry other than the running one the default
(`bootctl set-default`), or the next boot's entry only (`bootctl set-oneshot`).

Data separation
---------------
LAYOUT below is the contract between the image, the updater and recovery:

    /usr            the OS image: read-only, replaced whole by an update, switched by rollback
    /etc            configuration: an overlay whose lower layer is the image's
                    /usr/share/factory/etc and whose upper layer lives on /var
                    (/var/lib/hannah/etc-overlay); systemd-tmpfiles copies missing
                    defaults from /usr/share/factory on every boot
    /etc/hannah     device configuration (edition.json, os.json, enrollment.json,
                    trusted publishers): kept across updates and rollback
    /home           user data: a link to /var/home on the var partition
    /var/lib        app and service data (apt-less editions: Flatpaks, snaps, HANNAH state)

An update or a rollback changes only which /usr (root slot and UKI) boots;
everything else is on the var partition and stays. A factory reset is the one
operation that erases the var partition: it is requested with
`systemctl start factory-reset.target` (systemd 258+; Ubuntu 26.04 has 259),
which sets the FactoryResetRequest EFI variable; on the next boot
systemd-repart empties the partitions marked FactoryReset=yes in
/usr/lib/repart.d (var, and with it /home and /etc's upper layer) and
re-creates them from the image's defaults. It needs confirm_text
"erase everything", typed, and an administrator's password every time.
"""
from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Optional

LAYOUT: Dict[str, dict] = {
    "/usr": {"role": "os-image", "writable": False, "survives": "replaced by updates, switched by rollback"},
    "/etc": {"role": "configuration", "writable": True, "survives": "updates and rollback; reset to /usr/share/factory/etc by factory reset"},
    "/etc/hannah": {"role": "device-configuration", "writable": True, "survives": "updates and rollback; erased by factory reset"},
    "/home": {"role": "user-data", "writable": True, "backing": "/var/home", "survives": "updates and rollback; erased by factory reset"},
    "/var/lib": {"role": "app-data", "writable": True, "survives": "updates and rollback; erased by factory reset"},
}
FACTORY_RESET_PHRASE = "erase everything"
FACTORY_RESET_TOOL = "/usr/lib/systemd/systemd-factory-reset"
LOADER_GUID = "4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"
EFIVARS = "/sys/firmware/efi/efivars"
ENTRY_ID = r"[A-Za-z0-9@._+-]{1,255}"
_COUNTER = re.compile(r"\+(\d+)(?:-(\d+))?(\.conf|\.efi)$")


def last_boot_file() -> str:
    from . import api
    return os.path.join(api.state_dir(), "last-boot.json")


# ---------------------------------------------------------------- bootctl

def parse_bootctl_list(text: str) -> List[dict]:
    data = json.loads(text or "[]")
    if not isinstance(data, list):
        raise ValueError("bootctl list didn't answer with a list")
    entries = []
    for item in data:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        left, done = item.get("triesLeft"), item.get("triesDone")
        if left is None and item.get("path"):
            match = _COUNTER.search(item["path"])
            if match:
                left, done = int(match.group(1)), int(match.group(2) or 0)
        state = "good" if left is None else ("bad" if left == 0 else "indeterminate")
        entries.append({
            "id": item["id"], "title": item.get("showTitle") or item.get("title") or item["id"], "type": item.get("type"),
            "version": item.get("version"), "sortKey": item.get("sortKey"), "path": item.get("path"),
            "triesLeft": left, "triesDone": done, "state": state,
            "isDefault": bool(item.get("isDefault")), "isSelected": bool(item.get("isSelected")),
            "isReported": bool(item.get("isReported")),
        })
    return entries


def parse_bootctl_status(text: str) -> dict:
    out: dict = {"features": {}, "values": {}}
    section = None
    for raw in text.splitlines():
        if not raw.strip():
            continue
        if not raw.startswith(" ") and raw.rstrip().endswith(":") and ":" not in raw.rstrip()[:-1]:
            section = raw.strip()[:-1]
            continue
        line = raw.strip()
        feature = re.match(r"^(?:Features:\s*)?([✓✗+-])\s+(.+)$", line)
        if feature and section == "Current Boot Loader":
            out["features"][feature.group(2).strip()] = feature.group(1) in ("✓", "+")
            continue
        key, sep, value = line.partition(":")
        if sep and key and len(key) < 40:
            out["values"].setdefault(f"{section}/{key.strip()}" if section else key.strip(), value.strip())
    values = out["values"]
    out["product"] = values.get("Current Boot Loader/Product")
    out["secureBoot"] = values.get("System/Secure Boot")
    out["firmware"] = values.get("System/Firmware")
    out["currentEntry"] = values.get("Current Boot Loader/Current Entry")
    out["defaultEntry"] = values.get("Default Boot Loader Entry/id")
    out["bootCounting"] = out["features"].get("Boot counting")
    return out


def _is_bootable_os_entry(entry: dict) -> bool:
    return entry["type"] in ("type1", "type2", None) and not entry["id"].startswith("auto-")


def rollback_target(entries: List[dict], wanted: Optional[str] = None) -> tuple:
    """(entry, problem). The newest good entry that isn't the running one, or `wanted` if it is fit."""
    from .updates import version_key

    current = next((e for e in entries if e["isSelected"]), None)
    if wanted is not None:
        entry = next((e for e in entries if e["id"] == wanted), None)
        if entry is None:
            return None, f"There is no boot entry {wanted!r}."
        if entry["state"] == "bad":
            return None, f"{wanted} has failed to boot ({entry['triesDone']} tries); choose another entry."
        if current is not None and entry["id"] == current["id"]:
            return None, f"{wanted} is the entry running now."
        return entry, None
    candidates = [e for e in entries if _is_bootable_os_entry(e) and e["state"] == "good" and not e["isSelected"]
                  and "recovery" not in e["id"].lower()]
    if not candidates:
        return None, "There is no other boot entry that is known to work."
    candidates.sort(key=lambda e: (version_key(e.get("version") or ""), e.get("sortKey") or "", e["id"]), reverse=True)
    if current is not None and current.get("version"):
        older = [e for e in candidates if version_key(e.get("version") or "") < version_key(current["version"])]
        if older:
            return older[0], None
    return candidates[0], None


def read_loader_variable(name: str, efivars: Optional[str] = None) -> Optional[str]:
    """A systemd-boot EFI variable (UTF-16LE after the 4 attribute bytes), e.g. LoaderEntryOneShot."""
    try:
        with open(os.path.join(efivars or EFIVARS, f"{name}-{LOADER_GUID}"), "rb") as handle:
            raw = handle.read()[4:]
    except OSError:
        return None
    return raw.decode("utf-16-le", errors="replace").rstrip("\0") or None


# ---------------------------------------------------------------- data layout

def parse_mountinfo(text: str) -> Dict[str, dict]:
    mounts: Dict[str, dict] = {}
    for line in text.splitlines():
        left, sep, right = line.partition(" - ")
        fields, rest = left.split(), right.split()
        if not sep or len(fields) < 6 or len(rest) < 2:
            continue
        point = fields[4].replace("\\040", " ")
        mounts[point] = {"device": fields[2], "root": fields[3], "options": fields[5].split(","), "fstype": rest[0], "source": rest[1]}
    return mounts


def layout_problems(mountinfo: str, image_based: bool, home_link: Optional[str]) -> List[str]:
    """What breaks the data-separation contract on this system (image-based editions only)."""
    if not image_based:
        return []
    mounts = parse_mountinfo(mountinfo)
    problems = []
    usr = mounts.get("/usr") or mounts.get("/")
    if usr is None or "ro" not in usr["options"]:
        problems.append("/usr isn't mounted read-only.")
    var = mounts.get("/var")
    if var is None:
        problems.append("/var isn't a separate mount, so user data wouldn't survive an update.")
    elif usr is not None and var["device"] == usr["device"]:
        problems.append("/var is on the same filesystem as the OS image.")
    if home_link not in ("var/home", "/var/home") and "/home" not in mounts:
        problems.append("/home isn't /var/home.")
    elif "/home" in mounts and var is not None and mounts["/home"]["device"] != var["device"]:
        problems.append("/home is mounted from somewhere other than the var partition.")
    return problems


def read_last_boot(path: Optional[str] = None) -> Optional[dict]:
    try:
        with open(path or last_boot_file(), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None
