"""BlueZ's bluetoothctl output (non-interactive: `bluetoothctl show`, `devices`, `info ADDR`)."""
from __future__ import annotations

import re
from typing import Dict, List, Optional

ADDRESS = r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}"
_DEVICE = re.compile(rf"^Device ({ADDRESS})(?: (.*))?$")
_CONTROLLER = re.compile(rf"^Controller ({ADDRESS})(?: (.*))?$")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x01|\x02")


def _clean(text: str) -> List[str]:
    return [_ANSI.sub("", line).rstrip() for line in text.splitlines()]


def parse_devices(text: str) -> List[dict]:
    """`bluetoothctl devices [Paired|Connected|Trusted]`: one 'Device ADDR Name' per line."""
    out = []
    for line in _clean(text):
        match = _DEVICE.match(line.strip())
        if match:
            out.append({"address": match.group(1).upper(), "name": match.group(2) or None})
    return out


def _properties(lines: List[str]) -> Dict[str, object]:
    props: Dict[str, object] = {}
    uuids = []
    for line in lines:
        if not line.startswith(("\t", " ")):
            continue
        key, sep, value = line.strip().partition(": ")
        if not sep:
            key, sep, value = line.strip().partition(":")
            if not sep:
                continue
        value = value.strip()
        if key == "UUID":
            uuids.append(value)
            continue
        if value in ("yes", "no"):
            props[key] = value == "yes"
        else:
            props.setdefault(key, value)
    if uuids:
        props["UUIDs"] = uuids
    return props


def parse_info(text: str) -> Optional[dict]:
    """`bluetoothctl info ADDR`."""
    lines = _clean(text)
    for index, line in enumerate(lines):
        match = _DEVICE.match(line.strip().split(" (")[0] if "(" in line else line.strip())
        if match:
            props = _properties(lines[index + 1:])
            if not props:
                return None  # "Device ADDR not available": BlueZ doesn't know it
            battery = props.get("Battery Percentage")
            percent = None
            if isinstance(battery, str):
                found = re.search(r"\((\d+)\)", battery)
                percent = int(found.group(1)) if found else None
            return {"address": match.group(1).upper(), "name": props.get("Name") or props.get("Alias"),
                    "alias": props.get("Alias"), "icon": props.get("Icon"),
                    "paired": props.get("Paired"), "bonded": props.get("Bonded"), "trusted": props.get("Trusted"),
                    "blocked": props.get("Blocked"), "connected": props.get("Connected"),
                    "batteryPercent": percent, "uuids": props.get("UUIDs", [])}
    return None


def parse_show(text: str) -> Optional[dict]:
    """`bluetoothctl show`: the default controller."""
    lines = _clean(text)
    for index, line in enumerate(lines):
        stripped = line.strip()
        match = _CONTROLLER.match(stripped.split(" (")[0] if " (" in stripped else stripped)
        if match:
            props = _properties(lines[index + 1:])
            return {"address": match.group(1).upper(), "name": props.get("Name"), "alias": props.get("Alias"),
                    "powered": props.get("Powered"), "discoverable": props.get("Discoverable"),
                    "pairable": props.get("Pairable"), "discovering": props.get("Discovering"),
                    "powerState": props.get("PowerState")}
    return None
