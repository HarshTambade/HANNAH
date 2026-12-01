"""Turning what read actions returned into plain words.

The readers accept the field names the catalog is likely to use (and a few
alternatives), so a renamed field degrades to a generic description instead
of a wrong answer. Anything that can't be read says so.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable, List, Optional, Tuple

HOT_ABSOLUTE_C = 90.0       # above this, any sensor is too hot
CRIT_MARGIN_C = 10.0        # within this of a sensor's critical trip is too hot
WARM_ABSOLUTE_C = 80.0


def _first(item: dict, keys: Iterable[str]) -> Any:
    for key in keys:
        if isinstance(item, dict) and item.get(key) is not None:
            return item[key]
    return None


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.match(r"\s*(-?\d+(?:\.\d+)?)", value)
        return float(match.group(1)) if match else None
    return None


def items(result: Any, keys: Iterable[str]) -> List[Any]:
    """A list out of a result: the result itself, or the first list found under one of the keys."""
    if isinstance(result, list):
        return result
    if isinstance(result, dict):
        for key in keys:
            if isinstance(result.get(key), list):
                return result[key]
    return []


def compact(value: Any, limit: int = 300) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def human_bytes(value: Optional[float]) -> str:
    if value is None:
        return "unknown"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit in ("B", "KB") else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


# --- processes ---------------------------------------------------------------

def process_memory(proc: dict) -> Optional[float]:
    value = _first(proc, ("rssBytes", "rss", "rss_bytes", "memory_bytes", "memoryBytes"))
    if value is not None:
        return _number(value)
    mb = _first(proc, ("rss_mb", "memory_mb", "memoryMb", "mem_mb"))
    if mb is not None and _number(mb) is not None:
        return _number(mb) * 1024 * 1024
    kb = _first(proc, ("rss_kb", "memory_kb"))
    if kb is not None and _number(kb) is not None:
        return _number(kb) * 1024
    memory = proc.get("memory")
    return _number(memory) if isinstance(memory, (int, float)) and memory > 1024 * 1024 else None


def describe_process(proc: dict) -> str:
    name = _first(proc, ("name", "command", "comm", "cmd")) or "?"
    pid = _first(proc, ("pid",))
    parts = []
    memory = process_memory(proc)
    if memory is not None:
        parts.append(human_bytes(memory))
    percent = _first(proc, ("memory_percent", "mem_percent", "memoryPercent", "mem"))
    if _number(percent) is not None and memory is None:
        parts.append(f"{_number(percent):.1f}% of memory")
    cpu = _first(proc, ("cpu_percent", "cpu", "cpuPercent"))
    if _number(cpu) is not None:
        parts.append(f"{_number(cpu):.1f}% CPU")
    return f"{name} (pid {pid})" + (f": {', '.join(parts)}" if parts else "")


def top_process_answer(result: Any, sort: str) -> str:
    procs = [p for p in items(result, ("processes", "items", "top")) if isinstance(p, dict)]
    if not procs:
        return "The process list came back empty, so I can't say which app is using the most " + ("CPU." if sort == "cpu" else "memory.")
    lead = procs[0]
    what = "CPU" if sort == "cpu" else "memory"
    lines = [f"{_first(lead, ('name', 'command', 'comm')) or 'An unnamed process'} is using the most {what}: {describe_process(lead)}."]
    if len(procs) > 1:
        lines.append("Next: " + "; ".join(describe_process(p) for p in procs[1:5]) + ".")
    return " ".join(lines)


# --- temperature -------------------------------------------------------------

def sensors(result: Any) -> List[Tuple[str, float, Optional[float], Optional[float]]]:
    """(label, celsius, high, critical) for every reading found."""
    found = []
    for item in items(result, ("sensors", "zones", "readings", "temperatures", "items")):
        if not isinstance(item, dict):
            continue
        temp = _number(_first(item, ("celsius", "temp_c", "temperature_c", "temperature", "current", "temp", "value")))
        if temp is None:
            continue
        label = str(_first(item, ("label", "name", "type", "zone", "sensor")) or "sensor")
        high = _number(_first(item, ("highCelsius", "high", "high_c", "max", "max_c", "passive")))
        crit = _number(_first(item, ("criticalCelsius", "critical", "crit", "crit_c", "critical_c")))
        for trip in item.get("trips") or []:  # a thermal zone's trip points (state/sysfs.py)
            if isinstance(trip, dict) and trip.get("type") == "critical" and crit is None:
                crit = _number(trip.get("celsius"))
            if isinstance(trip, dict) and trip.get("type") in ("passive", "hot") and high is None:
                high = _number(trip.get("celsius"))
        found.append((label, temp, high, crit))
    return found


def thermal_verdict(thermal: Any, summary: Any = None) -> Tuple[str, str]:
    """('hot' | 'warm' | 'ok' | 'unknown', explanation)."""
    readings = sensors(thermal)
    if not readings and isinstance(summary, dict):
        readings = sensors(summary.get("temperature") or summary.get("thermal") or {})
    if not readings:
        return "unknown", "No temperature sensor could be read, so I can't tell whether it's overheating."
    hot, warm = [], []
    for label, temp, high, crit in readings:
        if temp >= HOT_ABSOLUTE_C:
            hot.append(f"{label} is at {temp:.0f}°C, above {HOT_ABSOLUTE_C:.0f}°C")
        elif crit is not None and crit - temp <= CRIT_MARGIN_C:
            hot.append(f"{label} is at {temp:.0f}°C, within {crit - temp:.0f}°C of its critical limit ({crit:.0f}°C)")
        elif temp >= WARM_ABSOLUTE_C or (high is not None and temp >= high):
            warm.append(f"{label} is at {temp:.0f}°C" + (f" (its high mark is {high:.0f}°C)" if high is not None else ""))
    hottest = max(readings, key=lambda r: r[1])
    load = _load_text(summary)
    if hot:
        return "hot", "Yes, it's overheating: " + "; ".join(hot) + "." + load + " Close heavy apps, check the vents and fans, and let it cool."
    if warm:
        return "warm", "It's running warm but not overheating: " + "; ".join(warm) + "." + load
    return "ok", f"No, it isn't overheating. The hottest sensor, {hottest[0]}, is at {hottest[1]:.0f}°C" + \
        (f" (critical at {hottest[3]:.0f}°C)" if hottest[3] is not None else "") + f"; {len(readings)} sensor(s) read." + load


def _load_text(summary: Any) -> str:
    if not isinstance(summary, dict):
        return ""
    cpu = summary.get("cpu") if isinstance(summary.get("cpu"), dict) else {}
    percent = _number(_first(cpu, ("percent", "usage", "usage_percent", "busy_percent")))
    load = _first(cpu, ("load1", "load_1m", "loadavg"))
    if isinstance(load, list) and load:
        load = load[0]
    if percent is not None:
        return f" The CPU is {percent:.0f}% busy."
    if _number(load) is not None:
        return f" The 1-minute load average is {_number(load):.2f}."
    return ""


# --- services ----------------------------------------------------------------

_ERRORISH = re.compile(r"(?i)error|fail|fatal|denied|exception|traceback|panic|cannot|can't|could not|not found|refused|"
                       r"segfault|killed|oom|exit[- ]code|status=\d|code=exited|timed out|timeout")


def log_lines(result: Any) -> List[str]:
    lines = []
    raw = result
    if isinstance(result, dict):
        raw = _first(result, ("lines", "entries", "logs", "messages", "journal"))
        if raw is None and isinstance(result.get("text"), str):
            raw = result["text"].splitlines()
    if isinstance(raw, str):
        raw = raw.splitlines()
    for entry in raw or []:
        if isinstance(entry, dict):
            entry = _first(entry, ("message", "MESSAGE", "text", "line")) or ""
        if isinstance(entry, str) and entry.strip():
            lines.append(entry.strip())
    return lines


def last_errors(lines: List[str], count: int = 5) -> List[str]:
    errors = [line for line in lines if _ERRORISH.search(line)]
    return (errors or lines)[-count:]


def service_state(status: Any) -> str:
    if not isinstance(status, dict):
        return compact(status, 120) if status else "unknown"
    active = _first(status, ("active", "ActiveState", "active_state", "state"))
    sub = _first(status, ("sub", "SubState", "sub_state"))
    result = _first(status, ("result", "Result"))
    code = _first(status, ("exit_code", "ExecMainStatus", "exitCode", "status_code"))
    parts = [str(active) if active is not None else "unknown"]
    if sub:
        parts.append(f"({sub})")
    if result and result != "success":
        parts.append(f"result: {result}")
    if code not in (None, 0, "0"):
        parts.append(f"exit code {code}")
    return " ".join(parts)


def service_failure_answer(unit: str, status: Any, logs: Any) -> str:
    state = service_state(status)
    lines = log_lines(logs)
    if not lines:
        return f"{unit} is {state}. Its log has no recent lines, so the cause isn't recorded there."
    errors = last_errors(lines)
    return f"{unit} is {state}. The last error lines in its log:\n" + "\n".join(f"  {line[:300]}" for line in errors)


def failed_units(result: Any) -> List[str]:
    units = []
    for item in items(result, ("units", "failed", "services", "items")):
        if isinstance(item, str):
            units.append(item)
        elif isinstance(item, dict):
            name = _first(item, ("unit", "name", "id"))
            if name:
                units.append(str(name))
    return units


# --- generic -----------------------------------------------------------------

def describe(action: str, result: Any) -> str:
    """A short plain description of any read result."""
    if action == "process.top":
        return top_process_answer(result, "memory")
    if action == "thermal.status":
        return thermal_verdict(result)[1]
    if action == "service.failed":
        units = failed_units(result)
        return ("Failed services: " + ", ".join(units) + ".") if units else "No service has failed."
    if action == "service.status":
        return f"Service state: {service_state(result)}."
    if action == "service.logs":
        lines = log_lines(result)
        return "Last log lines:\n" + "\n".join(f"  {line[:300]}" for line in lines[-5:]) if lines else "The log is empty."
    if action == "sessions.list":
        found = [s for s in items(result, ("sessions", "items")) if isinstance(s, dict)]
        if not found:
            return "Nobody is signed in."
        return f"{len(found)} session(s): " + ", ".join(
            f"{s.get('user')} (session {s.get('session')}{', ' + str(s.get('tty') or s.get('seat')) if s.get('tty') or s.get('seat') else ''}"
            f"{', ' + str(s.get('state')) if s.get('state') else ''})" for s in found[:8]) + "."
    if action == "display.list" and isinstance(result, dict):
        shown = [f"{d.get('connector')} ({d.get('preferredMode') or 'no modes'})" for d in result.get("displays") or [] if isinstance(d, dict)]
        lights = [f"{b.get('name')} at {b.get('percent')}%" for b in result.get("backlights") or [] if isinstance(b, dict)]
        text = ("Connected displays: " + ", ".join(shown) + ".") if shown else (result.get("reason") or "No display is connected.")
        return text + (" Brightness: " + ", ".join(lights) + "." if lights else "")
    if action in ("bluetooth.devices", "wifi.scan", "users.list", "devices.list", "apps.list", "apps.search", "skills.list",
                  "network.connections", "containers.list"):
        found = items(result, ("devices", "networks", "users", "apps", "results", "skills", "connections", "containers", "items"))
        if found:
            names = [str(_first(x, ("name", "ssid", "alias", "username", "id", "title")) or x) if isinstance(x, dict) else str(x) for x in found[:8]]
            return f"{len(found)} found: " + ", ".join(names) + ("…" if len(found) > 8 else "") + "."
        return "Nothing found."
    return compact(result)
