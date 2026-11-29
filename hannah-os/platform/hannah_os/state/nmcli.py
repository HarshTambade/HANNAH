"""NetworkManager's terse output (`nmcli -t -f FIELDS ...`).

In terse mode fields are separated by ':' and a literal ':' or '\\' inside a
value is escaped with a backslash (a BSSID prints as 'AA\\:BB\\:...').
"""
from __future__ import annotations

from typing import List, Sequence

DEVICE_FIELDS = ("DEVICE", "TYPE", "STATE", "CONNECTION")
ACTIVE_FIELDS = ("NAME", "UUID", "TYPE", "DEVICE")
GENERAL_FIELDS = ("STATE", "CONNECTIVITY", "WIFI", "NETWORKING")
WIFI_FIELDS = ("IN-USE", "BSSID", "SSID", "CHAN", "FREQ", "RATE", "SIGNAL", "SECURITY")


def split_terse(line: str) -> List[str]:
    fields, current, escaped = [], [], False
    for char in line:
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
    fields.append("".join(current))
    return fields


def parse_terse(text: str, fields: Sequence[str]) -> List[dict]:
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        values = split_terse(line)
        if len(values) < len(fields):
            values += [""] * (len(fields) - len(values))
        rows.append({name.lower(): value for name, value in zip(fields, values)})
    return rows


def devices(text: str) -> List[dict]:
    rows = parse_terse(text, DEVICE_FIELDS)
    for row in rows:
        row["connection"] = row["connection"] or None
    return rows


def active_connections(text: str) -> List[dict]:
    return parse_terse(text, ACTIVE_FIELDS)


def general(text: str) -> dict:
    rows = parse_terse(text, GENERAL_FIELDS)
    return rows[0] if rows else {}


def wifi_networks(text: str) -> List[dict]:
    """`nmcli -t -f IN-USE,BSSID,SSID,CHAN,FREQ,RATE,SIGNAL,SECURITY device wifi list`, strongest first, one row per BSSID."""
    out = []
    for row in parse_terse(text, WIFI_FIELDS):
        try:
            signal = int(row["signal"])
        except ValueError:
            signal = None
        try:
            channel = int(row["chan"])
        except ValueError:
            channel = None
        try:
            mhz = int(row["freq"].split()[0])
        except (ValueError, IndexError):
            mhz = None
        band = None if mhz is None else "2.4 GHz" if mhz < 3000 else "5 GHz" if mhz < 5925 else "6 GHz"
        security = row["security"].strip()
        out.append({"inUse": row["in-use"].strip() == "*", "bssid": row["bssid"], "ssid": row["ssid"] or None,
                    "channel": channel, "frequencyMHz": mhz, "band": band,
                    "rate": row["rate"], "signal": signal,
                    "security": security if security and security != "--" else None})
    out.sort(key=lambda item: item["signal"] or 0, reverse=True)
    return out
