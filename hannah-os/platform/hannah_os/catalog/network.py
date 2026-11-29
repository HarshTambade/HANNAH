"""Networking through NetworkManager: status, Wi-Fi scan, connect and disconnect."""
from __future__ import annotations

import json

from ..actions import Risk, action
from ..schema import obj
from ..state import nmcli, sysfs
from .common import SecretFile, stdout, sysroot, verified

IFACE = {"type": "string", "minLength": 1, "maxLength": 15, "pattern": r"[A-Za-z0-9_.-]+"}
SSID = {"type": "string", "minLength": 1, "maxLength": 32, "pattern": r"[^\x00-\x1f\x7f]+"}
PSK = {"type": "string", "minLength": 8, "maxLength": 64, "pattern": r"[\x20-\x7e]{8,63}|[0-9A-Fa-f]{64}", "secret": True}


def _addresses(text: str) -> dict:
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return {}
    out = {}
    for item in data if isinstance(data, list) else []:
        out[item.get("ifname")] = [f"{a.get('local')}/{a.get('prefixlen')}" for a in item.get("addr_info", [])
                                   if a.get("local") and a.get("scope") != "host"]
    return out


def _status(_params, results):
    general = nmcli.general(stdout(results, 0))
    devices = nmcli.devices(stdout(results, 1))
    active = nmcli.active_connections(stdout(results, 2))
    addresses = _addresses(stdout(results, 3))
    by_name = {iface["name"]: iface for iface in sysfs.net_interfaces(sysroot())}
    for device in devices:
        device["addresses"] = addresses.get(device["device"], [])
        info = by_name.get(device["device"])
        if info:
            device.update(mac=info["mac"], speedMbps=info["speedMbps"], driver=info["driver"])
    return {"state": general.get("state"), "connectivity": general.get("connectivity"),
            "wifiRadio": general.get("wifi"), "networking": general.get("networking"),
            "devices": [d for d in devices if d["type"] not in ("loopback",)], "active": active}


action(
    id="network.status", title="Show the network status",
    description="NetworkManager's overall state and connectivity, every device and its connection, active profiles and addresses.",
    risk=Risk.READ, params=obj({}), needs=("nmcli", "ip"), category="network",
    build=lambda p: [["nmcli", "-t", "-f", ",".join(nmcli.GENERAL_FIELDS), "general"],
                     ["nmcli", "-t", "-f", ",".join(nmcli.DEVICE_FIELDS), "device"],
                     ["nmcli", "-t", "-f", ",".join(nmcli.ACTIVE_FIELDS), "connection", "show", "--active"],
                     ["ip", "-j", "address", "show"]],
    parse=_status,
    examples=("Am I connected to the internet?", "What network am I on?", "Show my IP address", "Why is my network down?"),
)

action(
    id="wifi.scan", title="Scan for Wi-Fi networks",
    description="Nearby Wi-Fi networks with signal, band and security, strongest first (rescans if the list is stale).",
    risk=Risk.READ, params=obj({}), needs=("nmcli",), category="network",
    build=lambda p: [["nmcli", "-t", "-f", ",".join(nmcli.WIFI_FIELDS), "device", "wifi", "list", "--rescan", "auto"]],
    parse=lambda p, results: {"networks": nmcli.wifi_networks(stdout(results))},
    examples=("What Wi-Fi networks are around?", "Scan for wifi", "Which Wi-Fi has the best signal?"),
)

ACTIVE_WIFI = ["nmcli", "-t", "-f", "ACTIVE,SSID,DEVICE", "device", "wifi", "list", "--rescan", "no"]


def _connect_argv(params):
    argv = ["nmcli", "--wait", "45"]
    if params.get("password"):
        # nmcli's own secret agent answers NetworkManager's request from this file; the key never appears in argv.
        argv += ["--passwd-file", SecretFile(f"802-11-wireless-security.psk:{params['password']}\n", "wifi-psk")]
    argv += ["device", "wifi", "connect", params["ssid"]]
    if params.get("interface"):
        argv += ["ifname", params["interface"]]
    return [argv, ACTIVE_WIFI]


def _active_ssids(_params, results):
    rows = nmcli.parse_terse(stdout(results), ("ACTIVE", "SSID", "DEVICE"))
    return {"active": [{"ssid": row["ssid"], "device": row["device"]} for row in rows if row["active"] == "yes"]}


action(
    id="wifi.connect", title="Connect to a Wi-Fi network",
    description="Join a Wi-Fi network with NetworkManager (the password goes through a private file, never the command line), "
                "then confirm it is the active network.",
    risk=Risk.PRIVILEGED,
    params=obj({"ssid": SSID, "password": PSK, "interface": IFACE}, ("ssid",)),
    build=_connect_argv, needs=("nmcli",), category="network", parse=_active_ssids, timeout=60.0,
    verify=lambda p, parsed: verified(any(item["ssid"] == p["ssid"] for item in parsed["active"]),
                                      f"Active Wi-Fi: {', '.join(i['ssid'] for i in parsed['active']) or 'none'}.", parsed),
    examples=("Connect to the Wi-Fi called HomeNet", "Join the office wifi, the password is on the wall",
              "Switch to my phone's hotspot"),
)


def _wifi_interface(params):
    if params.get("interface"):
        return params["interface"]
    for iface in sysfs.net_interfaces(sysroot()):
        if iface["kind"] == "wifi":
            return iface["name"]
    return None


def _disconnect_check(params):
    return [] if _wifi_interface(params) else ["No Wi-Fi interface was found on this computer."]


def _device_state(params, results):
    iface = _wifi_interface(params)
    for row in nmcli.devices(stdout(results)):
        if row["device"] == iface:
            return {"device": iface, "state": row["state"], "connection": row["connection"]}
    return {"device": iface, "state": None, "connection": None}


action(
    id="wifi.disconnect", title="Disconnect from Wi-Fi",
    description="Disconnect the Wi-Fi interface (NetworkManager won't reconnect it automatically until asked), then confirm.",
    risk=Risk.PRIVILEGED, params=obj({"interface": IFACE}), needs=("nmcli",), category="network",
    extra_check=_disconnect_check,
    build=lambda p: [["nmcli", "device", "disconnect", _wifi_interface(p)],
                     ["nmcli", "-t", "-f", ",".join(nmcli.DEVICE_FIELDS), "device"]],
    parse=_device_state,
    verify=lambda p, parsed: verified(parsed["state"] in ("disconnected", "unavailable"),
                                      f"{parsed['device']} is {parsed['state']}.", parsed),
    examples=("Disconnect from wifi", "Turn off the Wi-Fi connection on wlp2s0"),
)
