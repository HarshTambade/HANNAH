"""Bluetooth through BlueZ: known devices, power, pairing, connecting, disconnecting and forgetting."""
from __future__ import annotations

from .. import syscmd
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


# ---- the controller and pairings (hardware: they change the radio and the system's bonds) ------

def _power_argv(params):
    commands = []
    if params["state"] == "on" and syscmd.runner().which("rfkill"):
        commands.append(["rfkill", "unblock", "bluetooth"])  # a soft block makes 'power on' fail with org.bluez.Error.Blocked
    return commands + [["bluetoothctl", "power", params["state"]], ["bluetoothctl", "show"]]


def _controller(_params, results):
    return bluez.parse_show(stdout(results)) or {"address": None, "powered": None}


action(
    id="bluetooth.power", title="Turn Bluetooth on or off",
    description="Power the Bluetooth controller on (lifting a soft rfkill block first) or off, then read the "
                "controller back to confirm.",
    risk=Risk.HARDWARE, params=obj({"state": {"type": "string", "enum": ["on", "off"]}}, ("state",)),
    needs=("bluetoothctl",), category="bluetooth", timeout=30.0,
    build=_power_argv, parse=_controller,
    verify=lambda p, parsed: verified(parsed.get("powered") is (p["state"] == "on"),
                                      "No Bluetooth controller answered." if parsed.get("address") is None else
                                      f"Bluetooth is {'on' if parsed.get('powered') else 'off'}.", parsed),
    examples=("Turn on Bluetooth", "Switch Bluetooth off"),
)


action(
    id="bluetooth.pair", title="Pair a Bluetooth device",
    description="Pair with a device that is in pairing mode and already discovered (it shows in the device list), "
                "trust it so it reconnects by itself, then read its state back. Devices that ask for a PIN or "
                "passkey must be paired in Settings instead.",
    risk=Risk.HARDWARE, params=obj({"address": ADDRESS}, ("address",)), needs=("bluetoothctl",),
    category="bluetooth", timeout=60.0,
    build=lambda p: [["bluetoothctl", "--timeout", "30", "pair", p["address"].upper()],
                     ["bluetoothctl", "trust", p["address"].upper()],
                     ["bluetoothctl", "info", p["address"].upper()]],
    parse=_info,
    verify=lambda p, parsed: verified(parsed.get("paired") is True,
                                      f"{parsed.get('name') or p['address']} is {'paired' if parsed.get('paired') else 'not paired'}"
                                      f"{' and trusted' if parsed.get('trusted') else ''}.", parsed),
    examples=("Pair the speaker AA:BB:CC:DD:EE:FF", "Pair my new headphones"),
)


def _removed(params, results):
    address = params["address"].upper()
    known = bluez.parse_devices(stdout(results))
    return {"address": address, "known": any(d["address"] == address for d in known), "devices": len(known)}


action(
    id="bluetooth.remove", title="Forget a Bluetooth device",
    description="Remove a device's pairing from this computer (it must be paired again to reconnect), then check "
                "BlueZ no longer lists it.",
    risk=Risk.HARDWARE, params=obj({"address": ADDRESS}, ("address",)), needs=("bluetoothctl",),
    category="bluetooth", reversible=False,
    build=lambda p: [["bluetoothctl", "remove", p["address"].upper()], ["bluetoothctl", "devices"]],
    parse=_removed,
    verify=lambda p, parsed: verified(not parsed["known"],
                                      f"{parsed['address']} is {'still' if parsed['known'] else 'no longer'} known to this computer.",
                                      parsed),
    examples=("Forget my old headphones", "Unpair Bluetooth device 11:22:33:44:55:66"),
)
