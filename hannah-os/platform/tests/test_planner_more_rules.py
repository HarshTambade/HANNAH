"""Plain-language requests for the network, display, session, group, security and container actions, planned by the rules."""
import unittest

from fakes import Env

CONNECTIONS = {"connections": [
    {"name": "HomeNet", "type": "802-11-wireless", "device": "wlp2s0", "active": True, "state": "activated"},
    {"name": "Wired connection 1", "type": "802-3-ethernet", "device": None, "active": False, "state": None},
    {"name": "Office VPN", "type": "vpn", "device": None, "active": False, "state": None},
    {"name": "lo", "type": "loopback", "device": "lo", "active": True, "state": "activated"},
]}
BT = {"devices": [{"address": "AA:BB:CC:DD:EE:01", "name": "WH-1000XM4", "paired": True, "connected": False},
                  {"address": "AA:BB:CC:DD:EE:04", "name": "JBL Flip", "paired": False, "connected": False}]}
SESSIONS = {"sessions": [{"session": "2", "uid": 1000, "user": "alice", "seat": "seat0", "state": "active"},
                         {"session": "5", "uid": 1001, "user": "priya", "tty": "pts/1", "state": "online"}]}
CONTAINERS = {"containers": [{"name": "dev", "state": "running", "kind": "toolbox"},
                             {"name": "ubu", "state": "exited", "kind": "distrobox"}]}
SECURITY = {"hours": 24, "failedLogins": {"total": 12, "bySource": {"ssh": 11, "sudo": 1}},
            "broker": {"denials": 2, "chain": {"ok": True, "checked": 40}},
            "firewall": {"available": True, "packets": 123}, "concerns": ["11 failed SSH sign-ins in the last 24 h."]}


class MoreRulesTest(unittest.TestCase):
    def setUp(self):
        self.env = Env({"network.connections": CONNECTIONS, "bluetooth.devices": BT, "sessions.list": SESSIONS,
                        "containers.list": CONTAINERS, "security.events": SECURITY,
                        "display.list": {"displays": [{"connector": "eDP-1", "preferredMode": "1920x1200"}],
                                         "backlights": [{"name": "intel_backlight", "percent": 50}]}})

    def tearDown(self):
        self.env.close()

    def ask(self, text):
        return self.env.intelligence.ask(text)

    def step(self, text):
        plan = self.ask(text)
        self.assertEqual(len(plan["steps"]), 1, (text, plan.get("notes"), plan.get("answer")))
        return plan["steps"][0]["action"], plan["steps"][0]["params"], plan["steps"][0]["risk"]

    def test_bluetooth_power_pair_and_forget(self):
        self.assertEqual(self.step("turn on bluetooth"), ("bluetooth.power", {"state": "on"}, "hardware"))
        self.assertEqual(self.step("switch bluetooth off")[:2], ("bluetooth.power", {"state": "off"}))
        self.assertEqual(self.step("pair my JBL speaker")[:2], ("bluetooth.pair", {"address": "AA:BB:CC:DD:EE:04"}))
        self.assertEqual(self.step("forget my WH-1000XM4 headphones")[:2], ("bluetooth.remove", {"address": "AA:BB:CC:DD:EE:01"}))
        self.assertIn("already paired", self.ask("pair the WH-1000XM4")["answer"])

    def test_hotspot(self):
        self.assertEqual(self.step("start a wifi hotspot called Bench")[:2], ("network.hotspot", {"state": "start", "ssid": "Bench"}))
        self.assertEqual(self.step("stop the hotspot"), ("network.hotspot", {"state": "stop"}, "privileged"))

    def test_profiles_dns_and_addressing(self):
        self.assertEqual(self.step("bring up the VPN connection")[:2], ("network.up", {"profile": "Office VPN"}))
        self.assertEqual(self.step("turn off the connection 'HomeNet'")[:2], ("network.down", {"profile": "HomeNet"}))
        self.assertEqual(self.step("use 1.1.1.1 and 9.9.9.9 as DNS")[:2],
                         ("network.set_dns", {"profile": "HomeNet", "servers": ["1.1.1.1", "9.9.9.9"], "apply": True}))
        self.assertEqual(self.step("go back to automatic DNS")[1]["servers"], [])
        self.assertIn("Which DNS servers", " ".join(self.ask("change my DNS")["notes"]))
        action, params, _ = self.step("set a static IP 192.168.1.50/24 gateway 192.168.1.1")
        self.assertEqual((action, params), ("network.set_static_ip", {"profile": "HomeNet", "address": "192.168.1.50/24",
                                                                     "gateway": "192.168.1.1", "apply": True}))
        self.assertEqual(self.step("switch HomeNet back to DHCP")[:2], ("network.set_dhcp", {"profile": "HomeNet", "apply": True}))
        self.assertIn("HomeNet", self.ask("show my saved wifi networks")["answer"])

    def test_brightness_and_displays(self):
        self.assertEqual(self.step("set the brightness to 40%"), ("display.brightness", {"percent": 40}, "hardware"))
        self.assertEqual(self.step("make the screen brighter")[1], {"percent": 70})
        self.assertEqual(self.step("dim the screen")[1], {"percent": 30})
        self.assertIn("eDP-1", self.ask("which monitors are connected?")["answer"])

    def test_sessions_and_groups(self):
        self.assertEqual(self.step("lock my screen"), ("sessions.lock", {}, "user"))
        self.assertEqual(self.step("sign priya out")[:2], ("sessions.terminate", {"session": "5"}))
        self.assertIn("priya", self.ask("who is logged in?")["answer"])
        self.assertEqual(self.step("add priya to the dialout and video groups")[:2],
                         ("users.set_groups", {"username": "priya", "add": ["dialout", "video"]}))
        self.assertEqual(self.step("remove priya from the docker group")[:2],
                         ("users.set_groups", {"username": "priya", "remove": ["docker"]}))
        self.assertEqual(self.step("make priya an administrator")[1], {"username": "priya", "add": ["sudo"]})
        self.assertEqual(self.step("let priya use serial ports")[1], {"username": "priya", "add": ["dialout"]})
        self.assertIn("only manages", " ".join(self.ask("add priya to the wheel group")["notes"]))

    def test_security_and_containers(self):
        plan = self.ask("has anyone tried to break in?")
        self.assertEqual(plan["inspected"][0]["action"], "security.events")
        self.assertIn("12 failed sign-in", plan["answer"])
        self.assertIn("123 packet", plan["answer"])
        self.assertIn("audit log is intact", plan["answer"])
        self.assertEqual(self.step("stop my dev toolbox")[:2], ("containers.stop", {"name": "dev"}))
        self.assertEqual(self.step("delete the container called dev"), ("containers.remove", {"name": "dev", "force": True}, "destructive"))
        self.assertEqual(self.step("create a toolbox called work from registry.fedoraproject.org/fedora-toolbox:43")[:2],
                         ("containers.create_toolbox", {"name": "work", "image": "registry.fedoraproject.org/fedora-toolbox:43"}))
        self.assertIn("dev", self.ask("list my containers")["answer"])

    def test_turning_off_a_connection_is_not_a_shutdown(self):
        plan = self.ask("turn off the VPN connection")  # no VPN is active, so it asks which
        self.assertEqual(plan["steps"], [])
        self.assertIn("Which connection", " ".join(plan["notes"]))


# apps.list as apps/__main__.py really answers it: packages by source, plus desktop entries linked to them.
APPS = {"deb": [{"source": "deb", "id": "vlc", "version": "3.0.21-8build1"}, {"source": "deb", "id": "vlc-bin", "version": "3.0.21-8build1"}],
        "snap": [{"source": "snap", "id": "firefox", "title": "firefox"}, {"source": "snap", "id": "core24", "kind": "base"}],
        "flatpak": [{"source": "flatpak", "id": "org.gimp.GIMP", "name": "GNU Image Manipulation Program"}],
        "desktop": [{"id": "vlc.desktop", "name": "VLC media player", "source": "deb", "package": "vlc"},
                    {"id": "firefox_firefox.desktop", "name": "Firefox Web Browser", "source": "snap", "package": "firefox"},
                    {"id": "org.gimp.GIMP.desktop", "name": "GNU Image Manipulation Program", "source": "flatpak", "package": "org.gimp.GIMP"},
                    {"id": "nm-applet.desktop", "name": "Network", "source": "deb", "package": "network-manager-gnome", "no_display": True}],
        "unavailable": {}}


class AppRulesTest(unittest.TestCase):
    def setUp(self):
        self.env = Env({"apps.list": APPS, "apps.info": {"source": "snap", "id": "firefox", "name": "firefox", "origin": "Snap Store",
                                                          "verified": True, "permissions": {"summary": ["camera (not connected)"]}}})

    def tearDown(self):
        self.env.close()

    def step(self, text):
        plan = self.env.intelligence.ask(text)
        self.assertEqual(len(plan["steps"]), 1, (text, plan.get("notes"), plan.get("answer")))
        return plan["steps"][0]["action"], plan["steps"][0]["params"], plan["steps"][0]["risk"]

    def test_open(self):
        self.assertEqual(self.step("open firefox"), ("apps.launch", {"desktop_id": "firefox_firefox.desktop"}, "user"))
        self.assertEqual(self.step("launch the VLC media player app")[1], {"desktop_id": "vlc.desktop"})
        self.assertEqual(self.step("Open GIMP.")[1], {"desktop_id": "org.gimp.GIMP.desktop"})
        self.assertEqual(self.env.intelligence.ask("open network")["steps"], [])     # NoDisplay entries aren't offered

    def test_uninstall_maps_deb_to_apt_and_skips_bases(self):
        self.assertEqual(self.step("uninstall vlc"), ("apps.remove", {"source": "apt", "id": "vlc"}, "privileged"))
        self.assertEqual(self.step("remove firefox")[1], {"source": "snap", "id": "firefox"})
        self.assertEqual(self.env.intelligence.ask("uninstall core24")["steps"], [])

    def test_permissions(self):
        plan = self.env.intelligence.ask("what permissions does firefox have")
        self.assertEqual([i["action"] for i in plan["inspected"]], ["apps.list", "apps.info"])
        self.assertEqual(plan["inspected"][1]["params"], {"source": "snap", "id": "firefox"})
        self.assertIn("camera (not connected)", plan["answer"])
        self.assertEqual(plan["steps"], [])
        self.assertEqual(self.env.intelligence.ask("show me firefox's permissions")["inspected"][1]["action"], "apps.info")
        for text in ("What are VLC's permissions?", "permissions for the firefox app", "show me the gimp permissions"):
            self.assertEqual(self.env.intelligence.ask(text)["inspected"][0]["action"], "apps.list", text)

    def test_permission_sentences_that_are_not_about_an_app(self):
        # These used to be read as app names ("me", "why do I get", "check docker"); they keep their old routing.
        for text in ("give me permission to use the serial port", "why do I get permission denied on /dev/ttyACM0",
                     "check docker permissions", "grant priya permission to use usb devices", "permission denied",
                     "fix the permissions on my files"):
            plan = self.env.intelligence.ask(text)
            actions = [i["action"] for i in plan.get("inspected", [])]
            self.assertFalse(any(a.startswith("apps.") for a in actions), (text, actions, plan.get("notes")))
            self.assertNotIn("I found no app called", " ".join(plan.get("notes", [])) + str(plan.get("answer") or ""), text)
        self.assertEqual([i["action"] for i in self.env.intelligence.ask("give me permission to use the serial port")["inspected"]],
                         ["devices.list"])


if __name__ == "__main__":
    unittest.main()
