"""Catalog actions against the recorded Linux tree and tool output: checks, parses and read-backs."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import fakeroot  # noqa: E402
from brokerkit import Harness  # noqa: E402
from fakeroot import fixture  # noqa: E402

from hannah_os.actions import REGISTRY, CommandResult  # noqa: E402
from hannah_os.catalog.common import CALLER_KEY  # noqa: E402
from hannah_os.catalog.services import protected  # noqa: E402
from hannah_os.rpc import RpcError  # noqa: E402


def result(stdout, argv=("tool",)):
    return CommandResult(argv=list(argv), returncode=0, stdout=stdout, stderr="", duration_ms=1)


def caller(uid=1000, home="/home/alex"):
    return {"uid": uid, "gid": uid, "user": "alex", "home": home, "groups": [uid]}


class LinuxTreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fakeroot.build(self.tmp.name)
        os.environ["HANNAH_OS_SYSROOT"] = self.root
        os.environ["HANNAH_OS_HARDWARE_CLAIMS"] = os.path.join(self.root, "etc/hannah/hardware-claims.json")

    def tearDown(self):
        del os.environ["HANNAH_OS_SYSROOT"]
        del os.environ["HANNAH_OS_HARDWARE_CLAIMS"]
        self.tmp.cleanup()

    def check(self, action_id, uid=1000, **params):
        return REGISTRY.get(action_id).extra_check({**params, CALLER_KEY: caller(uid)})

    def parse(self, action_id, params, outputs):
        return REGISTRY.get(action_id).parse({**params, CALLER_KEY: caller()}, [result(o) for o in outputs])

    def test_read_actions_measure_the_tree(self):
        summary = self.parse("system.summary", {}, [])
        self.assertEqual(summary["hostname"], "workbench")
        thermal = self.parse("thermal.status", {}, [])
        self.assertEqual(thermal["hottest"]["celsius"], 56.0)
        power = self.parse("power.status", {}, [])
        self.assertEqual((power["batteries"][0]["capacityPercent"], power["onExternalPower"], power["platformProfile"]),
                         (76, False, "balanced"))
        users = {u["username"]: u for u in self.parse("users.list", {}, [])["users"]}
        self.assertEqual(set(users), {"alex", "priya", "guest"})
        self.assertTrue(users["alex"]["admin"])
        self.assertEqual(users["alex"]["fullName"], "Alex Rivera")
        self.assertIn("hannah", users["priya"]["groups"])
        disks = self.parse("disk.usage", {}, [])
        self.assertEqual([f["path"] for f in disks["filesystems"]], ["/", "/boot/efi", "/media/alex/My Disk"])
        one = self.parse("disk.usage", {"path": "/boot/efi"}, [])
        self.assertEqual(one["filesystems"][0]["path"], "/boot/efi")
        self.assertIn("can't be measured", self.parse("disk.usage", {"path": "/nope"}, [])["reason"])
        devices = self.parse("devices.list", {}, [])
        self.assertIn("serial:ttyUSB0", [d["id"] for d in devices["devices"]])

    def test_process_top_and_stop_checks(self):
        top = REGISTRY.get("process.top").parse({"sort": "memory", "limit": 2}, [])
        self.assertEqual(len(top["processes"]), 2)
        self.assertIsNone(top["reason"])
        self.assertEqual(self.check("process.stop", pid=4242), [])
        self.assertIn("another user", self.check("process.stop", uid=1001, pid=4242)[0])
        self.assertEqual(self.check("process.stop_any", uid=1001, pid=4242), [])
        self.assertIn("core", self.check("process.stop", pid=1)[0])
        self.assertIn("no process", self.check("process.stop", pid=31337)[0])
        verify = REGISTRY.get("process.stop").verify
        self.assertTrue(verify({"pid": 5000}, None).verified)        # a zombie has exited
        self.assertTrue(verify({"pid": 31337}, None).verified)       # gone

    def test_users_create_checks_and_read_back(self):
        self.assertEqual(self.check("users.create", username="sam"), [])
        self.assertIn("already", self.check("users.create", username="priya")[0])
        with open(os.path.join(self.root, "etc/group"), "a") as handle:
            handle.write("robots:x:1500:\n")
        self.assertIn("group", self.check("users.create", username="robots")[0])
        self.assertIn("system uses", self.check("users.create", username="systemd-foo")[0])
        self.assertIn("system uses", self.check("users.create", username="www-data")[0])
        argvs = REGISTRY.get("users.create").build({"username": "sam", "full_name": "Sam Lee", "admin": True})
        self.assertEqual(argvs[0], ["useradd", "--create-home", "--user-group", "--shell", "/bin/bash", "--comment", "Sam Lee", "sam"])
        self.assertEqual(argvs[1], ["usermod", "--append", "--groups", "sudo,hannah", "sam"])
        verify = REGISTRY.get("users.create").verify
        self.assertFalse(verify({"username": "sam", "admin": True}, None).verified)
        with open(os.path.join(self.root, "etc/passwd"), "a") as handle:
            handle.write("sam:x:1003:1003:Sam Lee:/home/sam:/bin/bash\n")
        os.makedirs(os.path.join(self.root, "home/sam"))
        self.assertFalse(verify({"username": "sam", "admin": True}, None).verified)  # not in sudo yet
        self.assertTrue(verify({"username": "sam", "admin": False}, None).verified)

    def test_users_delete_guards(self):
        self.assertEqual(self.check("users.delete", username="guest"), [])
        self.assertIn("own account", self.check("users.delete", uid=1002, username="guest")[0])
        self.assertIn("root", self.check("users.delete", username="root")[0])
        self.assertIn("system account", self.check("users.delete", username="gdm")[0])
        self.assertIn("system account", self.check("users.delete", username="nobody")[0])
        self.assertIn("no account", self.check("users.delete", username="ghost")[0])
        self.assertIn("last administrator", self.check("users.delete", uid=1001, username="alex")[0])
        self.assertEqual(REGISTRY.get("users.delete").build({"username": "guest", "remove_home": True}),
                         [["userdel", "--remove", "guest"]])
        self.assertFalse(REGISTRY.get("users.delete").verify({"username": "guest"}, None).verified)

    def test_gpio_and_serial_checks(self):
        self.assertEqual(self.check("gpio.set", chip="gpiochip0", line=17, value=1), [])
        self.assertIn("claimed", self.check("gpio.set", chip="gpiochip0", line=5, value=1)[0])
        self.assertIn("doesn't exist", self.check("gpio.set", chip="gpiochip7", line=1, value=1)[0])
        gpio = REGISTRY.get("gpio.set")
        self.assertEqual(gpio.build({"chip": "gpiochip0", "line": 17, "value": 1}),
                         [["gpioset", "--chip", "gpiochip0", "--toggle", "0", "17=1"],
                          ["gpioget", "--chip", "gpiochip0", "--as-is", "--numeric", "17"]])
        parsed = gpio.parse({"chip": "gpiochip0", "line": 17, "value": 1}, [result(""), result("0\n")])
        self.assertFalse(gpio.verify({"chip": "gpiochip0", "line": 17, "value": 1}, parsed).verified)  # reverted
        by_id = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A10K4XYZ-if00-port0"
        self.assertEqual(self.check("serial.write", port=by_id, baud=115200, data_hex="0102"), [])
        self.assertEqual(self.check("serial.write", port="/dev/ttyUSB0", baud=115200, data_hex="0102"), [])
        self.assertIn("claimed", self.check("serial.write", port="/dev/ttyACM0", baud=115200, data_hex="00")[0])
        self.assertIn("claimed", self.check("serial.write", port="/dev/serial/by-id/usb-ODrive_Robotics_ODrive_3.6_206A3398304B-if00",
                                            baud=115200, data_hex="00")[0])
        self.assertIn("doesn't exist", self.check("serial.write", port="/dev/ttyUSB3", baud=9600, data_hex="00")[0])
        fakeroot.link(self.root, "/dev/serial/by-id/usb-evil", "../../sda")
        fakeroot.write(self.root, "/dev/sda", "")
        self.assertIn("isn't a USB", self.check("serial.write", port="/dev/serial/by-id/usb-evil", baud=9600, data_hex="00")[0])
        serial = REGISTRY.get("serial.write")
        argv = serial.build({"port": by_id, "baud": 115200, "data_hex": "0102"})[0]
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[-3:], [by_id, "115200", "0102"])
        parsed = serial.parse({}, [result(json.dumps({"port": by_id, "baud": 115200, "written": 2}))])
        self.assertTrue(serial.verify({"data_hex": "0102"}, parsed).verified)

    def test_wifi_disconnect_finds_the_interface(self):
        self.assertEqual(self.check("wifi.disconnect"), [])
        action = REGISTRY.get("wifi.disconnect")
        self.assertEqual(action.build({})[0], ["nmcli", "device", "disconnect", "wlp2s0"])
        parsed = action.parse({}, [result(""), result("wlp2s0:wifi:disconnected:\nlo:loopback:connected (externally):lo\n")])
        self.assertTrue(action.verify({}, parsed).verified)
        parsed = action.parse({}, [result(""), result(fixture("nmcli_device.txt"))])
        self.assertFalse(action.verify({}, parsed).verified)
        os.unlink(os.path.join(self.root, "sys/class/net/wlp2s0"))
        self.assertTrue(self.check("wifi.disconnect"))


class ToolActionsTest(unittest.TestCase):
    def parse(self, action_id, params, outputs):
        return REGISTRY.get(action_id).parse(params, [result(o) for o in outputs])

    def test_network_status(self):
        status = self.parse("network.status", {}, ["connected:full:enabled:enabled\n", fixture("nmcli_device.txt"),
                                                   fixture("nmcli_connection_active.txt"), fixture("ip_address.json")])
        self.assertEqual((status["state"], status["connectivity"]), ("connected", "full"))
        wifi = next(d for d in status["devices"] if d["device"] == "wlp2s0")
        self.assertEqual(wifi["addresses"], ["192.168.1.42/24", "fe80::a6c3:f0ff:fe44:5566/64"])
        self.assertNotIn("lo", [d["device"] for d in status["devices"]])
        self.assertEqual(status["active"][0]["name"], "HomeNet")

    def test_wifi_scan_and_connect_read_back(self):
        scan = self.parse("wifi.scan", {}, [fixture("nmcli_wifi_list.txt")])
        self.assertEqual(scan["networks"][0]["ssid"], "HomeNet")
        connect = REGISTRY.get("wifi.connect")
        argv = connect.build({"ssid": "HomeNet", "interface": "wlp2s0"})[0]
        self.assertNotIn("--passwd-file", argv)  # an open network has no secret
        self.assertEqual(argv[-2:], ["ifname", "wlp2s0"])
        parsed = self.parse("wifi.connect", {"ssid": "Cafe: Free"}, ["", "no:HomeNet:wlp2s0\nyes:Cafe\\: Free:wlp2s0\n"])
        self.assertTrue(connect.verify({"ssid": "Cafe: Free"}, parsed).verified)
        self.assertFalse(connect.verify({"ssid": "HomeNet"}, parsed).verified)

    def test_bluetooth(self):
        devices = self.parse("bluetooth.devices", {}, [fixture("bluetoothctl_show.txt"), fixture("bluetoothctl_devices.txt"),
                                                       "Device 38:18:4C:12:34:56 WH-1000XM4\nDevice F4:7D:EF:AA:BB:CC MX Keys\n",
                                                       "Device 38:18:4C:12:34:56 WH-1000XM4\n"])
        by_name = {d["name"]: d for d in devices["devices"]}
        self.assertTrue(by_name["WH-1000XM4"]["connected"])
        self.assertTrue(by_name["MX Keys"]["paired"])
        self.assertFalse(by_name["MX Keys"]["connected"])
        self.assertTrue(devices["controller"]["powered"])
        empty = self.parse("bluetooth.devices", {}, ["No default controller available\n", "", "", ""])
        self.assertIn("No Bluetooth controller", empty["reason"])
        connect = REGISTRY.get("bluetooth.connect")
        info = self.parse("bluetooth.connect", {"address": "38:18:4C:12:34:56"}, ["", fixture("bluetoothctl_info.txt")])
        self.assertTrue(connect.verify({"address": "38:18:4C:12:34:56"}, info).verified)
        self.assertFalse(REGISTRY.get("bluetooth.disconnect").verify({"address": "38:18:4C:12:34:56"}, info).verified)
        unknown = self.parse("bluetooth.connect", {"address": "11:22:33:44:55:66"}, ["", "Device 11:22:33:44:55:66 not available\n"])
        self.assertFalse(connect.verify({"address": "11:22:33:44:55:66"}, unknown).verified)

    def test_audio(self):
        status = self.parse("audio.status", {}, [fixture("wpctl_status.txt")])
        self.assertEqual(status["defaultSink"]["name"], "WH-1000XM4")
        self.assertIsNone(status["reason"])
        self.assertIn("PipeWire", self.parse("audio.status", {}, [""])["reason"])
        volume = REGISTRY.get("audio.set_volume")
        parsed = self.parse("audio.set_volume", {"percent": 40}, ["", "Volume: 0.55\n"])
        self.assertFalse(volume.verify({"percent": 40}, parsed).verified)

    def test_services(self):
        self.assertTrue(protected("hannah-broker.service"))
        self.assertTrue(protected("dbus-broker.service"))
        self.assertTrue(protected("systemd-logind.service"))
        self.assertFalse(protected("systemd-resolved.service"))
        self.assertFalse(protected("cups.service"))
        self.assertTrue(REGISTRY.get("service.start").extra_check({"unit": "polkit.service"}))
        stop = REGISTRY.get("service.stop")
        parsed = stop.parse({"unit": "cups.service"}, [result(""), result("ActiveState=inactive\nSubState=dead\n")])
        self.assertTrue(stop.verify({"unit": "cups.service"}, parsed).verified)
        failed = self.parse("service.failed", {}, [fixture("systemctl_list_failed.txt")])
        self.assertEqual(len(failed["failed"]), 2)
        logs = self.parse("service.logs", {"unit": "NetworkManager.service"}, [fixture("journal_networkmanager.json")])
        self.assertEqual(len(logs["entries"]), 3)
        self.assertIsNone(logs["note"])
        self.assertIn("adm", self.parse("service.logs", {"unit": "x.service"}, [""])["note"])
        self.assertEqual(REGISTRY.get("service.logs").build({"unit": "ssh.service"})[0],
                         ["journalctl", "--no-pager", "-o", "json", "-n", "50", "-u", "ssh.service"])

    def test_time_and_hostname(self):
        self.assertTrue(self.parse("time.status", {}, [fixture("timedatectl_show.txt")])["ntpSynchronized"])
        hostname = REGISTRY.get("hostname.set")
        parsed = self.parse("hostname.set", {"name": "lab-pc"}, ["", "lab-pc\n"])
        self.assertTrue(hostname.verify({"name": "lab-pc"}, parsed).verified)


class ThroughTheBrokerTest(unittest.TestCase):
    def test_process_stop_of_another_users_process_needs_stop_any(self):
        tmp = tempfile.TemporaryDirectory()
        root = fakeroot.build(tmp.name)
        fakeroot.write(root, f"/proc/7777/stat", f"7777 (other) S 1 7777 7777 0 -1 0 0 0 0 0 1 1 0 0 20 0 1 0 100 0 10 0\n")
        fakeroot.write(root, f"/proc/7777/status", f"Name:\tother\nUid:\t{os.getuid() + 1}\t0\t0\t0\n")
        os.environ["HANNAH_OS_SYSROOT"] = root
        try:
            with Harness() as h:
                with self.assertRaises(RpcError) as caught:
                    h.run("process.stop", {"pid": 7777}, confirmed=True)
                self.assertEqual(caught.exception.code, "invalid-params")
                self.assertIn("process.stop_any", caught.exception.message)
                fakeroot.write(root, "/proc/7777/stat", "")  # it exits when signalled
                answer = h.run("process.stop_any", {"pid": 7777}, confirmed=True)
                self.assertEqual(answer["status"], "done")
                self.assertEqual(h.executor.calls[-1]["argv"], ["kill", "-s", "TERM", "7777"])
                self.assertIsNone(h.executor.calls[-1]["identity"])
                self.assertEqual(h.authorizer.calls[-1][0], "org.hannah.os.privileged")
        finally:
            del os.environ["HANNAH_OS_SYSROOT"]
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
