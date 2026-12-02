"""Keyboards, mice and touchpads from /proc/bus/input/devices.

Each device is a block of lines (I: ids, N: name, P: phys, S: sysfs, U: uniq,
H: handlers, B: capability bitmaps). A device is classified the way udev's
input_id builtin does it, from the bitmaps rather than the name:

  keyboard  has EV_KEY and every key from KEY_ESC (1) to KEY_S (31), so a power
            button or a media-key "Consumer Control" interface isn't one
  mouse     has EV_REL with REL_X and REL_Y and a mouse button (BTN_LEFT)
  touchpad  has EV_ABS with ABS_X and ABS_Y and BTN_TOOL_FINGER, without BTN_STYLUS

Bitmaps are hex words of the kernel's `long`, most significant first; 64-bit
words unless told otherwise (a 32-bit kernel prints 32-bit words).
Nothing here opens an event device: reading one would see everything typed.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

from . import read_text, under

EV_KEY, EV_REL, EV_ABS = 1, 2, 3
REL_X, REL_Y = 0, 1
ABS_X, ABS_Y = 0, 1
BTN_LEFT, BTN_TOOL_FINGER, BTN_STYLUS = 0x110, 0x145, 0x14B

BUS_TYPES = {"0001": "pci", "0003": "usb", "0005": "bluetooth", "0006": "virtual", "0011": "i8042", "0018": "i2c",
             "0019": "host", "001c": "rmi", "001e": "spi"}


def _bits(value: Optional[str], word_bits: int = 64) -> set:
    """A /proc bitmap ("402000000 3803078f800d001 ...") -> the set of bit numbers that are set."""
    out = set()
    if not value:
        return out
    for index, word in enumerate(reversed(value.split())):
        try:
            number = int(word, 16)
        except ValueError:
            return set()
        bit = 0
        while number:
            if number & 1:
                out.add(index * word_bits + bit)
            number >>= 1
            bit += 1
    return out


def parse_devices(text: str) -> List[dict]:
    """/proc/bus/input/devices -> one dict per block with its raw fields."""
    out = []
    for block in re.split(r"\n\s*\n", text.strip()):
        item: Dict[str, object] = {"bitmaps": {}}
        for line in block.splitlines():
            kind, _, rest = line.partition(": ")
            rest = rest.strip()
            if kind == "I":
                item["ids"] = dict(re.findall(r"(\w+)=(\w+)", rest))
            elif kind == "N":
                item["name"] = rest[len("Name="):].strip('"') if rest.startswith("Name=") else rest
            elif kind == "P":
                item["phys"] = rest[len("Phys="):] or None
            elif kind == "S":
                item["sysfs"] = rest[len("Sysfs="):] or None
            elif kind == "U":
                item["uniq"] = rest[len("Uniq="):] or None
            elif kind == "H":
                item["handlers"] = rest[len("Handlers="):].split()
            elif kind == "B":
                key, _, value = rest.partition("=")
                item["bitmaps"][key] = value
        if "name" in item or "ids" in item:
            out.append(item)
    return out


def classify(device: dict, word_bits: int = 64) -> Optional[str]:
    bitmaps = device.get("bitmaps", {})
    ev = _bits(bitmaps.get("EV"), word_bits)
    keys = _bits(bitmaps.get("KEY"), word_bits)
    if EV_KEY in ev and all(code in keys for code in range(1, 32)):
        return "keyboard"
    rel = _bits(bitmaps.get("REL"), word_bits)
    if EV_REL in ev and REL_X in rel and REL_Y in rel and BTN_LEFT in keys:
        return "mouse"
    absolute = _bits(bitmaps.get("ABS"), word_bits)
    if EV_ABS in ev and ABS_X in absolute and ABS_Y in absolute and BTN_TOOL_FINGER in keys and BTN_STYLUS not in keys:
        return "touchpad"
    return None


def input_devices(root: str = "/", word_bits: int = 64) -> Optional[List[dict]]:
    """Keyboards, mice and touchpads; None when /proc/bus/input/devices can't be read."""
    text = read_text(under(root, "/proc/bus/input/devices"))
    if text is None:
        return None
    out = []
    for device in parse_devices(text):
        kind = classify(device, word_bits)
        if kind is None:
            continue
        ids = device.get("ids") or {}
        handlers = device.get("handlers") or []
        event = next((h for h in handlers if re.fullmatch(r"event\d+", h)), None)
        bus = (ids.get("Bus") or "").lower()
        out.append({
            "kind": kind, "name": device.get("name") or "input device", "event": event,
            "node": f"/dev/input/{event}" if event else None,
            "connection": BUS_TYPES.get(bus, bus or None), "vendorId": (ids.get("Vendor") or "").lower() or None,
            "productId": (ids.get("Product") or "").lower() or None, "phys": device.get("phys"),
            "sysfs": device.get("sysfs"), "handlers": handlers,
        })
    return out
