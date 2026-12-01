"""Bluetooth power/pairing, nmcli profiles, displays, sessions, groups, security events and containers.

Linux tools are faked: tool output is canned (CommandResult or syscmd.Recorder),
/sys and /etc come from the fakeroot tree, and the broker runs over a real
socket with the FakeExecutor. Nothing here was run against a real device.
"""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import fakeroot  # noqa: E402
from _util import recording  # noqa: E402
from brokerkit import Harness  # noqa: E402
from fakeroot import fixture  # noqa: E402

from hannah_os.actions import REGISTRY, CommandResult  # noqa: E402
from hannah_os.audit import AuditLog  # noqa: E402
from hannah_os.catalog import sessions as sessions_module  # noqa: E402
from hannah_os.catalog.common import CALLER_KEY  # noqa: E402
from hannah_os.rpc import RpcError  # noqa: E402
from hannah_os.schema import validate  # noqa: E402
from hannah_os.state import nmcli  # noqa: E402


def result(stdout, argv=("tool",), returncode=0):
    return CommandResult(argv=list(argv), returncode=returncode, stdout=stdout, stderr="", duration_ms=1)


def who(uid=1000, groups=None):
    return {"uid": uid, "gid": uid, "user": "alex", "home": "/home/alex", "groups": groups or [uid]}


def act(action_id):
    found = REGISTRY.get(action_id)
    assert found is not None, action_id
    return found


def params_ok(action_id, params):
    return validate(act(action_id).params, params) == []  # the schema alone; the semantic checks are tested below


CONNECTIONS = ("HomeNet:6c1f2a8e-5b3d-4c7e-9a10-2f4e8d9b1c33:802-11-wireless:wlp2s0:yes:yes:activated\n"
               "Wired connection 1:1b2c3d4e-0000-4000-8000-000000000001:802-3-ethernet::yes:no:\n"
               "Office VPN:2b2c3d4e-0000-4000-8000-000000000002:vpn::no:no:\n"
               "lo:8f0e3a4b-1c2d-4e5f-a6b7-c8d9e0f1a2b3:loopback:lo:no:yes:activated\n")
SESSIONS = json.dumps([
    {"session": "2", "uid": 1000, "user": "alex", "seat": "seat0", "tty": "tty2", "state": "active", "idle": False},
    {"session": "5", "uid": 1001, "user": "priya", "seat": None, "tty": "pts/1", "state": "online", "idle": False},
    {"session": "c1", "uid": 120, "user": "gdm", "seat": "seat0", "tty": "tty1", "state": "online", "idle": False},
])


class SchemaTest(unittest.TestCase):
    """Values that a tool could read as an option, or that aren't what they claim to be, never pass the schema."""

    def test_option_shaped_and_malformed_values_are_refused(self):
        refused = {
            "network.up": {"profile": "--help"}, "network.down": {"profile": "-x"},
            "network.set_dns": {"profile": "HomeNet", "servers": ["-1.1.1.1"]},
            "network.set_static_ip": {"profile": "HomeNet", "address": "192.168.1.5"},
            "network.hotspot": {"state": "start", "ssid": "-evil"},
            "bluetooth.pair": {"address": "--agent"}, "bluetooth.remove": {"address": "AA:BB:CC:DD:EE"},
            "bluetooth.power": {"state": "toggle"},
            "display.brightness": {"percent": 0}, "sessions.terminate": {"session": "-1"},
            "sessions.lock": {"session": "self;x"}, "users.set_groups": {"username": "priya", "add": ["wheel"]},
            "containers.start": {"name": "--all"}, "containers.remove": {"name": "-f"},
            "containers.create_toolbox": {"name": "dev", "image": "--privileged"},
            "security.events": {"hours": 1000},
        }
        for action_id, params in refused.items():
            self.assertTrue(act(action_id).check_params(params), action_id)
        self.assertTrue(act("display.brightness").check_params({"percent": 50, "device": "-d"}))
        self.assertTrue(act("network.hotspot").check_params({"state": "start", "interface": "-wlan0"}))
        self.assertTrue(act("network.set_dns").check_params({"profile": "HomeNet", "servers": [], "extra": 1}))

    def test_ordinary_values_pass(self):
        self.assertTrue(params_ok("network.up", {"profile": "Wired connection 1"}))
        self.assertTrue(params_ok("network.set_dns", {"profile": "HomeNet", "servers": ["1.1.1.1", "2606:4700:4700::1111"]}))
        self.assertTrue(params_ok("network.set_static_ip", {"profile": "HomeNet", "address": "192.168.1.50/24", "gateway": "192.168.1.1"}))
        self.assertTrue(params_ok("bluetooth.pair", {"address": "aa:bb:cc:dd:ee:ff"}))
        self.assertTrue(params_ok("users.set_groups", {"username": "priya", "add": ["dialout", "video"]}))
        self.assertTrue(params_ok("containers.create_toolbox", {"name": "dev", "image": "registry.fedoraproject.org/fedora-toolbox:43"}))


class BluetoothTest(unittest.TestCase):
    def test_power_unblocks_rfkill_only_when_it_exists_and_reads_back(self):
        power = act("bluetooth.power")
        with recording(tools=["bluetoothctl", "rfkill"]):
            self.assertEqual(power.build({"state": "on"}), [["rfkill", "unblock", "bluetooth"], ["bluetoothctl", "power", "on"],
                                                           ["bluetoothctl", "show"]])
            self.assertEqual(power.build({"state": "off"}), [["bluetoothctl", "power", "off"], ["bluetoothctl", "show"]])
        with recording(tools=["bluetoothctl"]):
            self.assertEqual(power.build({"state": "on"})[0], ["bluetoothctl", "power", "on"])
        shown = power.parse({"state": "on"}, [result(""), result(fixture("bluetoothctl_show.txt"))])
        self.assertTrue(power.verify({"state": "on"}, shown).verified)
        self.assertFalse(power.verify({"state": "off"}, shown).verified)
        missing = power.parse({"state": "on"}, [result("No default controller available\n")])
        self.assertIn("No Bluetooth controller", power.verify({"state": "on"}, missing).detail)

    def test_pair_trusts_then_reads_back(self):
        pair = act("bluetooth.pair")
        self.assertEqual(pair.build({"address": "38:18:4c:12:34:56"}),
                         [["bluetoothctl", "--timeout", "30", "pair", "38:18:4C:12:34:56"],
                          ["bluetoothctl", "trust", "38:18:4C:12:34:56"], ["bluetoothctl", "info", "38:18:4C:12:34:56"]])
        info = pair.parse({"address": "38:18:4C:12:34:56"}, [result(""), result(""), result(fixture("bluetoothctl_info.txt"))])
        check = pair.verify({"address": "38:18:4C:12:34:56"}, info)
        self.assertTrue(check.verified)
        self.assertIn("trusted", check.detail)
        unpaired = fixture("bluetoothctl_info.txt").replace("Paired: yes", "Paired: no")
        self.assertFalse(pair.verify({}, pair.parse({"address": "38:18:4C:12:34:56"}, [result(unpaired)])).verified)

    def test_remove_checks_the_device_is_gone(self):
        remove = act("bluetooth.remove")
        self.assertFalse(remove.reversible)
        before = remove.parse({"address": "38:18:4c:12:34:56"}, [result(""), result(fixture("bluetoothctl_devices.txt"))])
        self.assertFalse(remove.verify({"address": "38:18:4c:12:34:56"}, before).verified)
        after = remove.parse({"address": "38:18:4c:12:34:56"}, [result(""), result("Device F4:7D:EF:AA:BB:CC MX Keys\n")])
        self.assertTrue(remove.verify({"address": "38:18:4c:12:34:56"}, after).verified)


class NetworkProfilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["HANNAH_OS_SYSROOT"] = fakeroot.build(self.tmp.name)

    def tearDown(self):
        del os.environ["HANNAH_OS_SYSROOT"]
        self.tmp.cleanup()

    def test_connections_parse(self):
        rows = act("network.connections").parse({}, [result(CONNECTIONS)])["connections"]
        self.assertEqual([r["name"] for r in rows], ["HomeNet", "Wired connection 1", "Office VPN", "lo"])
        self.assertTrue(rows[0]["active"])
        self.assertEqual((rows[1]["device"], rows[1]["state"], rows[2]["autoconnect"]), (None, None, False))

    def test_up_and_down_name_the_profile_with_id_and_read_back(self):
        up, down = act("network.up"), act("network.down")
        self.assertEqual(up.build({"profile": "id"})[0], ["nmcli", "--wait", "45", "connection", "up", "id", "id"])
        self.assertEqual(down.build({"profile": "Office VPN"})[0], ["nmcli", "connection", "down", "id", "Office VPN"])
        state = up.parse({"profile": "HomeNet"}, [result(""), result(CONNECTIONS)])
        self.assertTrue(up.verify({"profile": "HomeNet"}, state).verified)
        self.assertFalse(down.verify({"profile": "HomeNet"}, state).verified)
        vpn = up.parse({"profile": "Office VPN"}, [result(""), result(CONNECTIONS)])
        self.assertFalse(up.verify({"profile": "Office VPN"}, vpn).verified)
        self.assertTrue(down.verify({"profile": "Office VPN"}, vpn).verified)
        ghost = up.parse({"profile": "Nope"}, [result(""), result(CONNECTIONS)])
        self.assertIn("isn't a saved profile", up.verify({"profile": "Nope"}, ghost).detail)

    def test_set_dns_splits_families_and_reads_the_profile_back(self):
        dns = act("network.set_dns")
        p = {"profile": "HomeNet", "servers": ["1.1.1.1", "2606:4700:4700::1111", "9.9.9.9"], "apply": True}
        self.assertEqual(dns.extra_check(p), [])
        argvs = dns.build(p)
        self.assertEqual(argvs[0], ["nmcli", "connection", "modify", "id", "HomeNet", "ipv4.dns", "1.1.1.1,9.9.9.9",
                                    "ipv4.ignore-auto-dns", "yes", "ipv6.dns", "2606:4700:4700::1111", "ipv6.ignore-auto-dns", "yes"])
        self.assertEqual(argvs[1], ["nmcli", "--wait", "45", "connection", "up", "id", "HomeNet"])
        self.assertEqual(argvs[2][:4], ["nmcli", "-t", "-f", "ipv4.method,ipv4.addresses,ipv4.gateway,ipv4.dns,ipv4.ignore-auto-dns,ipv6.dns,ipv6.ignore-auto-dns"])
        shown = ("ipv4.method:auto\nipv4.addresses:\nipv4.gateway:--\nipv4.dns:9.9.9.9,1.1.1.1\nipv4.ignore-auto-dns:yes\n"
                 "ipv6.dns:2606\\:4700\\:4700\\:\\:1111\nipv6.ignore-auto-dns:yes\n")
        parsed = dns.parse(p, [result(""), result(""), result(shown)])
        self.assertEqual(parsed["dns6"], ["2606:4700:4700::1111"])
        self.assertTrue(dns.verify(p, parsed).verified)
        self.assertFalse(dns.verify({**p, "servers": ["8.8.8.8"]}, parsed).verified)
        self.assertEqual(len(dns.build({"profile": "HomeNet", "servers": ["1.1.1.1"]})), 2)  # no reconnect without apply
        reset = dns.build({"profile": "HomeNet", "servers": []})[0]
        self.assertEqual(reset[5:], ["ipv4.dns", "", "ipv4.ignore-auto-dns", "no", "ipv6.dns", "", "ipv6.ignore-auto-dns", "no"])
        auto = dns.parse({"profile": "HomeNet"}, [result("ipv4.dns:\nipv4.ignore-auto-dns:no\nipv6.dns:\nipv6.ignore-auto-dns:no\n")])
        self.assertTrue(dns.verify({"profile": "HomeNet", "servers": []}, auto).verified)
        self.assertTrue(dns.extra_check({"profile": "HomeNet", "servers": ["1.1.1.1", "1.1.1.1"]}))
        self.assertTrue(dns.extra_check({"profile": "HomeNet", "servers": ["999.1.1.1"]}))
        self.assertTrue(dns.extra_check({"profile": "HomeNet", "servers": ["0.0.0.0"]}))

    def test_properties_accept_indexed_list_lines(self):
        props = nmcli.properties("ipv4.dns[1]:1.1.1.1\nipv4.dns[2]:9.9.9.9\nipv4.method:manual\n")
        self.assertEqual(nmcli.as_list(props["ipv4.dns"]), ["1.1.1.1", "9.9.9.9"])

    def test_static_ip_checks_and_read_back(self):
        static = act("network.set_static_ip")
        good = {"profile": "Wired connection 1", "address": "192.168.1.50/24", "gateway": "192.168.1.1", "dns": ["192.168.1.1"]}
        self.assertEqual(static.extra_check(good), [])
        self.assertIn("broadcast", static.extra_check({**good, "address": "192.168.1.255/24"})[0])
        self.assertIn("isn't in", static.extra_check({**good, "gateway": "10.0.0.1"})[0])
        self.assertTrue(static.extra_check({**good, "gateway": "192.168.1.50"}))
        self.assertTrue(static.extra_check({**good, "address": "300.1.1.1/24"}))
        self.assertTrue(static.extra_check({**good, "address": "10.0.0.5/4"}))
        argv = static.build(good)[0]
        self.assertEqual(argv, ["nmcli", "connection", "modify", "id", "Wired connection 1", "ipv4.method", "manual",
                                "ipv4.addresses", "192.168.1.50/24", "ipv4.gateway", "192.168.1.1",
                                "ipv4.dns", "192.168.1.1", "ipv4.ignore-auto-dns", "yes"])
        shown = "ipv4.method:manual\nipv4.addresses:192.168.1.50/24\nipv4.gateway:192.168.1.1\nipv4.dns:192.168.1.1\n"
        self.assertTrue(static.verify(good, static.parse(good, [result(""), result(shown)])).verified)
        self.assertFalse(static.verify(good, static.parse(good, [result("ipv4.method:auto\n")])).verified)

    def test_dhcp_clears_fixed_addresses(self):
        dhcp = act("network.set_dhcp")
        self.assertEqual(dhcp.build({"profile": "HomeNet"})[0][5:], ["ipv4.method", "auto", "ipv4.addresses", "", "ipv4.gateway", ""])
        self.assertTrue(dhcp.verify({"profile": "HomeNet"}, dhcp.parse({"profile": "HomeNet"},
                                                                       [result("ipv4.method:auto\nipv4.addresses:\nipv4.gateway:\n")])).verified)
        left = dhcp.parse({"profile": "HomeNet"}, [result("ipv4.method:auto\nipv4.addresses:10.0.0.2/24\nipv4.gateway:\n")])
        self.assertFalse(dhcp.verify({"profile": "HomeNet"}, left).verified)

    def test_hotspot_never_passes_a_password_and_reads_back(self):
        hotspot = act("network.hotspot")
        self.assertEqual(hotspot.extra_check({"state": "start"}), [])
        self.assertTrue(hotspot.extra_check({"state": "stop", "ssid": "x"}))
        start = hotspot.build({"state": "start", "ssid": "Bench"})
        self.assertEqual(start[0], ["nmcli", "--wait", "45", "device", "wifi", "hotspot", "ifname", "wlp2s0",
                                    "con-name", "HANNAH Hotspot", "ssid", "Bench"])
        self.assertNotIn("password", start[0])
        self.assertEqual(hotspot.build({"state": "stop"})[0], ["nmcli", "connection", "down", "id", "HANNAH Hotspot"])
        running = hotspot.parse({"state": "start"}, [result(""), result(CONNECTIONS + "HANNAH Hotspot:u:802-11-wireless:wlp2s0:no:yes:activated\n")])
        self.assertTrue(hotspot.verify({"state": "start"}, running).verified)
        self.assertNotIn("psk", json.dumps(running))
        stopped = hotspot.parse({"state": "stop"}, [result(""), result(CONNECTIONS)])
        self.assertTrue(hotspot.verify({"state": "stop"}, stopped).verified)
        os.unlink(os.path.join(os.environ["HANNAH_OS_SYSROOT"], "sys/class/net/wlp2s0"))
        self.assertIn("No Wi-Fi", hotspot.extra_check({"state": "start"})[0])


class DisplayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fakeroot.build(self.tmp.name)
        os.environ["HANNAH_OS_SYSROOT"] = self.root
        drm = "sys/devices/pci0000:00/0000:00:02.0/drm/card1"
        fakeroot.write(self.root, f"{drm}/card1-eDP-1/status", "connected\n")
        fakeroot.write(self.root, f"{drm}/card1-eDP-1/enabled", "enabled\n")
        fakeroot.write(self.root, f"{drm}/card1-eDP-1/modes", "1920x1200\n1920x1080\n1920x1080\n1280x800\n")
        fakeroot.write(self.root, f"{drm}/card1-HDMI-A-1/status", "disconnected\n")
        fakeroot.write(self.root, f"{drm}/card1-HDMI-A-1/enabled", "disabled\n")
        fakeroot.write(self.root, f"{drm}/card1-HDMI-A-1/modes", "")
        for name in ("card1", "card1-eDP-1", "card1-HDMI-A-1"):
            target = "../../devices/pci0000:00/0000:00:02.0/drm/card1" + ("" if name == "card1" else f"/{name}")
            fakeroot.link(self.root, f"/sys/class/drm/{name}", target)
        self.backlight("intel_backlight", "raw", 9600, 19200)
        self.backlight("acpi_video0", "firmware", 50, 100)

    def backlight(self, name, kind, level, maximum):
        base = f"sys/devices/pci0000:00/0000:00:02.0/backlight/{name}"
        for key, value in {"type": kind, "brightness": level, "actual_brightness": level, "max_brightness": maximum}.items():
            fakeroot.write(self.root, f"{base}/{key}", f"{value}\n")
        fakeroot.link(self.root, f"/sys/class/backlight/{name}", f"../../devices/pci0000:00/0000:00:02.0/backlight/{name}")

    def tearDown(self):
        del os.environ["HANNAH_OS_SYSROOT"]
        self.tmp.cleanup()

    def test_list_reads_connectors_modes_and_backlights(self):
        listing = act("display.list").parse({}, [])
        self.assertEqual([d["connector"] for d in listing["displays"]], ["eDP-1"])
        edp = listing["displays"][0]
        self.assertEqual((edp["preferredMode"], edp["modes"], edp["internal"], edp["enabled"]),
                         ("1920x1200", ["1920x1200", "1920x1080", "1280x800"], True, True))
        self.assertEqual(len(listing["connectors"]), 2)
        self.assertEqual([b["name"] for b in listing["backlights"]], ["acpi_video0", "intel_backlight"])  # firmware first
        self.assertEqual(listing["backlights"][1]["percent"], 50)

    def test_brightness_sets_one_backlight_and_reads_sysfs_back(self):
        brightness = act("display.brightness")
        self.assertEqual(brightness.extra_check({"percent": 40}), [])
        self.assertIn("no backlight called", brightness.extra_check({"percent": 40, "device": "nope"})[0])
        self.assertEqual(brightness.build({"percent": 40, "device": "intel_backlight"}),
                         [["brightnessctl", "--class=backlight", "--device=intel_backlight", "set", "40%"]])
        self.assertEqual(brightness.build({"percent": 40})[0][2], "--device=acpi_video0")
        params = {"percent": 40, "device": "intel_backlight"}
        self.assertFalse(brightness.verify(params, brightness.parse(params, [result("")])).verified)
        self.backlight("intel_backlight", "raw", 7680, 19200)
        self.assertTrue(brightness.verify(params, brightness.parse(params, [result("")])).verified)

    def test_no_backlight(self):
        for name in ("intel_backlight", "acpi_video0"):
            os.unlink(os.path.join(self.root, "sys/class/backlight", name))
        self.assertIn("no backlight", act("display.brightness").extra_check({"percent": 40})[0])
        self.assertNotIn("display.configure", [a.id for a in REGISTRY.all()])


class SessionsTest(unittest.TestCase):
    def test_list_parses_json_and_the_older_table(self):
        rows = act("sessions.list").parse({}, [result(SESSIONS)])["sessions"]
        self.assertEqual([(r["session"], r["user"]) for r in rows], [("2", "alex"), ("5", "priya"), ("c1", "gdm")])
        table = "SESSION  UID USER  SEAT  TTY\n      2 1000 alex  seat0 tty2\n\n1 sessions listed.\n"
        self.assertEqual(sessions_module.parse_sessions(table)[0]["uid"], 1000)

    def test_lock_only_your_own_session_by_id(self):
        lock = act("sessions.lock")
        with recording({("loginctl", "list-sessions"): (0, SESSIONS)}):
            self.assertEqual(lock.extra_check({CALLER_KEY: who(1000)}), [])
            self.assertEqual(lock.build({CALLER_KEY: who(1000)})[0], ["loginctl", "lock-session", "2"])
            self.assertIn("isn't one of yours", lock.extra_check({"session": "5", CALLER_KEY: who(1000)})[0])
            self.assertIn("no login session", lock.extra_check({CALLER_KEY: who(1002)})[0])
        locked = lock.parse({}, [result(""), result("Id=2\nName=alex\nState=active\nLockedHint=yes\n")])
        self.assertTrue(lock.verify({}, locked).verified)

    def test_lock_waits_briefly_for_the_locker(self):
        lock = act("sessions.lock")
        old, sessions_module.LOCK_WAIT = sessions_module.LOCK_WAIT, (0, 0)
        try:
            unlocked = lock.parse({}, [result(""), result("Id=2\nName=alex\nState=active\nLockedHint=no\n")])
            with recording({("loginctl", "show-session"): (0, "Id=2\nLockedHint=yes\n")}) as rec:
                self.assertTrue(lock.verify({}, dict(unlocked)).verified)
                self.assertEqual(rec.calls[0][:3], ["loginctl", "show-session", "2"])
            with recording({("loginctl", "show-session"): (0, "Id=2\nLockedHint=no\n")}):
                self.assertFalse(lock.verify({}, dict(unlocked)).verified)
        finally:
            sessions_module.LOCK_WAIT = old

    def test_terminate_guards(self):
        terminate = act("sessions.terminate")
        with recording({("loginctl", "list-sessions"): (0, SESSIONS)}):
            self.assertEqual(terminate.extra_check({"session": "5", CALLER_KEY: who(1000)}), [])
            self.assertIn("your own", terminate.extra_check({"session": "2", CALLER_KEY: who(1000)})[0])
            self.assertIn("not a person", terminate.extra_check({"session": "c1", CALLER_KEY: who(1000)})[0])
            self.assertIn("no session", terminate.extra_check({"session": "9", CALLER_KEY: who(1000)})[0])
        self.assertEqual(terminate.build({"session": "5"})[0], ["loginctl", "terminate-session", "5"])
        still = terminate.parse({"session": "5"}, [result(""), result(SESSIONS)])
        self.assertFalse(terminate.verify({"session": "5"}, still).verified)
        closing = SESSIONS.replace('"online", "idle": false}, {"session": "c1"', '"closing", "idle": false}, {"session": "c1"')
        self.assertTrue(terminate.verify({"session": "5"}, terminate.parse({"session": "5"}, [result(""), result(closing)])).verified)
        gone = json.dumps([json.loads(SESSIONS)[0]])
        self.assertTrue(terminate.verify({"session": "5"}, terminate.parse({"session": "5"}, [result(""), result(gone)])).verified)


class GroupsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fakeroot.build(self.tmp.name)
        os.environ["HANNAH_OS_SYSROOT"] = self.root

    def tearDown(self):
        del os.environ["HANNAH_OS_SYSROOT"]
        self.tmp.cleanup()

    def check(self, uid=1000, **params):
        return act("users.set_groups").extra_check({**params, CALLER_KEY: who(uid)})

    def test_guards(self):
        self.assertEqual(self.check(username="priya", add=["video", "plugdev"], remove=["dialout"]), [])
        self.assertIn("Say which", self.check(username="priya")[0])
        self.assertIn("Docker isn't installed", self.check(username="priya", add=["docker"])[0])
        self.assertIn("no account", self.check(username="ghost", add=["video"])[0])
        self.assertIn("system account", self.check(username="gdm", add=["video"])[0])
        self.assertIn("both added and removed", self.check(username="priya", add=["video"], remove=["video"])[0])
        self.assertIn("twice", self.check(username="priya", add=["video", "video"])[0])
        self.assertTrue(any("last administrator" in e for e in self.check(uid=1001, username="alex", remove=["sudo"])))
        self.assertTrue(any("your own administrator" in e for e in self.check(uid=1000, username="alex", remove=["sudo"])))

    def test_build_touches_only_what_changes_and_verify_rereads(self):
        set_groups = act("users.set_groups")
        params = {"username": "priya", "add": ["video", "plugdev"], "remove": ["dialout", "audio"]}
        self.assertEqual(set_groups.build(params), [["usermod", "--append", "--groups", "video,plugdev", "priya"],
                                                    ["gpasswd", "--delete", "priya", "dialout"]])
        self.assertFalse(set_groups.verify(params, None).verified)
        group_file = os.path.join(self.root, "etc/group")
        with open(group_file) as handle:
            text = handle.read()
        text = text.replace("dialout:x:20:priya", "dialout:x:20:").replace("video:x:44:alex", "video:x:44:alex,priya")
        text = text.replace("plugdev:x:46:alex", "plugdev:x:46:alex,priya")
        with open(group_file, "w") as handle:
            handle.write(text)
        check = set_groups.verify(params, None)
        self.assertTrue(check.verified, check.detail)
        self.assertEqual(check.observed["groups"], ["plugdev", "video"])


JOURNAL = [
    {"_COMM": "sshd-session", "MESSAGE": "Failed password for invalid user admin from 203.0.113.9 port 50122 ssh2"},
    {"_COMM": "sshd", "MESSAGE": "Failed publickey for alex from 198.51.100.4 port 40022 ssh2: ED25519 SHA256:abc"},
    {"_COMM": "sshd", "MESSAGE": "Accepted publickey for alex from 198.51.100.4 port 40023 ssh2"},
    {"_COMM": "sudo", "MESSAGE": "priya : 3 incorrect password attempts ; TTY=pts/1 ; PWD=/home/priya ; USER=root ; COMMAND=/usr/bin/mysql -psecret"},
    {"_COMM": "sudo", "MESSAGE": "pam_unix(sudo:auth): authentication failure; logname=priya uid=1001 euid=0 tty=/dev/pts/1 ruser=priya rhost=  user=priya"},
    {"_COMM": "sudo", "MESSAGE": "guest : user NOT in sudoers ; TTY=pts/2 ; PWD=/home/guest ; USER=root ; COMMAND=/bin/bash"},
    {"_COMM": "polkitd", "MESSAGE": "Operator of unix-session:2 FAILED to authenticate to gain authorization for action org.hannah.os.privileged for unix-process:4242:1 [python3] (owned by unix-user:alex)"},
    {"_COMM": "gdm-session-wor", "MESSAGE": "pam_unix(gdm-password:auth): authentication failure; logname= uid=0 euid=0 tty=/dev/tty1 ruser= rhost=  user=alex"},
    {"_COMM": "login", "MESSAGE": "FAILED LOGIN (1) on '/dev/tty3' FOR 'root', Authentication failure"},
    {"_COMM": "su", "MESSAGE": "FAILED SU (to root) guest on pts/2"},
]


def journal_text():
    lines = []
    for index, entry in enumerate(JOURNAL):
        lines.append(json.dumps({"__REALTIME_TIMESTAMP": str(int((time.time() - 60 + index) * 1e6)), **entry}))
    return "\n".join(lines) + "\nnot json\n"


NFT = json.dumps({"nftables": [
    {"metainfo": {"version": "1.1.1", "json_schema_version": 1}},
    {"table": {"family": "inet", "name": "filter", "handle": 1}},
    {"rule": {"family": "inet", "table": "filter", "chain": "input", "handle": 4,
              "expr": [{"match": {"op": "==", "left": {"meta": {"key": "iifname"}}, "right": "lo"}}, {"accept": None}]}},
    {"rule": {"family": "inet", "table": "filter", "chain": "input", "handle": 5,
              "expr": [{"counter": {"packets": 120, "bytes": 7200}}, {"drop": None}]}},
    {"rule": {"family": "inet", "table": "filter", "chain": "input", "handle": 6,
              "expr": [{"counter": {"packets": 3, "bytes": 180}}, {"reject": {"type": "icmpx", "expr": "port-unreachable"}}]}},
    {"rule": {"family": "inet", "table": "filter", "chain": "forward", "handle": 7, "expr": [{"drop": None}]}},
]})


class SecurityEventsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fakeroot.build(os.path.join(self.tmp.name, "root"))
        self.state = os.path.join(self.tmp.name, "state")
        os.environ["HANNAH_OS_SYSROOT"] = self.root
        os.environ["HANNAH_OS_STATE_DIR"] = self.state
        self.audit = AuditLog(os.path.join(self.state, "audit", "broker.jsonl"))
        self.audit.append("run", uid=1001, user="priya", action="users.delete", params={"username": "alex"},
                          decision="denied", status="not-authorized")
        self.audit.append("run", uid=1000, user="alex", action="service.restart", params={"unit": "cups.service"},
                          decision="allowed", status="done")
        self.audit.append("run", uid=1002, user="guest", action="robot.move", params={}, decision="denied", status="refused")

    def tearDown(self):
        del os.environ["HANNAH_OS_SYSROOT"]
        del os.environ["HANNAH_OS_STATE_DIR"]
        self.tmp.cleanup()

    def run_events(self, uid, groups=None, nft=(0, NFT), tools=("nft",)):
        events = act("security.events")
        with recording({("nft", "-j", "list", "ruleset"): nft}, tools=list(tools)):
            return events.parse({"hours": 24, CALLER_KEY: who(uid, groups)}, [result(journal_text())])

    def test_build_filters_the_journal_by_process(self):
        argv = act("security.events").build({"hours": 6})[0]
        self.assertEqual(argv[:6], ["journalctl", "--no-pager", "-o", "json", "--since=-6h", "-n"])
        self.assertIn("_COMM=sshd", argv)
        self.assertIn("_COMM=gdm-session-wor", argv)

    def test_administrator_sees_details_without_message_text(self):
        report = self.run_events(1000, groups=[1000, 27])  # 27 is sudo in the fake /etc/group
        self.assertEqual(report["scope"], "all")
        logins = report["failedLogins"]
        self.assertEqual(logins["total"], 10)  # sudo counts its 3 attempts; the pam duplicate and the success don't count
        self.assertEqual(logins["bySource"], {"sudo": 4, "ssh": 2, "polkit": 1, "login-screen": 1, "console": 1, "su": 1})
        self.assertEqual(logins["byRemote"], {"203.0.113.9": 1, "198.51.100.4": 1})
        self.assertEqual(logins["byUser"]["priya"], 3)
        text = json.dumps(report)
        self.assertNotIn("psecret", text)
        self.assertNotIn("COMMAND", text)
        self.assertNotIn("cups.service", text)
        broker = report["broker"]
        self.assertTrue(broker["chain"]["ok"])
        self.assertEqual((broker["denials"], broker["byReason"]), (2, {"not-authorized": 1, "refused": 1}))
        self.assertEqual([r["action"] for r in broker["recent"]], ["users.delete", "robot.move"])
        firewall = report["firewall"]
        self.assertEqual(firewall["packets"], 123)
        self.assertEqual([(c["chain"], c["rules"], c["counted"]) for c in firewall["chains"]], [("input", 2, 2), ("forward", 1, 0)])

    def test_everyone_else_gets_counts_only(self):
        report = self.run_events(1002)
        self.assertEqual(report["scope"], "counts")
        self.assertNotIn("byUser", report["failedLogins"])
        self.assertNotIn("recent", report["failedLogins"])
        self.assertEqual(report["broker"]["recent"], [])
        self.assertNotIn("203.0.113.9", json.dumps(report))

    def test_a_tampered_audit_log_is_a_concern_and_missing_nft_is_said(self):
        path = os.path.join(self.state, "audit", "broker.jsonl")
        with open(path) as handle:
            lines = handle.readlines()
        lines[1] = lines[1].replace("cups.service", "ssh.service")
        with open(path, "w") as handle:
            handle.writelines(lines)
        report = self.run_events(1000, groups=[27], tools=())
        self.assertFalse(report["broker"]["chain"]["ok"])
        self.assertIn("altered at record 2", " ".join(report["concerns"]))
        self.assertEqual(report["firewall"]["reason"], "nft isn't installed.")
        failing = self.run_events(1000, groups=[27], nft=(1, "", "netlink: Error: cache initialization failed"))
        self.assertIn("couldn't list", failing["firewall"]["reason"])

    def test_no_audit_log_yet(self):
        os.unlink(os.path.join(self.state, "audit", "broker.jsonl"))
        self.assertFalse(self.run_events(1000)["broker"]["available"])


PODMAN_PS = json.dumps([
    {"Id": "4f1d2c3b4a5e6f708192a3b4c5d6e7f8", "Names": ["dev"], "Image": "registry.fedoraproject.org/fedora-toolbox:43",
     "State": "running", "Status": "Up 2 hours", "Labels": {"com.github.containers.toolbox": "true"}, "CreatedAt": "2026-11-30"},
    {"Id": "aa1d2c3b4a5e6f708192a3b4c5d6e7f8", "Names": ["ubu"], "Image": "quay.io/toolbx/ubuntu-toolbox:24.04",
     "State": "exited", "Status": "Exited (0)", "Labels": {"manager": "distrobox"}},
    {"Id": "bb1d2c3b4a5e6f708192a3b4c5d6e7f8", "Names": ["web"], "Image": "docker.io/library/nginx:latest", "State": "created", "Labels": None},
])
FEDORA = "registry.fedoraproject.org/fedora-toolbox:43"


class ContainersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = os.path.join(self.tmp.name, "os.json")
        with open(self.config, "w") as handle:
            json.dump({"containers": {"images": [FEDORA]}}, handle)
        os.environ["HANNAH_OS_CONFIG"] = self.config

    def tearDown(self):
        del os.environ["HANNAH_OS_CONFIG"]
        self.tmp.cleanup()

    def test_list_parses_kinds(self):
        rows = act("containers.list").parse({}, [result(PODMAN_PS)])["containers"]
        self.assertEqual([(r["name"], r["kind"], r["state"]) for r in rows],
                         [("dev", "toolbox", "running"), ("ubu", "distrobox", "exited"), ("web", "container", "created")])
        self.assertEqual(rows[0]["id"], "4f1d2c3b4a5e")
        self.assertEqual(act("containers.list").parse({}, [result("garbage")])["containers"], [])

    def test_create_uses_the_allowlist_and_the_installed_tool(self):
        create = act("containers.create_toolbox")
        params = {"name": "dev2", "image": FEDORA, CALLER_KEY: who(1000)}
        with recording(tools=["podman", "toolbox", "distrobox"]):
            self.assertEqual(create.extra_check(params), [])
            self.assertEqual(create.build(params)[0], ["toolbox", "--assumeyes", "create", "--image", FEDORA, "dev2"])
            self.assertEqual(create.build({**params, "tool": "distrobox"})[0],
                             ["distrobox", "create", "--yes", "--name", "dev2", "--image", FEDORA])
            self.assertIn("isn't on the allowed list", create.extra_check({**params, "image": "docker.io/library/ubuntu:latest"})[0])
            self.assertIn("not as root", create.extra_check({**params, CALLER_KEY: who(0)})[0])
        with recording(tools=["podman", "distrobox"]):
            self.assertEqual(create.build(params)[0][0], "distrobox")
            self.assertIn("toolbox isn't installed", create.extra_check({**params, "tool": "toolbox"})[0])
        with recording(tools=["podman"]):
            self.assertIn("Neither toolbox nor distrobox", create.extra_check(params)[0])
        os.unlink(self.config)
        with recording(tools=["podman", "toolbox"]):
            self.assertIn("No container images are allowed", create.extra_check(params)[0])
        done = create.parse({"name": "dev"}, [result(""), result(PODMAN_PS)])
        self.assertTrue(create.verify({"name": "dev"}, done).verified)
        self.assertFalse(create.verify({"name": "dev2"}, create.parse({"name": "dev2"}, [result(""), result(PODMAN_PS)])).verified)

    def test_start_stop_remove_read_back(self):
        start, stop, remove = act("containers.start"), act("containers.stop"), act("containers.remove")
        self.assertEqual(start.build({"name": "ubu"})[0], ["podman", "start", "ubu"])
        self.assertEqual(remove.build({"name": "dev", "force": True})[0], ["podman", "rm", "--force", "dev"])
        self.assertEqual(remove.build({"name": "dev"})[0], ["podman", "rm", "dev"])
        listing = [result(""), result(PODMAN_PS)]
        self.assertTrue(start.verify({"name": "dev"}, start.parse({"name": "dev"}, listing)).verified)
        self.assertFalse(start.verify({"name": "ubu"}, start.parse({"name": "ubu"}, listing)).verified)
        self.assertTrue(stop.verify({"name": "ubu"}, stop.parse({"name": "ubu"}, listing)).verified)
        self.assertFalse(remove.verify({"name": "dev"}, remove.parse({"name": "dev"}, listing)).verified)
        self.assertTrue(remove.verify({"name": "gone"}, remove.parse({"name": "gone"}, listing)).verified)
        for action_id in ("containers.start", "containers.stop", "containers.remove"):
            self.assertTrue(act(action_id).extra_check({"name": "dev", CALLER_KEY: who(0)}), action_id)


class ThroughTheBrokerTest(unittest.TestCase):
    TOOLS = ("nmcli", "bluetoothctl", "brightnessctl", "loginctl", "podman", "journalctl", "usermod", "gpasswd")

    def test_set_dns_runs_as_root_after_polkit_and_is_verified(self):
        with Harness(fake_tools=self.TOOLS) as h:
            h.executor.on(["nmcli", "-t", "-f"], stdout="ipv4.dns:1.1.1.1\nipv4.ignore-auto-dns:yes\n")
            with self.assertRaises(RpcError) as caught:
                h.run("network.set_dns", {"profile": "HomeNet", "servers": ["1.1.1.1"]})
            self.assertEqual(caught.exception.code, "needs-confirmation")
            answer = h.run("network.set_dns", {"profile": "HomeNet", "servers": ["1.1.1.1"]}, confirmed=True)
            self.assertEqual(answer["status"], "done")
            self.assertTrue(answer["verification"]["verified"])
            self.assertEqual(h.authorizer.calls[-1][0], "org.hannah.os.privileged")
            self.assertEqual(h.executor.calls[0]["argv"][:5], ["nmcli", "connection", "modify", "id", "HomeNet"])
            self.assertIsNone(h.executor.calls[0]["identity"])

    def test_brightness_asks_for_the_hardware_authorization(self):
        tmp = tempfile.TemporaryDirectory()
        root = fakeroot.build(tmp.name)
        base = "sys/devices/platform/backlight/intel_backlight"
        for key, value in {"brightness": 50, "max_brightness": 100, "type": "raw"}.items():
            fakeroot.write(root, f"{base}/{key}", f"{value}\n")
        fakeroot.link(root, "/sys/class/backlight/intel_backlight", f"../../devices/platform/backlight/intel_backlight")
        os.environ["HANNAH_OS_SYSROOT"] = root
        try:
            with Harness(fake_tools=self.TOOLS) as h:
                with self.assertRaises(RpcError) as caught:
                    h.run("display.brightness", {"percent": 80}, confirmed=True)
                self.assertEqual(caught.exception.code, "not-verified")  # the fake brightnessctl changed nothing
                self.assertEqual(h.authorizer.calls[-1][0], "org.hannah.os.hardware")
                self.assertEqual(h.executor.calls[-1]["argv"], ["brightnessctl", "--class=backlight",
                                                                "--device=intel_backlight", "set", "80%"])
        finally:
            del os.environ["HANNAH_OS_SYSROOT"]
            tmp.cleanup()

    def test_containers_run_as_the_caller_without_polkit(self):
        with Harness(fake_tools=self.TOOLS) as h:
            h.executor.on(["podman", "ps"], stdout=PODMAN_PS)
            listing = h.run("containers.list")
            self.assertEqual(len(listing["result"]["containers"]), 3)
            answer = h.run("containers.start", {"name": "dev"}, confirmed=True)
            self.assertEqual(answer["status"], "done")
            self.assertEqual(h.executor.calls[-2]["argv"], ["podman", "start", "dev"])
            self.assertEqual(h.executor.calls[-2]["identity"].uid, os.getuid())
            self.assertEqual(h.authorizer.calls, [])
            h.run("containers.remove", {"name": "gone"}, confirmed=True)
            self.assertEqual(h.authorizer.calls[-1][0], "org.hannah.os.destructive")
            self.assertEqual(h.executor.calls[-2]["identity"].uid, os.getuid())

    def test_terminate_is_refused_for_your_own_session(self):
        own = json.dumps([{"session": "7", "uid": os.getuid(), "user": "tester", "seat": "seat0", "state": "active"}])
        with Harness(fake_tools=self.TOOLS) as h, recording({("loginctl", "list-sessions"): (0, own)}):
            with self.assertRaises(RpcError) as caught:
                h.run("sessions.terminate", {"session": "7"}, confirmed=True)
            self.assertEqual(caught.exception.code, "invalid-params")
            self.assertEqual(h.executor.calls, [])


if __name__ == "__main__":
    unittest.main()
