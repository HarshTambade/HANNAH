"""UNIT tests: Bluetooth LE value formats, the GVariant text reader, and the BLE adapter driving FAKE gdbus and bluetoothctl programs.

The fakes print what BlueZ's tools print as far as the adapter reads it. They
are not BlueZ, and there is no radio: nothing here shows that a real device
works. It needs hardware validation on a Linux hub.
"""
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from hannah_edge import ble
from hannah_edge.adapters.base import AdapterError
from hannah_edge.adapters.ble_device import BleDevice
from hannah_edge.ble import BleError, decode_value, encode_value, parse, uuid
from hannah_edge.discovery import discover
from tests import fake_bluez
from tests.support import wait

ADDRESS = "C4:7C:8D:6A:12:34"
DEVICE = "/org/bluez/hci0/dev_C4_7C_8D_6A_12_34"
SENSOR = {
    "protocol": {"adapter": "ble"},
    "points": [
        {"id": "battery", "name": "Battery", "kind": "sensor", "type": "number", "unit": "%", "range": [0, 100], "access": "read", "binding": {"characteristic": {"uuid": "2a19", "format": "uint8"}}},
        {"id": "temperature", "name": "Temperature", "kind": "sensor", "type": "number", "unit": "°C", "range": [-40, 80], "access": "read",
         "binding": {"characteristic": {"uuid": "2a6e", "format": "int16", "scale": 0.01, "notify": True}}},
        {"id": "name", "name": "Name", "kind": "sensor", "type": "text", "access": "read", "binding": {"characteristic": {"uuid": "2a00", "format": "utf8"}}},
        {"id": "led", "name": "LED", "kind": "actuator", "type": "boolean", "access": "read-write", "binding": {"characteristic": {"uuid": "12345678-1234-5678-1234-56789abcdef1", "service": "12345678-1234-5678-1234-56789abcdef0", "format": "uint8"}}},
        {"id": "interval", "name": "Interval", "kind": "actuator", "type": "number", "unit": "s", "range": [1, 3600], "access": "read-write",
         "binding": {"characteristic": {"uuid": "12345678-1234-5678-1234-56789abcdef2", "format": "uint16", "endian": "big"}}},
        {"id": "pressure", "name": "Pressure", "kind": "sensor", "type": "number", "range": [0, 2000], "access": "read", "binding": {"characteristic": {"uuid": "2a6d", "format": "float32", "at": 1}}},
    ],
}


def state(**changes) -> dict:
    custom = "12345678-1234-5678-1234-56789abcdef0"
    device = {
        "address": ADDRESS, "connected": False, "resolved": True,
        "services": {"service000a": "0000180f-0000-1000-8000-00805f9b34fb", "service0010": "0000181a-0000-1000-8000-00805f9b34fb", "service0020": custom, "service0001": "00001800-0000-1000-8000-00805f9b34fb"},
        "chars": {
            "service000a/char000b": {"uuid": "00002a19-0000-1000-8000-00805f9b34fb", "flags": ["read", "notify"], "value": [87]},
            "service0010/char0011": {"uuid": "00002a6e-0000-1000-8000-00805f9b34fb", "flags": ["read", "notify"], "value": [0x66, 0x08]},
            "service0010/char0015": {"uuid": "00002a6d-0000-1000-8000-00805f9b34fb", "flags": ["read"], "value": [0xFF, 0x00, 0x40, 0x7D, 0x44]},
            "service0001/char0002": {"uuid": "00002a00-0000-1000-8000-00805f9b34fb", "flags": ["read"], "value": list(b"Flower care")},
            "service0020/char0021": {"uuid": "12345678-1234-5678-1234-56789abcdef1", "flags": ["read", "write"], "value": [0]},
            "service0020/char0022": {"uuid": "12345678-1234-5678-1234-56789abcdef2", "flags": ["read", "write-without-response"], "value": [0, 60]},
        },
    }
    device.update(changes)
    return {"devices": {DEVICE: device}}


class Values(unittest.TestCase):
    def test_formats_both_byte_orders_and_positions(self):
        self.assertEqual(decode_value(b"\x57", "uint8"), 87)
        self.assertEqual(decode_value(b"\xff", "int8"), -1)
        self.assertEqual(decode_value(b"\x66\x08", "int16"), 2150)
        self.assertEqual(decode_value(b"\x08\x66", "uint16", "big"), 2150)
        self.assertEqual(decode_value(b"\x01\x00\x00\x80", "int32"), -2147483647)
        self.assertEqual(decode_value(b"\xaa\x00\x00\x28\x42", "float32", at=1), 42.0)
        self.assertEqual(decode_value(b"Hello\x00junk", "utf8"), "Hello")
        for data, fmt in ((b"\x01", "uint16"), (b"\xff\xfe", "utf8"), (b"", "uint8")):
            with self.assertRaises(BleError, msg=fmt):
                decode_value(data, fmt)
        self.assertEqual(encode_value(2150, "int16"), b"\x66\x08")
        self.assertEqual(encode_value(60, "uint16", "big"), b"\x00\x3c")
        self.assertEqual(encode_value(42.0, "float32"), b"\x00\x00\x28\x42")
        for value, fmt in ((256, "uint8"), (-1, "uint16"), (70000, "int16")):
            with self.assertRaises(BleError, msg=(value, fmt)):
                encode_value(value, fmt)

    def test_uuids(self):
        self.assertEqual(uuid("2A19"), "00002a19-0000-1000-8000-00805f9b34fb")
        self.assertEqual(uuid("0x180F"), "0000180f-0000-1000-8000-00805f9b34fb")
        self.assertEqual(uuid("12345678-1234-5678-1234-56789ABCDEF0"), "12345678-1234-5678-1234-56789abcdef0")
        for bad in ("", "2a1", "zzzz", "12345678-1234"):
            with self.assertRaises(BleError, msg=bad):
                uuid(bad)

    def test_gvariant_text_as_gdbus_prints_it(self):
        self.assertEqual(parse("(<true>,)"), (True,))
        self.assertEqual(parse("([byte 0x64, 0x00],)"), ([100, 0],))
        self.assertEqual(parse("(@ay [],)"), ([],))
        self.assertEqual(parse("({objectpath '/a': {'I': {'UUID': <'x'>, 'MTU': <uint16 23>, 'RSSI': <int16 -60>, 'F': <['read']>, 'E': @a{sv} {}}}},)"),
                         ({"/a": {"I": {"UUID": "x", "MTU": 23, "RSSI": -60, "F": ["read"], "E": {}}}},))
        self.assertEqual(parse("'it\\'s \\u00e9'"), "it's é")
        for bad in ("(", "[1,", "{'a' 1}", "<1", "(1) x", "unknown", "[" * 100 + "]" * 100):
            with self.assertRaises(BleError, msg=bad):
                parse(bad)


class NotLinux(unittest.TestCase):
    def test_refused_cleanly_with_the_reason(self):
        with mock.patch.object(ble, "system", return_value="Darwin"):
            device = BleDevice({"id": "b0", "profile": SENSOR, "settings": {"address": ADDRESS}})
            device.start()
            self.assertEqual((device.connection()["state"], device.connection()["reason"]), ("error", "unsupported-platform"))
            self.assertIn("only on a Linux hub", device.connection()["message"])
            device.poll()  # no retry: nothing will change
            with self.assertRaises(AdapterError) as raised:
                device.write("led", True)
            self.assertEqual(raised.exception.reason, "offline")
            device.stop()
            with self.assertRaises(BleError) as raised:
                ble.scan(5)
            self.assertEqual(raised.exception.reason, "unsupported-platform")

    def test_missing_tools_are_named(self):
        with mock.patch.object(ble, "system", return_value="Linux"), mock.patch.dict(os.environ, {"PATH": tempfile.gettempdir()}):
            device = BleDevice({"id": "b0", "profile": SENSOR, "settings": {"address": ADDRESS}})
            device.start()
            self.assertEqual(device.connection()["reason"], "missing-tool")
            self.assertIn("gdbus", device.connection()["message"])


class Adapter(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.state_path = fake_bluez.install(self.folder.name, state())
        self.patches = [mock.patch.object(ble, "system", return_value="Linux"),
                        mock.patch.dict(os.environ, {"PATH": self.folder.name + os.pathsep + os.environ.get("PATH", ""), "HANNAH_FAKE_BLUEZ": self.state_path})]
        for patch in self.patches:
            patch.start()
        self.clock = [1000.0]
        self.device = self.make(ADDRESS)

    def make(self, address, **settings):
        return BleDevice({"id": "b1", "profile": SENSOR, "settings": {"address": address, "pollS": 5, **settings}}, clock=lambda: self.clock[0])

    def tearDown(self):
        self.device.stop()
        for patch in reversed(self.patches):
            patch.stop()
        self.folder.cleanup()

    def calls(self):
        return fake_bluez.read(self.state_path)["calls"]

    def values(self):
        return {key: value["value"] for key, value in self.device.readings().items()}

    def test_connects_maps_uuids_and_reads(self):
        self.device.start()
        self.assertEqual(self.device.connection()["state"], "online")
        self.assertEqual(self.values(), {"battery": 87, "temperature": 21.5, "name": "Flower care", "led": False, "interval": 60, "pressure": 1013.0})
        methods = [call[1] for call in self.calls()]
        self.assertEqual(methods[:4], ["Get", "Connect", "Get", "GetManagedObjects"])
        self.assertIn("StartNotify", methods)
        connect = next(call for call in self.calls() if call[1] == "Connect")
        self.assertEqual((connect[0], connect[3]), (DEVICE, "8"))
        reads = [call[0] for call in self.calls() if call[1] == "ReadValue"]
        self.assertEqual(len(reads), 6)

    def test_every_command_is_an_argument_list_and_never_a_shell(self):
        with mock.patch("subprocess.run", wraps=__import__("subprocess").run) as run:
            self.device.start()
        for call in run.call_args_list:
            argv = call.args[0]
            self.assertIsInstance(argv, list)
            self.assertNotIn("shell", call.kwargs)
            self.assertTrue(argv[0].endswith("gdbus") and argv[1:4] == ["call", "--system", "--dest"])
            self.assertIn("timeout", call.kwargs)

    def test_notifications_arrive_through_gdbus_monitor(self):
        self.device.start()
        current = fake_bluez.read(self.state_path)
        self.assertTrue(current["devices"][DEVICE]["chars"]["service0010/char0011"]["notifying"])
        with open(self.state_path + ".monitor", "a") as log:
            log.write(f"{DEVICE}/service0010/char0011: org.freedesktop.DBus.Properties.PropertiesChanged ('org.bluez.GattCharacteristic1', {{'Value': <[byte 0x34, 0x09]>}}, @as [])\n")
            log.write(f"/org/bluez/hci0/dev_00_11_22_33_44_55/service0010/char0011: org.freedesktop.DBus.Properties.PropertiesChanged ('org.bluez.GattCharacteristic1', {{'Value': <[byte 0x00, 0x00]>}}, @as [])\n")
        self.assertTrue(wait(lambda: (self.device.poll(), self.values()["temperature"] == 23.56)[1], 3))
        with open(self.state_path + ".monitor", "a") as log:
            log.write(f"{DEVICE}: org.freedesktop.DBus.Properties.PropertiesChanged ('org.bluez.Device1', {{'Connected': <false>}}, @as [])\n")
        self.assertTrue(wait(lambda: (self.device.poll(), self.device.connection()["reason"] == "disconnected")[1], 3))

    def test_writes_are_encoded_in_the_profiles_format_and_only_to_writable_characteristics(self):
        self.device.start()
        self.device.write("led", True)
        self.device.write("interval", 300)
        writes = [(call[0], call[2]) for call in self.calls() if call[1] == "WriteValue"]
        self.assertEqual(writes, [(f"{DEVICE}/service0020/char0021", ["[byte 0x01]", "{}"]), (f"{DEVICE}/service0020/char0022", ["[byte 0x01, byte 0x2c]", "{}"])])
        self.device.refresh("interval")
        self.assertEqual(self.values()["interval"], 300)
        for point, value, reason in (("battery", 5, "not-writable"), ("interval", 0, "out-of-range"), ("led", 1, "bad-value"), ("other", 1, "unknown-point")):
            with self.assertRaises(AdapterError) as raised:
                self.device.write(point, value)
            self.assertEqual(raised.exception.reason, reason)
        self.assertEqual(len([call for call in self.calls() if call[1] == "WriteValue"]), 2)

    def test_a_refused_write_is_named_and_keeps_the_link(self):
        self.device.start()
        current = fake_bluez.read(self.state_path)
        current["errors"] = {"WriteValue": "org.bluez.Error.NotAuthorized"}
        fake_bluez.write(self.state_path, current)
        with self.assertRaises(AdapterError) as raised:
            self.device.write("led", True)
        self.assertEqual(raised.exception.reason, "refused")
        self.assertIn("paired with bluetoothctl first", str(raised.exception))
        self.assertEqual(self.device.connection()["state"], "online")

    def test_missing_characteristics_unknown_device_and_slow_service_discovery(self):
        current = fake_bluez.read(self.state_path)
        del current["devices"][DEVICE]["chars"]["service0010/char0015"]
        fake_bluez.write(self.state_path, current)
        self.device.start()
        self.assertEqual((self.device.connection()["state"], self.device.connection()["reason"]), ("online", "partial"))
        self.assertIn("Not found on the device: Pressure", self.device.connection()["message"])
        unknown = self.make("00:11:22:33:44:55")
        unknown.start()
        self.assertEqual(unknown.connection()["reason"], "unknown-device")
        unknown.stop()
        bad = self.make("not-an-address")
        bad.start()
        self.assertEqual(bad.connection()["reason"], "bad-setting")
        bad.stop()
        self.device.stop()
        fake_bluez.write(self.state_path, state(resolved=False))
        slow = self.make(ADDRESS)
        slow.start()
        self.assertEqual((slow.connection()["state"], slow.connection()["reason"]), ("connecting", "resolving"))
        current = fake_bluez.read(self.state_path)
        current["devices"][DEVICE]["resolved"] = True
        fake_bluez.write(self.state_path, current)
        slow.poll()
        slow.poll()
        self.assertEqual(slow.connection()["state"], "online")
        slow.stop()

    def test_only_a_link_hannah_opened_is_closed(self):
        self.device.start()
        self.device.stop()
        self.assertEqual([call[1] for call in self.calls()][-1], "Disconnect")
        fake_bluez.write(self.state_path, state(connected=True))
        shared = self.make(ADDRESS)
        shared.start()
        shared.stop()
        self.assertNotIn("Disconnect", [call[1] for call in self.calls()])

    def test_scan_is_time_limited_and_reads_bluetoothctl(self):
        started = time.monotonic()
        found = ble.scan(60)
        self.assertLess(time.monotonic() - started, 5)
        with open(self.state_path + ".scan") as log:
            self.assertEqual(json.loads(log.readline()), ["--timeout", "15", "scan", "on"])
        self.assertEqual(found, [{"address": "C4:7C:8D:6A:12:34", "name": "Flower care", "rssi": -61}, {"address": "5D:11:22:33:44:55", "name": "Thermo", "rssi": -75}])
        answer = discover({"kind": "ble", "seconds": 2})
        self.assertEqual(len(answer["devices"]), 2)
        self.assertIn("Nothing was connected or paired", answer["note"])


if __name__ == "__main__":
    unittest.main()
