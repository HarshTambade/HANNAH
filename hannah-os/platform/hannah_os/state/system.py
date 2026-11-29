"""One measured summary of the machine. Every section is measured or None with a reason."""
from __future__ import annotations

import os
import socket
import sys
import time
from typing import Callable

from . import read_text, under
from . import disk, procfs, sysfs


def summary(root: str = "/", statvfs: Callable = os.statvfs) -> dict:
    live = root in ("", "/")
    reasons = {}
    out = {"measuredAt": time.time(), "platform": sys.platform if live else "linux",
           "hostname": None, "cpu": None, "memory": None, "swap": None, "disks": None, "temperatures": None,
           "battery": None, "uptimeSeconds": None, "network": None, "reasons": reasons}

    hostname = (read_text(under(root, "/proc/sys/kernel/hostname")) or "").strip()
    out["hostname"] = hostname or (socket.gethostname() if live else None)
    if out["hostname"] is None:
        reasons["hostname"] = "/proc/sys/kernel/hostname isn't readable."

    stat = read_text(under(root, "/proc/stat"))
    load = procfs.loadavg(root)
    count = procfs.parse_cpu_count(stat) if stat else (os.cpu_count() if live else None)
    if load is None and live and hasattr(os, "getloadavg"):
        try:
            one, five, fifteen = os.getloadavg()
            load = {"load1": round(one, 2), "load5": round(five, 2), "load15": round(fifteen, 2), "runnable": None, "tasks": None}
        except OSError:
            load = None
    if load is None and count is None:
        reasons["cpu"] = "Neither /proc/loadavg nor the CPU count can be read."
    else:
        out["cpu"] = {"count": count, **(load or {})}
        if load is None:
            reasons["cpu.load"] = "/proc/loadavg isn't readable."

    memory = procfs.memory(root)
    if memory is None:
        reasons["memory"] = "/proc/meminfo doesn't exist here (not Linux), so memory isn't measurable."
        reasons["swap"] = reasons["memory"]
    else:
        out["swap"] = memory.pop("swap", None)
        out["memory"] = memory
        if out["swap"] is None:
            reasons["swap"] = "/proc/meminfo has no swap lines."

    disks = disk.filesystems(root, statvfs)
    if disks is None and live:
        measured = disk.usage("/", statvfs)
        disks = [measured] if measured else None
        reasons["disks.list"] = "/proc/mounts doesn't exist here, so only the root filesystem was measured."
    if disks is None:
        reasons["disks"] = "No filesystem could be measured."
    else:
        out["disks"] = disks

    temperatures = sysfs.temperatures(root)
    if temperatures:
        out["temperatures"] = temperatures
    else:
        reasons["temperatures"] = ("No thermal zones or hwmon sensors in /sys." if os.path.isdir(under(root, "/sys/class"))
                                   else "/sys doesn't exist here (not Linux), so temperatures aren't measurable.")

    supplies = sysfs.power_supplies(root)
    batteries = [item for item in supplies if item["type"] == "Battery" and item.get("present")]
    if batteries:
        out["battery"] = batteries[0] if len(batteries) == 1 else {"batteries": batteries}
        mains = [item for item in supplies if item["type"] in ("Mains", "USB", "USB_C", "USB_PD") and item.get("online")]
        out["battery"]["onExternalPower"] = bool(mains) if supplies else None
    else:
        reasons["battery"] = ("No battery in /sys/class/power_supply." if os.path.isdir(under(root, "/sys/class/power_supply"))
                              else "/sys/class/power_supply doesn't exist here, so the battery isn't measurable.")

    uptime = procfs.uptime_seconds(root)
    if uptime is None:
        reasons["uptimeSeconds"] = "/proc/uptime isn't readable."
    else:
        out["uptimeSeconds"] = uptime

    interfaces = sysfs.net_interfaces(root)
    if interfaces:
        out["network"] = interfaces
    elif live and hasattr(socket, "if_nameindex"):
        out["network"] = [{"name": name, "kind": None} for _, name in socket.if_nameindex()]
        reasons["network.details"] = "/sys/class/net doesn't exist here; only interface names are known."
    else:
        reasons["network"] = "No network interfaces could be listed."
    return out
