"""Keyboards, mice, touchpads, touchscreens and pen tablets from /proc/bus/input/devices.

Each device is a block of lines (I: ids, N: name, P: phys, S: sysfs, U: uniq,
H: handlers, B: capability bitmaps). A device is classified the way udev's
input_id builtin (test_pointers) does it, from the bitmaps rather than the name:

  keyboard     has EV_KEY and every key from KEY_ESC (1) to KEY_S (31), so a power
               button or a media-key "Consumer Control" interface isn't one
  tablet       absolute X/Y (or multitouch X/Y) with BTN_TOOL_PEN or BTN_STYLUS
  touchpad     absolute X/Y with BTN_TOOL_FINGER, no pen, and not INPUT_PROP_DIRECT
  mouse        relative X/Y and BTN_LEFT, or absolute X/Y and BTN_LEFT without a
               finger or pen tool: the QEMU/VMware "USB Tablet" absolute pointer
  touchscreen  absolute X/Y with BTN_TOUCH or INPUT_PROP_DIRECT (or multitouch
               X/Y on a direct device)

Joysticks, accelerometers and pad buttons that udev also recognises aren't
listed. Unverified on a real Linux system: tested with recorded
/proc/bus/input/devices text only.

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
ABS_MT_POSITION_X, ABS_MT_POSITION_Y = 0x35, 0x36
BTN_LEFT, BTN_TOOL_PEN, BTN_TOOL_FINGER, BTN_TOUCH, BTN_STYLUS = 0x110, 0x140, 0x145, 0x14A, 0x14B
INPUT_PROP_DIRECT = 0x01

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
    absolute = _bits(bitmaps.get("ABS"), word_bits)
    props = _bits(bitmaps.get("PROP"), word_bits)
    has_abs = EV_ABS in ev and ABS_X in absolute and ABS_Y in absolute
    has_mt = EV_ABS in ev and ABS_MT_POSITION_X in absolute and ABS_MT_POSITION_Y in absolute
    has_rel = EV_REL in ev and REL_X in rel and REL_Y in rel
    pen = BTN_TOOL_PEN in keys or BTN_STYLUS in keys
    finger_no_pen = BTN_TOOL_FINGER in keys and BTN_TOOL_PEN not in keys
    button = BTN_LEFT in keys
    direct = INPUT_PROP_DIRECT in props
    if has_abs:
        if pen:
            return "tablet"
        if finger_no_pen and not direct:
            return "touchpad"
        if button:
            return "mouse"
        if BTN_TOUCH in keys or direct:
            return "touchscreen"
    if has_mt and not has_abs:
        if pen:
            return "tablet"
        if direct:
            return "touchscreen"
        if finger_no_pen:
            return "touchpad"
    if has_rel and button:
        return "mouse"
    return None


def input_devices(root: str = "/", word_bits: int = 64) -> Optional[List[dict]]:
    """Keyboards, mice, touchpads, touchscreens and pen tablets; None when /proc/bus/input/devices can't be read."""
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
