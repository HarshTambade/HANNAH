"""/proc and the account databases (/etc/passwd, /etc/group)."""
from __future__ import annotations

import os
import re
import time
from typing import Dict, List, Optional

from . import listdir, read_line, read_text, under

PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
CLOCK_TICKS = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


def parse_meminfo(text: str) -> Dict[str, int]:
    """/proc/meminfo -> {key: bytes} (values given in kB are converted)."""
    out: Dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if not parts:
            continue
        try:
            value = int(parts[0])
        except ValueError:
            continue
        out[key.strip()] = value * 1024 if len(parts) > 1 and parts[1] == "kB" else value
    return out


def memory(root: str = "/") -> Optional[dict]:
    text = read_text(under(root, "/proc/meminfo"))
    if text is None:
        return None
    info = parse_meminfo(text)
    if "MemTotal" not in info:
        return None
    total = info["MemTotal"]
    available = info.get("MemAvailable", info.get("MemFree", 0) + info.get("Buffers", 0) + info.get("Cached", 0))
    result = {
        "totalBytes": total, "availableBytes": available, "usedBytes": total - available,
        "usedPercent": round(100.0 * (total - available) / total, 1) if total else None,
    }
    swap_total = info.get("SwapTotal")
    if swap_total is not None:
        swap_free = info.get("SwapFree", 0)
        result["swap"] = {"totalBytes": swap_total, "freeBytes": swap_free, "usedBytes": swap_total - swap_free,
                          "usedPercent": round(100.0 * (swap_total - swap_free) / swap_total, 1) if swap_total else 0.0}
    return result


def parse_loadavg(text: str) -> Optional[dict]:
    parts = text.split()
    if len(parts) < 4:
        return None
    running, _, total = parts[3].partition("/")
    return {"load1": float(parts[0]), "load5": float(parts[1]), "load15": float(parts[2]),
            "runnable": int(running), "tasks": int(total) if total else None}


def loadavg(root: str = "/") -> Optional[dict]:
    text = read_text(under(root, "/proc/loadavg"))
    return parse_loadavg(text) if text else None


def uptime_seconds(root: str = "/") -> Optional[float]:
    text = read_line(under(root, "/proc/uptime"))
    if not text:
        return None
    try:
        return float(text.split()[0])
    except (ValueError, IndexError):
        return None


def parse_cpu_count(stat_text: str) -> int:
    return sum(1 for line in stat_text.splitlines() if line.startswith("cpu") and line[3:4].isdigit())


def total_jiffies(stat_text: str) -> Optional[int]:
    for line in stat_text.splitlines():
        if line.startswith("cpu "):
            # user nice system idle iowait irq softirq steal (guest and guest_nice are already in user/nice)
            return sum(int(value) for value in line.split()[1:9])
    return None


def parse_pid_stat(text: str) -> Optional[dict]:
    """/proc/PID/stat. The command name is in parentheses and may itself contain spaces and parentheses."""
    left, right = text.find("("), text.rfind(")")
    if left < 0 or right < left:
        return None
    try:
        pid = int(text[:left].strip())
    except ValueError:
        return None
    fields = text[right + 2:].split()
    if len(fields) < 20:
        return None
    # fields[0] is field 3 (state); utime is field 14, stime 15, starttime 22, rss 24.
    return {"pid": pid, "comm": text[left + 1:right], "state": fields[0], "ppid": int(fields[1]),
            "utime": int(fields[11]), "stime": int(fields[12]), "threads": int(fields[17]),
            "starttime": int(fields[19]), "rssPages": int(fields[21]) if len(fields) > 21 else None}


def parse_passwd(text: str) -> List[dict]:
    out = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split(":")
        if len(parts) < 7:
            continue
        try:
            uid, gid = int(parts[2]), int(parts[3])
        except ValueError:
            continue
        out.append({"name": parts[0], "uid": uid, "gid": gid, "gecos": parts[4], "home": parts[5], "shell": parts[6]})
    return out


def parse_group(text: str) -> List[dict]:
    out = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split(":")
        if len(parts) < 4:
            continue
        try:
            gid = int(parts[2])
        except ValueError:
            continue
        out.append({"name": parts[0], "gid": gid, "members": [m for m in parts[3].split(",") if m]})
    return out


def passwd(root: str = "/") -> List[dict]:
    return parse_passwd(read_text(under(root, "/etc/passwd")) or "")


def groups(root: str = "/") -> List[dict]:
    return parse_group(read_text(under(root, "/etc/group")) or "")


def user_names(root: str = "/") -> Dict[int, str]:
    return {entry["uid"]: entry["name"] for entry in passwd(root)}


def _process_snapshot(root: str) -> Dict[int, dict]:
    out: Dict[int, dict] = {}
    proc = under(root, "/proc")
    for name in listdir(proc):
        if not name.isdigit():
            continue
        base = os.path.join(proc, name)
        stat_text = read_text(os.path.join(base, "stat"))
        if not stat_text:
            continue
        stat = parse_pid_stat(stat_text)
        if not stat:
            continue
        try:
            stat["uid"] = os.stat(base).st_uid
        except OSError:
            continue
        status = read_text(os.path.join(base, "status")) or ""
        for line in status.splitlines():
            if line.startswith("Uid:"):
                try:
                    stat["uid"] = int(line.split()[1])  # real uid, authoritative over the directory owner
                except (IndexError, ValueError):
                    pass
                break
        statm = read_line(os.path.join(base, "statm"))
        if statm:
            try:
                stat["rssBytes"] = int(statm.split()[1]) * PAGE_SIZE
            except (IndexError, ValueError):
                stat["rssBytes"] = None
        elif stat.get("rssPages") is not None:
            stat["rssBytes"] = stat["rssPages"] * PAGE_SIZE
        cmdline = read_text(os.path.join(base, "cmdline"), 8192) or ""
        stat["cmdline"] = " ".join(part for part in cmdline.split("\0") if part)[:300]
        cgroup = read_text(os.path.join(base, "cgroup"), 8192)
        stat["cgroup"] = parse_cgroup(cgroup) if cgroup is not None else None
        out[stat["pid"]] = stat
    return out


def _cpu_used(before: Optional[dict], now: dict, cpus: int, elapsed: int) -> Optional[float]:
    """Percent of one CPU used between two snapshots, like top; None when no time passed."""
    if elapsed <= 0:
        return None
    same = before is not None and before["starttime"] == now["starttime"]
    # A process that started between the samples used all of its time inside the window.
    used = now["utime"] + now["stime"] - ((before["utime"] + before["stime"]) if same else 0)
    # Total jiffies cover all CPUs.
    return round(100.0 * used * cpus / elapsed, 1)


def processes(root: str = "/", sort: str = "memory", limit: int = 10, interval: float = 0.5,
              sleep=time.sleep) -> Optional[dict]:
    """The top processes by memory or CPU. CPU is measured over `interval` seconds from two samples."""
    stat_path = under(root, "/proc/stat")
    first_stat = read_text(stat_path)
    if first_stat is None:
        return None
    first = _process_snapshot(root)
    first_total = total_jiffies(first_stat)
    sleep(interval)
    second = _process_snapshot(root)
    second_total = total_jiffies(read_text(stat_path) or "")
    cpus = parse_cpu_count(first_stat) or 1
    memory_info = memory(root) or {}
    total_mem = memory_info.get("totalBytes")
    names = user_names(root)
    elapsed = (second_total - first_total) if (first_total is not None and second_total is not None) else 0
    rows = []
    for pid, now in second.items():
        cpu = _cpu_used(first.get(pid), now, cpus, elapsed)
        rss = now.get("rssBytes")
        rows.append({
            "pid": pid, "name": now["comm"], "user": names.get(now["uid"], str(now["uid"])), "uid": now["uid"],
            "state": now["state"], "cpuPercent": cpu, "rssBytes": rss,
            "memoryPercent": round(100.0 * rss / total_mem, 1) if rss is not None and total_mem else None,
            "threads": now["threads"], "command": now["cmdline"] or f"[{now['comm']}]",
        })
    key = (lambda row: row["cpuPercent"] or 0.0) if sort == "cpu" else (lambda row: row["rssBytes"] or 0)
    rows.sort(key=key, reverse=True)
    return {"sort": sort, "sampleSeconds": interval, "cpuCount": cpus, "processCount": len(rows), "processes": rows[:limit]}


def boot_id(root: str = "/") -> Optional[str]:
    """This boot's random id (changes at every boot); the journal tags entries with it."""
    value = read_line(under(root, "/proc/sys/kernel/random/boot_id"))
    return value or None


def boot_time(stat_text: str) -> Optional[int]:
    """The `btime` line of /proc/stat: when this boot started, in seconds since the epoch."""
    for line in stat_text.splitlines():
        if line.startswith("btime "):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def parse_cgroup(text: str) -> Optional[str]:
    """/proc/PID/cgroup -> the unified (v2) hierarchy's path, or the systemd v1 one on an older system."""
    fallback = None
    for line in text.splitlines():
        hierarchy, _, rest = line.partition(":")
        controllers, _, path = rest.partition(":")
        if hierarchy == "0" and controllers == "":
            return path or None
        if controllers == "name=systemd":
            fallback = path or None
    return fallback


# systemd's naming for desktop apps (the XDG standardization that GNOME, KDE and Flatpak follow):
#   app[-<launcher>]-<ApplicationID>-<RANDOM>.scope, app[-<launcher>]-<ApplicationID>[@<RANDOM>].service,
#   app[-<launcher>]-<ApplicationID>.slice; '-' inside the id is escaped as \x2d. Snap uses snap.<snap>.<app>-<uuid>.scope.
LAUNCHERS = ("gnome", "flatpak", "kde", "dbus", "xfce", "cinnamon", "plasma", "systemd")


def _unescape(name: str) -> str:
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), name)


def app_from_cgroup(path: Optional[str]) -> dict:
    """Which app (or which part of the system) a cgroup path belongs to.

    {"kind": "app", "appId", "launcher", "unit"} for a desktop app; otherwise
    kind is "system" (system.slice, init.scope), "session" (the desktop
    session's own services) or "unattributed" (no path, or a layout not known here).
    """
    if not path:
        return {"kind": "unattributed", "appId": None, "launcher": None, "unit": None}
    parts = [part for part in path.split("/") if part]
    for unit in reversed(parts):
        if unit.startswith("snap.") and unit.endswith(".scope"):
            pieces = unit[len("snap."):-len(".scope")].split(".")
            return {"kind": "app", "appId": pieces[0], "launcher": "snap", "unit": unit}
        if not unit.startswith("app-"):
            continue
        if unit.endswith(".scope"):
            body = unit[4:-6].rsplit("-", 1)[0] if "-" in unit[4:-6] else unit[4:-6]
        elif unit.endswith(".service"):
            body = unit[4:-8].split("@", 1)[0]
        elif unit.endswith(".slice"):
            body = unit[4:-6]
        else:
            continue
        segments = body.split("-")
        launcher = None
        if len(segments) > 1 and segments[0] in LAUNCHERS:
            launcher, segments = segments[0], segments[1:]
        app_id = _unescape("-".join(segments))
        # D-Bus activated: app-dbus-:1.2-org.gnome.Nautilus (the launcher's dashes may be escaped too).
        bus_name = re.match(r"^(dbus-)?:[0-9.]+-", app_id) if launcher in (None, "dbus") else None
        if bus_name and (launcher == "dbus" or bus_name.group(1)):
            launcher, app_id = "dbus", app_id[bus_name.end():]
        if app_id:
            return {"kind": "app", "appId": app_id, "launcher": launcher, "unit": _unescape(unit)}
    if parts[:1] == ["system.slice"] or parts == ["init.scope"]:
        return {"kind": "system", "appId": None, "launcher": None, "unit": parts[-1]}
    if parts[:1] == ["user.slice"]:
        return {"kind": "session", "appId": None, "launcher": None, "unit": parts[-1]}
    return {"kind": "unattributed", "appId": None, "launcher": None, "unit": parts[-1] if parts else None}


def app_usage(root: str = "/", interval: float = 0.5, sleep=time.sleep, limit: int = 15) -> Optional[dict]:
    """CPU and memory per desktop app, grouping processes by their systemd app unit (GNOME, Flatpak, snap).

    CPU is measured over `interval` seconds from two samples. `rssBytes` adds
    up each process's resident memory, so pages shared between an app's
    processes are counted more than once: an upper bound, said so in `memoryNote`.
    """
    stat_path = under(root, "/proc/stat")
    first_stat = read_text(stat_path)
    if first_stat is None:
        return None
    first = _process_snapshot(root)
    first_total = total_jiffies(first_stat)
    sleep(interval)
    second = _process_snapshot(root)
    second_total = total_jiffies(read_text(stat_path) or "")
    cpus = parse_cpu_count(first_stat) or 1
    elapsed = (second_total - first_total) if (first_total is not None and second_total is not None) else 0
    apps: Dict[str, dict] = {}
    other: Dict[str, dict] = {kind: {"processCount": 0, "cpuPercent": None, "rssBytes": 0}
                              for kind in ("system", "session", "unattributed")}
    for pid, now in sorted(second.items()):
        owner = app_from_cgroup(now.get("cgroup"))
        cpu = _cpu_used(first.get(pid), now, cpus, elapsed)
        if owner["kind"] == "app":
            bucket = apps.setdefault(owner["appId"], {
                "appId": owner["appId"], "launcher": owner["launcher"], "units": [], "processCount": 0,
                "cpuPercent": None, "rssBytes": 0, "pids": [], "names": []})
            if owner["unit"] not in bucket["units"]:
                bucket["units"].append(owner["unit"])
            if len(bucket["pids"]) < 20:
                bucket["pids"].append(pid)
            if now["comm"] not in bucket["names"] and len(bucket["names"]) < 10:
                bucket["names"].append(now["comm"])
        else:
            bucket = other[owner["kind"]]
        bucket["processCount"] += 1
        if cpu is not None:
            bucket["cpuPercent"] = round((bucket["cpuPercent"] or 0.0) + cpu, 1)
        bucket["rssBytes"] += now.get("rssBytes") or 0
    rows = sorted(apps.values(), key=lambda row: (row["cpuPercent"] or 0.0, row["rssBytes"]), reverse=True)
    reason = None
    if elapsed <= 0:
        reason = "No CPU time passed between the two samples, so CPU use per app couldn't be measured."
    if not rows and not any(item["processCount"] for item in other.values()):
        reason = "No process could be read."
    elif not rows:
        reason = (reason + " " if reason else "") + "No process runs in a desktop app unit (app-*.scope, Flatpak or snap)."
    return {"sampleSeconds": interval, "cpuCount": cpus, "cpuMeasured": elapsed > 0, "apps": rows[:limit],
            "appCount": len(rows), "other": other, "reason": reason,
            "memoryNote": "rssBytes adds up each process's resident memory, so memory shared between them is counted more than once."}


def process_owner(pid: int, root: str = "/") -> Optional[int]:
    """The real uid of a process, or None if it doesn't exist (or /proc isn't there)."""
    base = under(root, f"/proc/{pid}")
    status = read_text(os.path.join(base, "status"))
    if status is None:
        return None
    for line in status.splitlines():
        if line.startswith("Uid:"):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def process_state(pid: int, root: str = "/") -> Optional[str]:
    text = read_text(under(root, f"/proc/{pid}/stat"))
    stat = parse_pid_stat(text) if text else None
    return stat["state"] if stat else None


def parse_mounts(text: str) -> List[dict]:
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        mountpoint = parts[1].replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\")
        out.append({"device": parts[0], "mountpoint": mountpoint, "fstype": parts[2], "options": parts[3].split(",")})
    return out
