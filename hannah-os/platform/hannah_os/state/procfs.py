"""/proc and the account databases (/etc/passwd, /etc/group)."""
from __future__ import annotations

import os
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
        out[stat["pid"]] = stat
    return out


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
        before = first.get(pid)
        cpu = None
        if elapsed > 0:
            same = before is not None and before["starttime"] == now["starttime"]
            # A process that started between the samples used all of its time inside the window.
            used = now["utime"] + now["stime"] - ((before["utime"] + before["stime"]) if same else 0)
            # Percent of one CPU, like top: total jiffies cover all CPUs.
            cpu = round(100.0 * used * cpus / elapsed, 1)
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
