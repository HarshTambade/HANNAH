"""Networking through NetworkManager: status, Wi-Fi, saved profiles, addressing, DNS and a hotspot."""
from __future__ import annotations

import ipaddress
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


# ---- saved connection profiles ----------------------------------------------------------------
#
# A profile is named with nmcli's "id" keyword, so a name can never be read as a UUID, a D-Bus
# path or an option. Names that start with '-' or hold control characters are refused anyway.

PROFILE = {"type": "string", "minLength": 1, "maxLength": 100, "pattern": r"[^\x00-\x1f\x7f-][^\x00-\x1f\x7f]*"}
IFNAME = {"type": "string", "minLength": 1, "maxLength": 15, "pattern": r"[A-Za-z0-9_][A-Za-z0-9_.-]*"}
IP_TEXT = {"type": "string", "minLength": 2, "maxLength": 45, "pattern": r"[0-9A-Fa-f:][0-9A-Fa-f.:]*"}
IPV4 = {"type": "string", "minLength": 7, "maxLength": 15, "pattern": r"[0-9]{1,3}(\.[0-9]{1,3}){3}"}
IPV4_CIDR = {"type": "string", "minLength": 9, "maxLength": 18, "pattern": r"[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]{1,2}"}
APPLY = {"type": "boolean"}
CONNECTIONS = ["nmcli", "-t", "-f", ",".join(nmcli.CONNECTION_FIELDS), "connection", "show"]
IP_PROPERTIES = ("ipv4.method", "ipv4.addresses", "ipv4.gateway", "ipv4.dns", "ipv4.ignore-auto-dns",
                 "ipv6.dns", "ipv6.ignore-auto-dns")


def _up(profile: str) -> list:
    return ["nmcli", "--wait", "45", "connection", "up", "id", profile]


def _show_ip(profile: str) -> list:
    return ["nmcli", "-t", "-f", ",".join(IP_PROPERTIES), "connection", "show", "id", profile]


def _find_profile(name: str, text: str):
    return next((row for row in nmcli.connections(text) if row["name"] == name), None)


action(
    id="network.connections", title="List saved network connections",
    description="Every connection profile NetworkManager has saved (Wi-Fi, Ethernet, VPN, hotspot), with its type, "
                "whether it connects automatically and whether it is active now.",
    risk=Risk.READ, params=obj({}), needs=("nmcli",), category="network",
    build=lambda p: [CONNECTIONS],
    parse=lambda p, results: {"connections": nmcli.connections(stdout(results))},
    examples=("Which networks has this computer saved?", "List my network connections", "Show my saved Wi-Fi profiles"),
)


def _profile_state(params, results):
    row = _find_profile(params["profile"], stdout(results))
    if row is None:
        return {"profile": params["profile"], "found": False, "active": False, "state": None, "device": None}
    return {"profile": row["name"], "found": True, "active": row["active"], "state": row["state"], "device": row["device"]}


def _profile_detail(params, parsed) -> str:
    if not parsed["found"]:
        return f"{params['profile']} isn't a saved profile."
    return f"{params['profile']} is {parsed['state'] or 'not active'}" + (f" on {parsed['device']}." if parsed["device"] else ".")


action(
    id="network.up", title="Turn on a network connection",
    description="Activate a saved NetworkManager profile by name, then read the profile list back to confirm it is activated.",
    risk=Risk.PRIVILEGED, params=obj({"profile": PROFILE}, ("profile",)), needs=("nmcli",), category="network",
    timeout=60.0,
    build=lambda p: [_up(p["profile"]), CONNECTIONS],
    parse=_profile_state,
    verify=lambda p, parsed: verified(parsed["active"] and parsed["state"] == "activated", _profile_detail(p, parsed), parsed),
    examples=("Connect the Ethernet profile 'Wired connection 1'", "Bring up my office VPN connection"),
)

action(
    id="network.down", title="Turn off a network connection",
    description="Deactivate a saved NetworkManager profile by name (it stays saved), then confirm it is no longer active.",
    risk=Risk.PRIVILEGED, params=obj({"profile": PROFILE}, ("profile",)), needs=("nmcli",), category="network",
    build=lambda p: [["nmcli", "connection", "down", "id", p["profile"]], CONNECTIONS],
    parse=_profile_state,
    verify=lambda p, parsed: verified(not parsed["active"], _profile_detail(p, parsed), parsed),
    examples=("Disconnect the VPN connection", "Turn off the connection called 'Wired connection 1'"),
)


def _ip_properties(params, results):
    props = nmcli.properties(stdout(results))
    return {"profile": params["profile"], "method": props.get("ipv4.method") or None,
            "addresses": nmcli.as_list(props.get("ipv4.addresses")), "gateway": props.get("ipv4.gateway") or None,
            "dns": nmcli.as_list(props.get("ipv4.dns")), "ignoreAutoDns": props.get("ipv4.ignore-auto-dns") == "yes",
            "dns6": nmcli.as_list(props.get("ipv6.dns")), "ignoreAutoDns6": props.get("ipv6.ignore-auto-dns") == "yes",
            "applied": bool(params.get("apply"))}


def _applied_note(params) -> str:
    return "" if params.get("apply") else " It takes effect the next time the connection comes up."


def _addresses_check(values, what: str, version=None):
    errors, seen = [], set()
    for value in values:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            errors.append(f"{value!r} isn't an IP address ({what}).")
            continue
        if version and address.version != version:
            errors.append(f"{value} isn't an IPv{version} address ({what}).")
        if address.is_unspecified or address.is_multicast:
            errors.append(f"{value} can't be used as {what}.")
        if address in seen:
            errors.append(f"{value} is listed twice.")
        seen.add(address)
    return errors


def _dns_check(params):
    return _addresses_check(params["servers"], "a DNS server")


def _split_family(servers):
    v4 = [s for s in servers if ipaddress.ip_address(s).version == 4]
    v6 = [s for s in servers if ipaddress.ip_address(s).version == 6]
    return v4, v6


def _dns_argv(params):
    profile = params["profile"]
    argv = ["nmcli", "connection", "modify", "id", profile]
    if not params["servers"]:
        argv += ["ipv4.dns", "", "ipv4.ignore-auto-dns", "no", "ipv6.dns", "", "ipv6.ignore-auto-dns", "no"]
    else:
        v4, v6 = _split_family(params["servers"])
        if v4:
            argv += ["ipv4.dns", ",".join(v4), "ipv4.ignore-auto-dns", "yes"]
        if v6:
            argv += ["ipv6.dns", ",".join(v6), "ipv6.ignore-auto-dns", "yes"]
    return [argv] + ([_up(profile)] if params.get("apply") else []) + [_show_ip(profile)]


def _same_addresses(found, want) -> bool:
    try:
        return {ipaddress.ip_address(item) for item in found} == want
    except ValueError:
        return False


def _dns_verify(params, parsed):
    if not params["servers"]:
        ok = not parsed["dns"] and not parsed["dns6"] and not parsed["ignoreAutoDns"] and not parsed["ignoreAutoDns6"]
        return verified(ok, f"{params['profile']} {'uses' if ok else 'does not yet use'} the DNS servers the network provides."
                        + _applied_note(params), parsed)
    v4, v6 = _split_family(params["servers"])
    ok4 = not v4 or (_same_addresses(parsed["dns"], {ipaddress.ip_address(s) for s in v4}) and parsed["ignoreAutoDns"])
    ok6 = not v6 or (_same_addresses(parsed["dns6"], {ipaddress.ip_address(s) for s in v6}) and parsed["ignoreAutoDns6"])
    shown = ", ".join(parsed["dns"] + parsed["dns6"]) or "none"
    return verified(ok4 and ok6, f"{params['profile']} DNS servers: {shown}." + _applied_note(params), parsed)


action(
    id="network.set_dns", title="Set the DNS servers of a connection",
    description="Use these DNS servers on a saved profile instead of the ones the network hands out (IPv4 and IPv6 "
                "servers go to their own family; a family you give no server for is left as it is). An empty list "
                "goes back to the network's DNS. With apply, the connection is restarted so it takes effect now. "
                "The profile is read back to confirm.",
    risk=Risk.PRIVILEGED,
    params=obj({"profile": PROFILE, "servers": {"type": "array", "items": IP_TEXT, "minItems": 0, "maxItems": 4},
                "apply": APPLY}, ("profile", "servers")),
    needs=("nmcli",), category="network", timeout=75.0, extra_check=_dns_check,
    build=_dns_argv, parse=_ip_properties, verify=_dns_verify,
    examples=("Use 1.1.1.1 and 9.9.9.9 as DNS on HomeNet", "Set my DNS to 8.8.8.8", "Go back to automatic DNS on HomeNet"),
)


def _static_check(params):
    try:
        interface = ipaddress.IPv4Interface(params["address"])
    except ValueError:
        return [f"{params['address']!r} isn't an IPv4 address with a prefix length, like 192.168.1.50/24."]
    network = interface.network
    errors = []
    if not 8 <= network.prefixlen <= 32:
        errors.append("The prefix length must be between 8 and 32.")
    if network.prefixlen < 31 and interface.ip in (network.network_address, network.broadcast_address):
        kind = "own" if interface.ip == network.network_address else "broadcast"
        errors.append(f"{interface.ip} is the network's {kind} address, not one a computer can use.")
    if interface.ip.is_unspecified or interface.ip.is_multicast or interface.ip.is_loopback:
        errors.append(f"{interface.ip} can't be this computer's address.")
    if params.get("gateway"):
        gateway_errors = _addresses_check([params["gateway"]], "the gateway", 4)
        errors += gateway_errors
        if not gateway_errors:
            gateway = ipaddress.IPv4Address(params["gateway"])
            if gateway not in network:
                errors.append(f"The gateway {gateway} isn't in {network}.")
            elif gateway == interface.ip:
                errors.append("The gateway can't be this computer's own address.")
    errors += _addresses_check(params.get("dns") or [], "a DNS server", 4)
    return errors


def _static_argv(params):
    profile = params["profile"]
    argv = ["nmcli", "connection", "modify", "id", profile, "ipv4.method", "manual",
            "ipv4.addresses", params["address"], "ipv4.gateway", params.get("gateway") or ""]
    if params.get("dns"):
        argv += ["ipv4.dns", ",".join(params["dns"]), "ipv4.ignore-auto-dns", "yes"]
    return [argv] + ([_up(profile)] if params.get("apply") else []) + [_show_ip(profile)]


def _static_verify(params, parsed):
    want = ipaddress.IPv4Interface(params["address"])
    try:
        has_address = any(ipaddress.ip_interface(item) == want for item in parsed["addresses"])
    except ValueError:
        has_address = False
    gateway_ok = (parsed["gateway"] or None) == (params.get("gateway") or None)
    dns_ok = not params.get("dns") or _same_addresses(parsed["dns"], {ipaddress.ip_address(s) for s in params["dns"]})
    ok = parsed["method"] == "manual" and has_address and gateway_ok and dns_ok
    return verified(ok, f"{params['profile']}: IPv4 {parsed['method']}, addresses {', '.join(parsed['addresses']) or 'none'}, "
                        f"gateway {parsed['gateway'] or 'none'}." + _applied_note(params), parsed)


action(
    id="network.set_static_ip", title="Give a connection a fixed IPv4 address",
    description="Set a saved profile to a manual IPv4 address (with prefix length), an optional gateway and optional "
                "DNS servers. With apply, the connection is restarted so it takes effect now. The profile is read back.",
    risk=Risk.PRIVILEGED,
    params=obj({"profile": PROFILE, "address": IPV4_CIDR, "gateway": IPV4,
                "dns": {"type": "array", "items": IPV4, "minItems": 1, "maxItems": 4}, "apply": APPLY},
               ("profile", "address")),
    needs=("nmcli",), category="network", timeout=75.0, extra_check=_static_check,
    build=_static_argv, parse=_ip_properties, verify=_static_verify,
    examples=("Give this computer the fixed address 192.168.1.50/24 on HomeNet with gateway 192.168.1.1",
              "Set a static IP on the wired connection"),
)


def _dhcp_verify(params, parsed):
    ok = parsed["method"] == "auto" and not parsed["addresses"] and not parsed["gateway"]
    fixed = f", fixed addresses {', '.join(parsed['addresses'])}" if parsed["addresses"] else ""
    return verified(ok, f"{params['profile']}: IPv4 {parsed['method']}{fixed}." + _applied_note(params), parsed)


def _dhcp_argv(params):
    profile = params["profile"]
    argv = ["nmcli", "connection", "modify", "id", profile, "ipv4.method", "auto", "ipv4.addresses", "", "ipv4.gateway", ""]
    return [argv] + ([_up(profile)] if params.get("apply") else []) + [_show_ip(profile)]


action(
    id="network.set_dhcp", title="Get a connection's IPv4 address automatically",
    description="Set a saved profile back to DHCP (automatic IPv4) and clear its fixed addresses and gateway. With "
                "apply, the connection is restarted so it takes effect now. The profile is read back.",
    risk=Risk.PRIVILEGED, params=obj({"profile": PROFILE, "apply": APPLY}, ("profile",)),
    needs=("nmcli",), category="network", timeout=75.0,
    build=_dhcp_argv, parse=_ip_properties, verify=_dhcp_verify,
    examples=("Switch HomeNet back to DHCP", "Get the wired connection's address automatically again"),
)


# ---- hotspot ----------------------------------------------------------------------------------
#
# NetworkManager makes up the password itself: nmcli is never handed one, so no secret is in any
# argv. It isn't returned either; `nmcli device wifi show-password` shows it to the person.

HOTSPOT_PROFILE = "HANNAH Hotspot"
HOTSPOT_SSID = {"type": "string", "minLength": 1, "maxLength": 32, "pattern": r"[^\x00-\x1f\x7f-][^\x00-\x1f\x7f]*"}


def _hotspot_check(params):
    if params["state"] == "stop":
        extra = [key for key in ("ssid", "interface") if key in params]
        return [f"Stopping the hotspot takes no {' or '.join(extra)}."] if extra else []
    return [] if _wifi_interface(params) else ["No Wi-Fi interface was found on this computer."]


def _hotspot_argv(params):
    if params["state"] == "stop":
        return [["nmcli", "connection", "down", "id", HOTSPOT_PROFILE], CONNECTIONS]
    argv = ["nmcli", "--wait", "45", "device", "wifi", "hotspot", "ifname", _wifi_interface(params),
            "con-name", HOTSPOT_PROFILE]
    if params.get("ssid"):
        argv += ["ssid", params["ssid"]]
    return [argv, CONNECTIONS]


def _hotspot_state(params, results):
    row = _find_profile(HOTSPOT_PROFILE, stdout(results))
    running = bool(row and row["active"] and row["state"] == "activated")
    return {"profile": HOTSPOT_PROFILE, "running": running, "device": row["device"] if row else None,
            "state": row["state"] if row else None,
            "password": "Shown by 'nmcli device wifi show-password'; HANNAH doesn't read or keep it." if running else None}


action(
    id="network.hotspot", title="Start or stop a Wi-Fi hotspot",
    description="Share this computer's connection over Wi-Fi as a hotspot (NetworkManager picks the password), or stop "
                "it, then read the profile list back to confirm. While it runs, that Wi-Fi interface isn't on any other network.",
    risk=Risk.PRIVILEGED,
    params=obj({"state": {"type": "string", "enum": ["start", "stop"]}, "ssid": HOTSPOT_SSID, "interface": IFNAME},
               ("state",)),
    needs=("nmcli",), category="network", timeout=60.0, extra_check=_hotspot_check,
    build=_hotspot_argv, parse=_hotspot_state,
    verify=lambda p, parsed: verified(parsed["running"] == (p["state"] == "start"),
                                      f"The hotspot is {'running on ' + str(parsed['device']) if parsed['running'] else 'off'}.",
                                      parsed),
    examples=("Start a Wi-Fi hotspot", "Share my internet with my phone", "Stop the hotspot"),
)
