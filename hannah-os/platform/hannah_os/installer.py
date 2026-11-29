"""python3 -m hannah_os.installer — put the running HANNAH OS live image on a disk.

    python3 -m hannah_os.installer --list
    python3 -m hannah_os.installer --disk /dev/nvme0n1 --confirm-erase /dev/nvme0n1 [--plan]

The disk is erased. It is refused when it is

- the disk this system booted from, or the disk holding the image being copied,
- a disk with any partition mounted (or used as swap),
- read-only, smaller than 32 GB, or not a whole disk (loop, ram, zram, rom, a partition),

and --confirm-erase must repeat the --disk path exactly.

Steps (every command goes through a syscmd.Runner, so --plan prints them and
runs nothing, and the tests check each argv):

1. systemd-repart --dry-run=no --empty=force --copy-from=<image> --definitions=/usr/lib/repart.d <disk>
   lays out the ESP, root slot A (copied from the image), the empty root
   slot B and the var partition, per the image's repart.d;
2. the new ESP is mounted and `bootctl install` puts systemd-boot on it and
   registers it with the firmware;
3. /etc/hannah/edition.json for the installed system is written into the var
   partition's /etc overlay (recovery.LAYOUT): image_based true, the version
   being installed, and when and where it was installed;
4. everything is unmounted and synced.

The image is /run/hannah-live.raw when the live system provides it, otherwise
the device the live system booted from.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Dict, List, Optional

from . import syscmd, updates

LSBLK_COLUMNS = "NAME,PATH,SIZE,TYPE,TRAN,RM,RO,MOUNTPOINTS,MODEL,SERIAL"
LSBLK = ["lsblk", "--json", "-b", "-o", LSBLK_COLUMNS]
PART_COLUMNS = "NAME,PATH,PARTTYPE,PARTLABEL,FSTYPE"
MIN_BYTES = 32 * 1000 ** 3
LIVE_IMAGE = "/run/hannah-live.raw"
DEFINITIONS = "/usr/lib/repart.d"
WORK = "/run/hannah-installer"
BOOT_MOUNTS = {"/", "/usr", "/boot", "/efi", "/boot/efi", "/run/live/medium", "/cdrom", "/run/initramfs/live", "/run/hannah-live", "/var"}
ESP_TYPE = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
VAR_TYPE = "4d21b016-b534-45c2-a9fb-5c16e091fd2d"
EDITION_IN_VAR = "lib/hannah/etc-overlay/upper/hannah/edition.json"


class InstallError(Exception):
    pass


def _bool(value) -> bool:
    return value is True or str(value).lower() in ("1", "true")


def _mounts(device: dict) -> List[str]:
    found = [m for m in (device.get("mountpoints") or []) if m]
    if device.get("mountpoint"):
        found.append(device["mountpoint"])
    for child in device.get("children") or []:
        found += _mounts(child)
    return found


def _paths(device: dict) -> List[str]:
    out = [device.get("path") or f"/dev/{device.get('name')}"]
    for child in device.get("children") or []:
        out += _paths(child)
    return out


def read_disks(runner: syscmd.Runner) -> List[dict]:
    result = runner.run(LSBLK, timeout=30)
    if result.returncode != 0:
        raise InstallError(f"lsblk failed: {result.stderr.strip()[:300]}")
    return json.loads(result.stdout or '{"blockdevices": []}').get("blockdevices", [])


def assess(devices: List[dict], copy_from: Optional[str] = None) -> List[dict]:
    """Every top-level block device with the reasons it can't be installed to (empty: it can)."""
    out = []
    for device in devices:
        path = device.get("path") or f"/dev/{device.get('name')}"
        name = device.get("name") or os.path.basename(path)
        size = int(device.get("size") or 0)
        mounts = _mounts(device)
        refusals = []
        if device.get("type") != "disk" or name.startswith(("loop", "ram", "zram")):
            refusals.append(f"{path} is a {device.get('type')} device, not a disk.")
        if any(m in BOOT_MOUNTS for m in mounts):
            refusals.append(f"{path} is the disk this system is running from.")
        if copy_from and copy_from in _paths(device):
            refusals.append(f"{path} holds the image being installed.")
        if mounts:
            refusals.append(f"{path} has mounted partitions ({', '.join(sorted(set(mounts))[:4])}).")
        if _bool(device.get("ro")):
            refusals.append(f"{path} is read-only.")
        if size < MIN_BYTES:
            refusals.append(f"{path} is {size / 1000 ** 3:.1f} GB; HANNAH OS needs at least 32 GB.")
        out.append({"path": path, "name": name, "size": size, "sizeGB": round(size / 1000 ** 3, 1), "type": device.get("type"),
                    "transport": device.get("tran"), "removable": _bool(device.get("rm")), "model": (device.get("model") or "").strip(),
                    "serial": device.get("serial"), "mounts": mounts, "ok": not refusals, "refusals": refusals})
    return out


def boot_device(devices: List[dict]) -> Optional[str]:
    for device in devices:
        if any(m in BOOT_MOUNTS for m in _mounts(device)):
            return device.get("path")
    return None


def _partitions(runner: syscmd.Runner, disk: str) -> Dict[str, str]:
    result = runner.run(["lsblk", "--json", "-o", PART_COLUMNS, disk], timeout=30)
    found: Dict[str, str] = {}
    try:
        tree = json.loads(result.stdout or "{}").get("blockdevices", [])
    except ValueError:
        tree = []
    for device in tree:
        for part in device.get("children") or []:
            kind, label = (part.get("parttype") or "").lower(), part.get("partlabel") or ""
            if kind == ESP_TYPE and "esp" not in found:
                found["esp"] = part["path"]
            elif (kind == VAR_TYPE or label == "hannah-var") and "var" not in found:
                found["var"] = part["path"]
    if runner.dry:
        found.setdefault("esp", f"<ESP partition of {disk}>")
        found.setdefault("var", f"<var partition of {disk}>")
    return found


def install(disk: str, confirm: str, runner: syscmd.Runner, copy_from: Optional[str] = None,
            definitions: str = DEFINITIONS, live_edition: Optional[dict] = None, now: Optional[float] = None,
            exists=os.path.exists) -> dict:
    if confirm != disk:
        raise InstallError(f'To erase {disk}, repeat its path exactly: --confirm-erase "{disk}".')
    devices = read_disks(runner)
    if copy_from is None:
        copy_from = LIVE_IMAGE if exists(LIVE_IMAGE) else boot_device(devices)
    if not copy_from:
        raise InstallError("Can't tell which image to install: no /run/hannah-live.raw and no boot device. Pass --copy-from.")
    target = next((d for d in assess(devices, copy_from) if d["path"] == disk), None)
    if target is None:
        raise InstallError(f"{disk} isn't a disk on this computer (see --list).")
    if not target["ok"]:
        raise InstallError(" ".join(target["refusals"]))
    edition = dict(live_edition if live_edition is not None else updates.read_edition())
    edition.pop("source", None)
    edition.pop("problem", None)
    edition.update(image_based=True, installed_at=int(now or time.time()), installed_to=disk)
    if edition.get("edition") not in updates.EDITIONS:
        edition["edition"] = "desktop"
    steps: List[dict] = []

    def step(argv: List[str], what: str, timeout: float = 120) -> None:
        result = runner.run(argv, timeout=timeout)
        steps.append({"what": what, "argv": argv, "returncode": result.returncode})
        if result.returncode != 0 and not runner.dry:
            raise InstallError(f"{what} failed: {(result.stderr or result.stdout).strip()[:400]}")

    step(["systemd-repart", "--dry-run=no", "--empty=force", f"--copy-from={copy_from}", f"--definitions={definitions}", disk],
         "Partition the disk and copy the image", timeout=3600)
    step(["udevadm", "settle", "--timeout=30"], "Wait for the new partitions")
    parts = _partitions(runner, disk)
    if "esp" not in parts or "var" not in parts:
        raise InstallError(f"The new disk layout has no {'ESP' if 'esp' not in parts else 'var partition'}; check {definitions}.")
    esp_dir, var_dir = f"{WORK}/esp", f"{WORK}/var"
    step(["mkdir", "-p", esp_dir, var_dir], "Make mount points")
    step(["mount", parts["esp"], esp_dir], "Mount the new ESP")
    try:
        step(["bootctl", "install", f"--esp-path={esp_dir}"], "Install systemd-boot")
    finally:
        step(["umount", esp_dir], "Unmount the ESP")
    step(["mount", parts["var"], var_dir], "Mount the var partition")
    try:
        target_file = f"{var_dir}/{EDITION_IN_VAR}"
        runner.write_file(target_file, json.dumps(edition, indent=2, sort_keys=True) + "\n", 0o644)
        steps.append({"what": "Write /etc/hannah/edition.json for the installed system", "file": target_file, "content": edition})
    finally:
        step(["umount", var_dir], "Unmount the var partition")
    step(["sync"], "Flush to disk")
    return {"disk": disk, "copiedFrom": copy_from, "edition": edition, "partitions": parts, "steps": steps,
            "plan": bool(runner.dry), "done": not runner.dry}


def main(argv: Optional[List[str]] = None, runner: Optional[syscmd.Runner] = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m hannah_os.installer", description="Install HANNAH OS to a disk (erases it).")
    parser.add_argument("--list", action="store_true", help="list disks and whether each can be installed to")
    parser.add_argument("--disk")
    parser.add_argument("--confirm-erase", dest="confirm", default="")
    parser.add_argument("--copy-from")
    parser.add_argument("--definitions", default=DEFINITIONS)
    parser.add_argument("--plan", action="store_true", help="print the steps; change nothing")
    parser.add_argument("--json", action="store_true")
    options = parser.parse_args(argv)
    real = runner or syscmd.runner()
    try:
        if options.list or not options.disk:
            devices = read_disks(real)
            rows = assess(devices, options.copy_from or (LIVE_IMAGE if os.path.exists(LIVE_IMAGE) else boot_device(devices)))
            if options.json:
                print(json.dumps({"disks": rows}, indent=2))
            else:
                for row in rows:
                    state = "ok" if row["ok"] else "refused: " + " ".join(row["refusals"])
                    print(f"{row['path']:<16} {row['sizeGB']:>8} GB  {row['transport'] or '-':<6} {row['model'] or '-':<28} {state}")
            return 0 if options.list else 2
        if options.plan:
            lsblk = real.run(LSBLK, timeout=30)
            plan_runner = syscmd.Recorder({tuple(LSBLK): (lsblk.returncode, lsblk.stdout, lsblk.stderr)}, dry=True)
            report = install(options.disk, options.confirm, plan_runner, options.copy_from, options.definitions)
        else:
            if os.geteuid() != 0:
                raise InstallError("The installer must run as root (sudo).")
            report = install(options.disk, options.confirm, real, options.copy_from, options.definitions)
    except (InstallError, ValueError) as error:
        print(f"Not installing: {error}", file=sys.stderr)
        return 1
    if options.json:
        print(json.dumps(report, indent=2))
    else:
        print(("Plan for" if report["plan"] else "Installed HANNAH OS to") + f" {report['disk']} from {report['copiedFrom']}:")
        for item in report["steps"]:
            print("  - " + item["what"] + (": " + " ".join(item["argv"]) if "argv" in item else f": {item['file']}"))
        if report["done"]:
            print("Done. Remove the installation medium and restart.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
