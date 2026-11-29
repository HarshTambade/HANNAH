"""python3 -m hannah_os.bootcheck — decide whether this boot is good (hannah-boot-check.service).

The unit is RequiredBy=boot-complete.target and ordered before it. Exit 0 lets
the boot complete, and systemd-bless-boot.service marks the boot entry good.
Exit 1 keeps boot-complete.target from being reached: the entry isn't
blessed, its tries keep counting down on each boot, and once none are left
systemd-boot boots the previous good entry (see recovery.py).

Checks:
- every required unit is active: hannah-broker.service and the core units
  below, plus "units" from /etc/hannah/boot-check.json; a unit still
  activating is waited for, up to the timeout;
- on image-based editions, the data-separation layout (recovery.layout_problems).

The result is written to /var/lib/hannah/last-boot.json for recovery.status.
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Callable, List, Optional

from . import api, recovery, syscmd, updates

CORE_UNITS = ("hannah-broker.service", "systemd-journald.service", "dbus.socket")
CONFIG = "/etc/hannah/boot-check.json"


def required_units(config_path: str = CONFIG) -> List[str]:
    units = list(CORE_UNITS)
    try:
        with open(config_path, encoding="utf-8") as handle:
            extra = json.load(handle).get("units", [])
    except (OSError, ValueError, AttributeError):
        extra = []
    for unit in extra:
        if isinstance(unit, str) and unit.endswith((".service", ".socket", ".target", ".mount")) and unit not in units and "/" not in unit:
            units.append(unit)
    return units


def check(runner: Optional[syscmd.Runner] = None, timeout: float = 90.0, interval: float = 2.0,
          config_path: str = CONFIG, mountinfo_path: str = "/proc/self/mountinfo", edition: Optional[dict] = None,
          sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> dict:
    run = runner or syscmd.runner()
    units = required_units(config_path)
    deadline = clock() + timeout
    states = {}
    while True:
        for unit in units:
            if states.get(unit) == "active":
                continue
            result = run.run(["systemctl", "is-active", unit], timeout=15)
            states[unit] = result.stdout.strip() or "unknown"
        waiting = [u for u in units if states[u] in ("activating", "reloading", "deactivating")]
        if not waiting or clock() >= deadline:
            break
        sleep(interval)
    failed = [u for u in units if states[u] != "active"]
    edition = edition if edition is not None else updates.read_edition()
    layout: List[str] = []
    if edition.get("image_based"):
        try:
            with open(mountinfo_path, encoding="utf-8") as handle:
                mountinfo = handle.read()
            link = os.readlink("/home") if os.path.islink("/home") else None
            layout = recovery.layout_problems(mountinfo, True, link)
        except OSError as error:
            layout = [f"Can't read the mount table: {error.strerror}"]
    ok = not failed and not layout
    return {"ok": ok, "units": states, "failed": failed, "layout": layout, "time": time.time(),
            "bootId": _boot_id(), "version": updates.os_release().get("IMAGE_VERSION") or edition.get("version")}


def _boot_id() -> Optional[str]:
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="utf-8") as handle:
            return handle.read().strip()
    except OSError:
        return None


def main(argv: Optional[List[str]] = None, runner: Optional[syscmd.Runner] = None) -> int:
    result = check(runner)
    try:
        (runner or syscmd.runner()).write_file(os.path.join(api.state_dir(), "last-boot.json"), json.dumps(result, indent=2), 0o644)
    except OSError as error:
        print(f"hannah-boot-check: couldn't record the result: {error}", file=sys.stderr)
    if result["ok"]:
        print("hannah-boot-check: this boot is good")
        return 0
    for unit in result["failed"]:
        print(f"hannah-boot-check: {unit} is {result['units'][unit]}", file=sys.stderr)
    for problem in result["layout"]:
        print(f"hannah-boot-check: {problem}", file=sys.stderr)
    print("hannah-boot-check: not marking this boot good; systemd-boot will fall back if it keeps failing", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
