"""One measured summary of the machine. Every section is measured or None with a reason.

Most of it is read from /proc, /sys and statvfs. Three parts need a tool:
GPUs (nvidia-smi, for NVIDIA cards), boot timing (`systemd-analyze time`) and
failed services (`systemctl list-units --failed`). Those are run through `run`
(default: `gpu.run_tool` on the live system, which uses syscmd's runner: a
fixed argument list, the fixed system PATH, the C locale, a scrubbed
environment, a timeout and no shell); against a recorded tree nothing is run
unless a runner is passed, and the reasons say so.

The whole read has one time budget (`budget`, 4 s by default): each tool gets
at most 2 s of what is left, a tool that would start after the budget is spent
isn't started, and the 0.5 s per-app sample is skipped when there isn't time
for it. Whatever is skipped is None with "not measured in time" as the reason.
Every tool that was run is listed in `commands` (argv, exit status, duration).
Boot phase times don't change during a boot, so on the live system they are
kept per boot id after the first successful read.

Unverified on a real Linux system: tested with recorded tool output and
fixture trees only.
"""
from __future__ import annotations

import os
import socket
import sys
import time
from typing import Callable, Optional

from . import read_text, under
from . import disk, gpu, procfs, sysfs, systemd

BOOT_PHASES = {
    "firmwareSeconds": "systemd-analyze didn't report a firmware phase (only EFI machines whose boot loader passes it on do).",
    "loaderSeconds": "systemd-analyze didn't report a boot loader phase (only systemd-boot and boot loaders that implement "
                     "the Boot Loader Interface do).",
    "kernelSeconds": "systemd-analyze didn't report a kernel phase.",
    "initrdSeconds": "systemd-analyze didn't report an initrd phase (this boot may not use one).",
    "userspaceSeconds": "systemd-analyze didn't report a userspace phase.",
    "totalSeconds": "systemd-analyze didn't report a total.",
}


_tool_reason = gpu.tool_reason

# (root, boot id) -> parsed `systemd-analyze time`; the phases are fixed for the life of a boot.
_BOOT_TIMES: dict = {}


def _boot(root: str, stat_text: Optional[str], run, reasons: dict, cache: Optional[dict] = None) -> dict:
    boot = {"bootId": procfs.boot_id(root), "lastBoot": procfs.boot_time(stat_text) if stat_text else None,
            **{phase: None for phase in BOOT_PHASES}, "target": None, "targetReachedSeconds": None}
    if boot["bootId"] is None:
        reasons["boot.bootId"] = "/proc/sys/kernel/random/boot_id isn't readable."
    if boot["lastBoot"] is None:
        reasons["boot.lastBoot"] = "/proc/stat has no btime line here."
    cache_key = (root, boot["bootId"])
    parsed = cache.get(cache_key) if cache is not None and boot["bootId"] else None
    if parsed is None and run is None:
        reasons["boot.times"] = "systemd-analyze wasn't run (no runner for a recorded tree)."
        return boot
    result = None
    if parsed is None:
        result = run(systemd.ANALYZE_TIME)
        parsed = systemd.parse_analyze_time(result[1]) if result and result[0] == 0 else None
        if parsed is not None and boot["bootId"] and cache is not None:
            cache[cache_key] = parsed
    if parsed is None:
        text = (result[2] or result[1]) if result else ""
        reasons["boot.times"] = ("Boot hasn't finished yet (systemd-analyze reports times once every startup job is done)."
                                 if "not yet finished" in text else _tool_reason(result, "systemd-analyze"))
        return boot
    boot.update(parsed)
    for phase, why in BOOT_PHASES.items():
        if boot[phase] is None:
            reasons[f"boot.{phase}"] = why
    return boot


def summary(root: str = "/", statvfs: Callable = os.statvfs, run: Optional[gpu.Runner] = None,
            sleep: Callable = time.sleep, interval: float = 0.5, budget: float = 4.0,
            clock: Callable[[], float] = time.monotonic, boot_cache: Optional[dict] = None) -> dict:
    """The summary. `boot_cache` keeps boot phase times per boot id (the live system uses a module-wide one)."""
    live = root in ("", "/")
    if boot_cache is None and live:
        boot_cache = _BOOT_TIMES
    if run is None and live:
        run = gpu.run_tool
    deadline = clock() + budget
    tools = gpu.ToolBudget(run, total=budget, clock=clock) if run is not None else None
    run = tools
    reasons = {}
    out = {"measuredAt": time.time(), "platform": sys.platform if live else "linux",
           "hostname": None, "cpu": None, "memory": None, "swap": None, "disks": None, "temperatures": None,
           "battery": None, "uptimeSeconds": None, "network": None, "gpus": None, "boot": None,
           "failedServices": None, "apps": None, "commands": tools.commands if tools else [], "budgetSeconds": budget,
           "reasons": reasons}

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

    cards, notes = gpu.gpus(root, run)
    if cards:
        out["gpus"] = cards
        for index, card in enumerate(cards):
            if card.get("vramTotalBytes") is None:
                reasons[f"gpus.{index}.vram"] = card.get("vramReason") or "The driver doesn't report VRAM."
    else:
        reasons["gpus"] = " ".join(notes + ["No graphics card in /sys/class/drm." if os.path.isdir(under(root, "/sys/class/drm"))
                                            else "/sys/class/drm doesn't exist here, so graphics cards aren't listed."])

    if live and not os.path.isdir("/proc/sys/kernel") and not stat:
        reasons["boot"] = "There's no /proc here (not Linux), so boot information isn't measurable."
    else:
        out["boot"] = _boot(root, stat, run, reasons, boot_cache)

    if run is None:
        reasons["failedServices"] = "systemctl wasn't run (no runner for a recorded tree)."
    else:
        result = run(systemd.FAILED_UNITS)
        if result is not None and result[0] == 0:
            out["failedServices"] = systemd.parse_list_units(result[1])
        else:
            reasons["failedServices"] = _tool_reason(result, "systemctl")

    if deadline - clock() < interval:
        reasons["apps"] = (f"Per-app use wasn't measured in time: it needs a {interval:g}s sample and the "
                           f"{budget:g}s budget for this summary was used up by the tools above.")
        return out
    apps = procfs.app_usage(root, interval=interval, sleep=sleep)
    if apps is None:
        reasons["apps"] = "/proc/stat isn't readable, so per-app use isn't measurable."
    else:
        out["apps"] = apps
        if apps["reason"]:
            reasons["apps.detail"] = apps["reason"]
    return out
