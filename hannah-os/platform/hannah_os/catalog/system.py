"""The machine as a whole: summary, temperatures, storage, time, hostname."""
from __future__ import annotations

import os
import stat

from ..actions import Risk, action
from ..schema import obj
from ..state import disk, sysfs, under
from ..state import system as system_state
from ..state.systemd import parse_timedatectl
from .common import caller, stdout, sysroot, verified

HOSTNAME = r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"

action(
    id="system.summary", title="Summarize this computer",
    description="CPU load and count, memory and swap, filesystems, temperatures, battery, uptime and network interfaces, "
                "measured from /proc, /sys and statvfs. Anything that can't be measured is null with the reason.",
    risk=Risk.READ, params=obj({}), build=lambda p: [], category="system",
    parse=lambda p, results: system_state.summary(sysroot()),
    examples=("How is my computer doing?", "Show me CPU, memory and disk usage", "Is anything running hot?",
              "How long has the system been up?"),
)


def _thermal(_params, _results):
    root = sysroot()
    readings = sysfs.temperatures(root)
    hottest = max(readings, key=lambda item: item["celsius"]) if readings else None
    reason = None
    if not readings:
        reason = ("No thermal zones or hwmon temperature sensors were found in /sys." if os.path.isdir(os.path.join(root, "sys/class"))
                  else "/sys doesn't exist here (not Linux), so temperatures aren't measurable.")
    return {"sensors": readings, "hottest": hottest, "reason": reason}


action(
    id="thermal.status", title="Read the temperatures",
    description="Every thermal zone and hwmon temperature sensor in /sys, with trip points and limits where the kernel gives them.",
    risk=Risk.READ, params=obj({}), build=lambda p: [], category="system", parse=_thermal,
    examples=("How hot is the CPU?", "Check the temperatures", "Why is the fan so loud?"),
)

PATH = {"type": "string", "minLength": 1, "maxLength": 4096, "pattern": r"/[^\x00]*"}


def _searchable(directory_stat, who: dict) -> bool:
    if who.get("uid") == 0:
        return True
    mode = directory_stat.st_mode
    if directory_stat.st_uid == who.get("uid"):
        return bool(mode & stat.S_IXUSR)
    if directory_stat.st_gid in set(who.get("groups") or []) | {who.get("gid")}:
        return bool(mode & stat.S_IXGRP)
    return bool(mode & stat.S_IXOTH)


def caller_can_reach(path: str, who: dict, root: str = "/", max_links: int = 40) -> bool:
    """Whether the caller could look `path` up themselves: every folder on the way (links followed) searchable by them.

    The broker runs as root, so measuring a path without this tells any local
    user whether a file exists inside another user's private folder. Each
    directory is checked before anything inside it is looked at.
    """
    pending = [part for part in path.split("/") if part and part != "."]
    current = "/"
    links = 0
    while pending:
        part = pending.pop(0)
        try:
            here = os.stat(under(root, current))
        except OSError:
            return False
        # "/" is searchable by everyone (and under a test sysroot it stands for "/", whatever the folder's mode).
        if not stat.S_ISDIR(here.st_mode) or (current != "/" and not _searchable(here, who)):
            return False
        if part == "..":
            current = os.path.dirname(current.rstrip("/")) or "/"
            continue
        candidate = os.path.join(current, part)
        if os.path.islink(under(root, candidate)):
            links += 1
            if links > max_links:
                return False
            try:
                target = os.readlink(under(root, candidate))
            except OSError:
                return False
            if target.startswith("/"):
                current = "/"
            pending = [item for item in target.split("/") if item and item != "."] + pending
            continue
        current = candidate
    return os.path.lexists(under(root, current))


def _disk(params, _results):
    root = sysroot()
    if params.get("path"):
        if not caller_can_reach(params["path"], caller(params), root):
            return {"filesystems": [], "reason": f"{params['path']} can't be measured (it doesn't exist or isn't readable)."}
        measured = disk.usage(os.path.join(root, params["path"].lstrip("/")) if root != "/" else params["path"])
        if measured is None:
            return {"filesystems": [], "reason": f"{params['path']} can't be measured (it doesn't exist or isn't readable)."}
        measured["path"] = params["path"]
        return {"filesystems": [measured], "reason": None}
    found = disk.filesystems(root)
    if found is None:
        measured = disk.usage("/") if root == "/" else None
        return {"filesystems": [measured] if measured else [],
                "reason": "/proc/mounts doesn't exist here, so only the root filesystem was measured."}
    return {"filesystems": found, "reason": None}


action(
    id="disk.usage", title="Show disk usage",
    description="Size, used and available space of every real filesystem, or of the filesystem holding one path.",
    risk=Risk.READ, params=obj({"path": PATH}), build=lambda p: [], category="system", parse=_disk,
    examples=("How much disk space is left?", "Is my disk full?", "How big is the filesystem /home is on?"),
)

action(
    id="time.status", title="Show time and time synchronization",
    description="The time zone, whether NTP is enabled and synchronized, from timedatectl.",
    risk=Risk.READ, params=obj({}), build=lambda p: [["timedatectl", "show"]], needs=("timedatectl",), category="system",
    parse=lambda p, results: parse_timedatectl(stdout(results)),
    examples=("Is my clock synchronized?", "What time zone am I in?"),
)


def _hostname_parse(params, results):
    return {"hostname": stdout(results).strip()}


action(
    id="hostname.set", title="Rename this computer",
    description="Set the static hostname with hostnamectl, then read it back.",
    risk=Risk.PRIVILEGED,
    params=obj({"name": {"type": "string", "minLength": 1, "maxLength": 63, "pattern": HOSTNAME}}, ("name",)),
    build=lambda p: [["hostnamectl", "set-hostname", "--", p["name"]], ["hostnamectl", "hostname"]],
    needs=("hostnamectl",), category="system", parse=_hostname_parse,
    verify=lambda p, parsed: verified(parsed["hostname"] == p["name"], f"The hostname is now {parsed['hostname']!r}.", parsed),
    examples=("Rename this computer to workbench", "Change my hostname to lab-pc"),
)
