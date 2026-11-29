"""Bluetooth through BlueZ: known devices, connecting and disconnecting paired ones."""
from __future__ import annotations

from ..actions import Risk, action
from ..schema import obj
from ..state import bluez
from .common import stdout, verified

ADDRESS = {"type": "string", "pattern": bluez.ADDRESS}


def _devices(_params, results):
    controller = bluez.parse_show(stdout(results, 0))
    known = bluez.parse_devices(stdout(results, 1))
    paired = {d["address"] for d in bluez.parse_devices(stdout(results, 2))}
    connected = {d["address"] for d in bluez.parse_devices(stdout(results, 3))}
    for device in known:
        device["paired"] = device["address"] in paired
        device["connected"] = device["address"] in connected
    return {"controller": controller, "devices": known,
            "reason": None if controller else "No Bluetooth controller is available (none present, powered off or blocked)."}


action(
    id="bluetooth.devices", title="List Bluetooth devices",
    description="The Bluetooth controller's state and every device BlueZ knows, with whether each is paired and connected.",
    risk=Risk.READ, params=obj({}), needs=("bluetoothctl",), category="bluetooth",
    build=lambda p: [["bluetoothctl", "show"], ["bluetoothctl", "devices"], ["bluetoothctl", "devices", "Paired"],
                     ["bluetoothctl", "devices", "Connected"]],
    parse=_devices,
    examples=("What Bluetooth devices do I have?", "Are my headphones connected?", "Is Bluetooth on?"),
)


def _info(params, results):
    return bluez.parse_info(stdout(results)) or {"address": params["address"].upper(), "connected": None}


def _link(verb: str, title: str, want: bool, examples: tuple):
    action(
        id=f"bluetooth.{verb}", title=title,
        description=f"bluetoothctl {verb} a device that is already paired, as you, then read its state back.",
        risk=Risk.USER, runs_as="caller", params=obj({"address": ADDRESS}, ("address",)), needs=("bluetoothctl",),
        category="bluetooth", timeout=40.0,
        build=lambda p: [["bluetoothctl", "--timeout", "30", verb, p["address"].upper()],
                         ["bluetoothctl", "info", p["address"].upper()]],
        parse=_info,
        verify=lambda p, parsed: verified(parsed.get("connected") is want,
                                          f"{parsed.get('name') or p['address']} is {'connected' if parsed.get('connected') else 'not connected'}.",
                                          parsed),
        examples=examples,
    )


_link("connect", "Connect a Bluetooth device", True,
      ("Connect my headphones", "Connect the Bluetooth speaker AA:BB:CC:DD:EE:FF"))
_link("disconnect", "Disconnect a Bluetooth device", False,
      ("Disconnect my headphones", "Disconnect Bluetooth device 11:22:33:44:55:66"))
