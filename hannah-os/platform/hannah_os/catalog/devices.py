"""Connected hardware: list it through the HAL, set a GPIO line, write to a serial port."""
from __future__ import annotations

import json
import os
import re
import sys

from .. import hal
from ..actions import Risk, action
from ..hal import serial_write
from ..schema import obj
from ..state import under
from .common import caller, stdout, sysroot, verified

CHIP = {"type": "string", "pattern": r"gpiochip\d{1,3}"}
PORT = {"type": "string", "maxLength": 255, "pattern": r"/dev/serial/by-id/[A-Za-z0-9_.:+,=-]+|/dev/tty(USB|ACM|S|AMA)\d{1,3}"}
TTY = re.compile(r"/dev/tty(USB|ACM|S|AMA)\d{1,3}")


def _list(params, _results):
    who = caller(params)
    return hal.enumerate_devices(sysroot(), hal.Caller(who["uid"], who.get("groups", [])))


action(
    id="devices.list", title="List connected hardware",
    description="USB, serial, I2C, SPI, GPIO, CAN, Ethernet, Wi-Fi, Bluetooth, cameras and sound cards, each with its "
                "driver, permissions, what HANNAH can do with it, what it needs and its limits.",
    risk=Risk.READ, params=obj({}), build=lambda p: [], category="devices", parse=_list,
    examples=("What hardware is connected?", "Is my Arduino plugged in?", "Which serial ports do I have?",
              "Is there a camera?"),
)


def _gpio_check(params):
    root = sysroot()
    node = f"/dev/{params['chip']}"
    if not os.path.exists(under(root, node)):
        return [f"{node} doesn't exist on this computer."]
    for claim in hal.claims(root):
        if claim["path"] == node and (claim["lines"] is None or params["line"] in claim["lines"]):
            return [f"Line {params['line']} of {params['chip']} is claimed by {claim['owner']} ({claim['reason']}); HANNAH won't drive it."]
    return []


action(
    id="gpio.set", title="Set a GPIO output line",
    description="Drive one GPIO line high or low with libgpiod's gpioset, then read it back with gpioget. "
                "The line may return to its default once gpioset exits, which the read-back shows.",
    risk=Risk.HARDWARE,
    params=obj({"chip": CHIP, "line": {"type": "integer", "minimum": 0, "maximum": 1023},
                "value": {"type": "integer", "enum": [0, 1]}}, ("chip", "line", "value")),
    needs=("gpioset", "gpioget"), category="devices", extra_check=_gpio_check, timeout=15.0,
    build=lambda p: [["gpioset", "--chip", p["chip"], "--toggle", "0", f"{p['line']}={p['value']}"],
                     ["gpioget", "--chip", p["chip"], "--as-is", "--numeric", str(p["line"])]],
    parse=lambda p, results: {"chip": p["chip"], "line": p["line"], "readBack": stdout(results).strip()},
    verify=lambda p, parsed: verified(parsed["readBack"] == str(p["value"]),
                                      f"{p['chip']} line {p['line']} reads {parsed['readBack'] or 'nothing'}.", parsed),
    examples=("Turn on GPIO line 17", "Set pin 4 on gpiochip0 low", "Switch the relay on line 22 off"),
)


def _serial_check(params):
    root = sysroot()
    port = params["port"]
    real = under(root, port)
    if not os.path.exists(real):
        return [f"{port} doesn't exist on this computer."]
    target = os.path.realpath(real)
    shown = "/" + os.path.relpath(target, os.path.realpath(root)) if root != "/" else target
    if not TTY.fullmatch(shown):
        return [f"{port} points at {shown}, which isn't a USB, ACM or UART serial port."]
    claim = hal.claimed_by(port, root)
    if claim:
        return [f"{port} is claimed by {claim['owner']} ({claim['reason']}); HANNAH won't write to it."]
    return []


def _serial_parse(params, results):
    try:
        return json.loads(stdout(results) or "{}")
    except ValueError:
        return {"written": None}


action(
    id="serial.write", title="Write to a serial port",
    description="Open a serial port in raw mode at a baud rate, write the given bytes and wait until they're sent. "
                "Nothing is read back from the device.",
    risk=Risk.HARDWARE,
    params=obj({"port": PORT, "baud": {"type": "integer", "enum": sorted(serial_write.BAUD) or [9600, 115200]},
                "data_hex": {"type": "string", "pattern": r"([0-9A-Fa-f]{2}){1,4096}"}}, ("port", "baud", "data_hex")),
    category="devices", extra_check=_serial_check, timeout=30.0,
    build=lambda p: [[sys.executable, "-I", os.path.abspath(serial_write.__file__), p["port"], str(p["baud"]), p["data_hex"]]],
    parse=_serial_parse,
    verify=lambda p, parsed: verified(parsed.get("written") == len(p["data_hex"]) // 2,
                                      f"The driver accepted {parsed.get('written')} of {len(p['data_hex']) // 2} bytes "
                                      "(the device's reply isn't read).", parsed),
    examples=("Send 'hello' to the Arduino on /dev/ttyACM0 at 115200", "Write bytes 01 02 03 to /dev/ttyUSB0 at 9600"),
)
