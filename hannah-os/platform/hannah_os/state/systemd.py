"""systemd's tools: `systemctl show`, `systemctl list-units --plain --no-legend`, `journalctl -o json`, `timedatectl show`."""
from __future__ import annotations

import json
from typing import Dict, List, Optional

SHOW_PROPERTIES = ("Id", "Description", "LoadState", "ActiveState", "SubState", "UnitFileState", "MainPID",
                   "ActiveEnterTimestamp", "ExecMainStatus", "Result", "NRestarts", "MemoryCurrent", "FragmentPath")

_PRIORITY = {0: "emerg", 1: "alert", 2: "crit", 3: "err", 4: "warning", 5: "notice", 6: "info", 7: "debug"}


def parse_show(text: str) -> Dict[str, str]:
    """KEY=VALUE lines. Values may contain '='; only the first one splits."""
    out: Dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key] = value
    return out


def _int_or_none(value: Optional[str]) -> Optional[int]:
    if value in (None, "", "[not set]", "infinity"):
        return None
    try:
        number = int(value)
    except ValueError:
        return None
    return None if number == 18446744073709551615 else number  # UINT64_MAX means "not set"


def unit_status(text: str) -> dict:
    props = parse_show(text)
    return {
        "unit": props.get("Id"), "description": props.get("Description") or None,
        "loadState": props.get("LoadState"), "activeState": props.get("ActiveState"), "subState": props.get("SubState"),
        "enabled": props.get("UnitFileState") or None, "mainPid": _int_or_none(props.get("MainPID")) or None,
        "since": props.get("ActiveEnterTimestamp") or None, "result": props.get("Result") or None,
        "exitStatus": _int_or_none(props.get("ExecMainStatus")), "restarts": _int_or_none(props.get("NRestarts")),
        "memoryBytes": _int_or_none(props.get("MemoryCurrent")), "file": props.get("FragmentPath") or None,
        "exists": props.get("LoadState") not in (None, "not-found"),
    }


def parse_list_units(text: str) -> List[dict]:
    """`systemctl list-units --plain --no-legend`: UNIT LOAD ACTIVE SUB DESCRIPTION.

    Older systemd marks failed units with a leading '●' even in plain mode; it is dropped.
    """
    out = []
    for line in text.splitlines():
        line = line.strip().lstrip("●*").strip()
        if not line:
            continue
        parts = line.split(None, 4)
        if len(parts) < 4:
            continue
        out.append({"unit": parts[0], "load": parts[1], "active": parts[2], "sub": parts[3],
                    "description": parts[4] if len(parts) > 4 else ""})
    return out


def _message(value) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, list):  # journald sends non-UTF-8 messages as a byte array
        return bytes(b & 0xFF for b in value if isinstance(b, int)).decode("utf-8", "replace")
    return str(value)


def parse_journal(text: str) -> List[dict]:
    """`journalctl -o json`: one JSON object per line."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        try:
            usec = int(entry.get("__REALTIME_TIMESTAMP", "0"))
        except (TypeError, ValueError):
            usec = 0
        try:
            priority = int(entry.get("PRIORITY", 6))
        except (TypeError, ValueError):
            priority = 6
        pid = entry.get("_PID")
        out.append({"time": usec / 1e6 if usec else None, "priority": priority, "level": _PRIORITY.get(priority, str(priority)),
                    "unit": entry.get("_SYSTEMD_UNIT") or entry.get("UNIT"), "identifier": entry.get("SYSLOG_IDENTIFIER"),
                    "pid": int(pid) if isinstance(pid, str) and pid.isdigit() else None, "message": _message(entry.get("MESSAGE"))})
    return out


def parse_timedatectl(text: str) -> dict:
    """`timedatectl show`."""
    props = parse_show(text)

    def flag(name):
        value = props.get(name)
        return None if value is None else value == "yes"

    return {"timezone": props.get("Timezone"), "localRtc": flag("LocalRTC"), "ntpEnabled": flag("NTP"),
            "ntpSynchronized": flag("NTPSynchronized"), "canNtp": flag("CanNTP"),
            "timeUsec": props.get("TimeUSec"), "rtcTimeUsec": props.get("RTCTimeUSec") or None}
