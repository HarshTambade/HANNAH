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


CONNECTION_FIELDS = ("NAME", "UUID", "TYPE", "DEVICE", "AUTOCONNECT", "ACTIVE", "STATE")


def connections(text: str) -> List[dict]:
    """`nmcli -t -f NAME,UUID,TYPE,DEVICE,AUTOCONNECT,ACTIVE,STATE connection show`: every saved profile."""
    out = []
    for row in parse_terse(text, CONNECTION_FIELDS):
        out.append({"name": row["name"], "uuid": row["uuid"], "type": row["type"], "device": row["device"] or None,
                    "autoconnect": row["autoconnect"] == "yes", "active": row["active"] == "yes",
                    "state": row["state"] or None})
    return out


def properties(text: str) -> dict:
    """`nmcli -t -f ipv4.method,ipv4.dns,... connection show id NAME`: one 'key:value' line per property.

    The value is everything after the first ':' (escaped colons are unescaped);
    list properties come comma-separated, or as key[1], key[2] lines, and
    as_list() reads either. nmcli shows an empty value as '' or '--'.
    """
    out: dict = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        value = value.replace("\\:", ":").replace("\\\\", "\\").strip()
        if value == "--":
            value = ""
        base = key.split("[", 1)[0].strip().lower()
        if "[" in key:
            found = out.setdefault(base, [])
            if isinstance(found, list) and value:
                found.append(value)
        else:
            out[base] = value
    return out


def as_list(value) -> List[str]:
    """A list property as properties() returned it: a list already, or comma-separated text."""
    if isinstance(value, list):
        return [item for item in value if item]
    return [item.strip() for item in str(value or "").split(",") if item.strip()]
