"""The hardware abstraction against a recorded sysfs/dev tree, and serial_write against a real pseudo-terminal."""
import json
import os
import pty
import sys
import tempfile
import termios
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import fakeroot  # noqa: E402
from fakeroot import fixture  # noqa: E402

from hannah_os import hal  # noqa: E402
from hannah_os.hal import serial_write  # noqa: E402

FIELDS = {"id", "bus", "name", "path", "sysfs", "driver", "details", "capabilities", "permissions", "configuration",
          "dependencies", "limitations"}


def lpstat(outputs):
    """A recorded runner: argv tuple -> (code, stdout, stderr); a missing entry means the tool isn't installed."""
    calls = []

    def run(argv):
        calls.append(tuple(argv))
        return outputs.get(tuple(argv))
    run.calls = calls
    return run


CUPS = {("lpstat", "-e"): (0, fixture("lpstat-e.txt"), ""), ("lpstat", "-p"): (0, fixture("lpstat-p.txt"), ""),
        ("lpstat", "-d"): (0, fixture("lpstat-d.txt"), "")}


class HalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = fakeroot.build(self.tmp.name)
        fakeroot.write(self.root, "/proc/bus/input/devices", fixture("proc_bus_input_devices.txt"))
        for event in (3, 7, 9, 11):
            fakeroot.write(self.root, f"/dev/input/event{event}", "", 0o660)  # like root:input 0660
        self.alex = hal.Caller(1000, [1000, 4, 44, 46, 990])
        self.run = lpstat(CUPS)

    def tearDown(self):
        self.tmp.cleanup()

    def devices(self, caller=None):
        return {d["id"]: d for d in hal.enumerate_devices(self.root, caller or self.alex, run=self.run)["devices"]}

    def test_every_record_has_the_documented_fields(self):
        found = hal.enumerate_devices(self.root, self.alex, run=self.run)
        self.assertEqual(found["unreadable"], {})
        self.assertEqual(found["count"], len(found["devices"]))
        buses = {d["bus"] for d in found["devices"]}
        self.assertEqual(buses, {"usb", "serial", "i2c", "spi", "gpio", "can", "ethernet", "wifi", "bluetooth", "camera", "audio",
                                 "keyboard", "mouse", "touchpad", "printer"})
        for device in found["devices"]:
            self.assertEqual(set(device), FIELDS, device["id"])
            self.assertIn("devices.list", device["capabilities"]["reads"])
            self.assertTrue(device["limitations"] or device["bus"] in ("ethernet", "wifi"), device["id"])

    def test_usb(self):
        devices = self.devices()
        ftdi = devices["usb:1-2"]
        self.assertEqual(ftdi["name"], "FTDI FT232R USB UART")
        self.assertEqual(ftdi["details"]["vendorId"], "0403")
        self.assertEqual(ftdi["details"]["interfaceDrivers"], ["ftdi_sio"])
        self.assertEqual(ftdi["path"], "/dev/bus/usb/001/005")
        self.assertEqual(devices["usb:1-4"]["details"]["interfaces"][0]["class"], "video")
        self.assertTrue(devices["usb:usb1"]["details"]["rootHub"])
        self.assertIn("No kernel driver", devices["usb:1-5"]["limitations"][0])
        self.assertNotIn("usb:1-2:1.0", devices)  # interfaces are part of their device

    def test_serial_by_id_claims_and_phantom_ports(self):
        devices = self.devices()
        ftdi = devices["serial:ttyUSB0"]
        self.assertEqual(ftdi["path"], "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A10K4XYZ-if00-port0")
        self.assertEqual(ftdi["driver"], "ftdi_sio")
        self.assertIn("serial.write", ftdi["capabilities"]["actions"])
        odrive = devices["serial:ttyACM0"]
        self.assertEqual(odrive["details"]["claimedBy"], "HANNAH Robot OS motor controller")
        self.assertNotIn("serial.write", odrive["capabilities"]["actions"])
        self.assertIn("serial:ttyS0", devices)      # a real 16550A UART (type 4)
        self.assertNotIn("serial:ttyS1", devices)   # uart type 0: the 8250 driver's placeholder
        self.assertNotIn("serial:tty0", devices)    # a virtual console, not a serial port

    def test_permissions_follow_mode_owner_and_groups(self):
        node = os.path.join(self.root, "dev/ttyUSB0")
        os.chmod(node, 0o660)
        me = os.stat(node)
        inside = hal.permissions("/dev/ttyUSB0", self.root, hal.Caller(me.st_uid + 1, [me.st_gid]))
        outside = hal.permissions("/dev/ttyUSB0", self.root, hal.Caller(me.st_uid + 1, [me.st_gid + 12345]))
        owner = hal.permissions("/dev/ttyUSB0", self.root, hal.Caller(me.st_uid, []))
        root = hal.permissions("/dev/ttyUSB0", self.root, hal.Caller(0, []))
        self.assertEqual(inside["mode"], "0660")
        self.assertTrue(inside["callerCanOpen"])
        self.assertFalse(outside["callerCanOpen"])
        self.assertTrue(owner["callerCanOpen"])
        self.assertTrue(root["callerCanOpen"])
        self.assertFalse(inside["characterDevice"])  # a stand-in file here; real nodes are character devices
        record = self.devices(hal.Caller(me.st_uid + 1, [me.st_gid + 12345]))["serial:ttyUSB0"]
        self.assertIn("dialout", record["configuration"][0])

    def test_i2c_spi_gpio(self):
        devices = self.devices()
        self.assertEqual(devices["i2c:i2c-1"]["name"], "bcm2835 (i2c@7e804000)")
        self.assertEqual(devices["i2c:i2c-1"]["driver"], "i2c-bcm2835")
        self.assertIsNone(devices["i2c:i2c-20"]["permissions"])
        self.assertIn("modprobe i2c-dev", devices["i2c:i2c-20"]["configuration"][0])
        self.assertEqual(devices["spi:spidev0.1"]["path"], "/dev/spidev0.1")
        chip = devices["gpio:gpiochip0"]
        self.assertEqual(chip["details"], {"label": "pinctrl-bcm2711", "lines": 58})
        self.assertEqual(chip["driver"], "pinctrl-bcm2711")
        self.assertIn("gpio.set", chip["capabilities"]["actions"])

    def test_network_bluetooth_camera_audio(self):
        devices = self.devices()
        self.assertEqual(devices["wifi:wlp2s0"]["driver"], "iwlwifi")
        self.assertIn("wifi.connect", devices["wifi:wlp2s0"]["capabilities"]["actions"])
        self.assertEqual(devices["ethernet:enp3s0"]["driver"], "r8169")
        self.assertNotIn("ethernet:docker0", devices)  # virtual
        can = devices["can:can0"]
        self.assertEqual((can["driver"], can["details"]["bitrate"]), ("mcp251x", 500000))
        self.assertIn("bitrate", can["configuration"][0])
        bt = devices["bluetooth:hci0"]
        self.assertEqual((bt["driver"], bt["details"]["bus"]), ("btusb", "usb"))
        self.assertEqual(bt["details"]["blocked"], {"soft": True, "hard": False})
        self.assertIn("rfkill unblock", bt["configuration"][0])
        self.assertTrue(devices["camera:video0"]["details"]["likelyCapture"])
        self.assertFalse(devices["camera:video1"]["details"]["likelyCapture"])
        self.assertEqual(devices["camera:video0"]["driver"], "uvcvideo")
        self.assertEqual(devices["audio:card1"]["name"], "USB Audio Device")
        self.assertEqual(devices["audio:card0"]["driver"], "HDA-Intel")

    def test_asound_parser(self):
        cards = hal.parse_asound_cards(fixture("asound_cards.txt"))
        self.assertEqual(cards[0], {"index": 0, "id": "PCH", "driver": "HDA-Intel", "name": "HDA Intel PCH",
                                    "longName": "HDA Intel PCH at 0x6001120000 irq 147"})
        self.assertEqual(hal.parse_asound_cards("--- no soundcards ---\n"), [])

    def test_claims_resolve_links_and_lines(self):
        self.assertEqual(hal.claimed_by("/dev/ttyACM0", self.root)["owner"], "HANNAH Robot OS motor controller")
        self.assertIsNone(hal.claimed_by("/dev/ttyUSB0", self.root))
        gpio_claim = next(c for c in hal.claims(self.root) if c["path"] == "/dev/gpiochip0")
        self.assertEqual(gpio_claim["lines"], [5, 6])
        fakeroot.write(self.root, "/etc/hannah/hardware-claims.json", "not json")
        self.assertEqual(hal.claims(self.root), [])
        fakeroot.write(self.root, "/etc/hannah/hardware-claims.json", json.dumps(["/dev/ttyUSB0"]))
        self.assertIsNotNone(hal.claimed_by("/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A10K4XYZ-if00-port0", self.root))

    def test_empty_tree_reports_unreadable_sources(self):
        with tempfile.TemporaryDirectory() as empty:
            found = hal.enumerate_devices(empty, self.alex)
        self.assertEqual(found["devices"], [])
        self.assertEqual(set(found["unreadable"]), {"usb", "serial", "i2c", "spi", "gpio", "network", "bluetooth", "camera", "audio",
                                                    "input", "printer"})
        self.assertIn("no runner", found["unreadable"]["printer"])

    def test_keyboards_mice_and_touchpads(self):
        devices = self.devices()
        inputs = {k: d for k, d in devices.items() if d["bus"] in ("keyboard", "mouse", "touchpad")}
        # The power button, lid switch, video bus, media keys and headphone jack aren't keyboards or mice.
        self.assertEqual(sorted(inputs), ["keyboard:event11", "keyboard:event3", "mouse:event9", "touchpad:event7"])
        built_in = inputs["keyboard:event3"]
        self.assertEqual((built_in["name"], built_in["path"], built_in["details"]["connection"]),
                         ("AT Translated Set 2 keyboard", "/dev/input/event3", "i8042"))
        self.assertEqual(built_in["sysfs"], "/sys/devices/platform/i8042/serio0/input/input3")
        self.assertFalse(built_in["permissions"]["callerCanOpen"])
        bt = inputs["keyboard:event11"]
        self.assertEqual(bt["details"]["connection"], "bluetooth")
        self.assertIn("bluetooth.devices", bt["capabilities"]["reads"])
        mouse = inputs["mouse:event9"]
        self.assertEqual((mouse["details"]["connection"], mouse["details"]["vendorId"], mouse["details"]["productId"]),
                         ("usb", "046d", "c52b"))
        for record in inputs.values():
            self.assertEqual(record["capabilities"]["actions"], [])
            self.assertTrue(any("never reads their events" in line for line in record["limitations"]))

    def test_input_bitmaps_on_a_32_bit_kernel(self):
        from hannah_os.state import inputs
        # A USB mouse as printed by a 32-bit kernel: BTN_LEFT (272) is bit 16 of the ninth 32-bit word.
        text = ("I: Bus=0003 Vendor=046d Product=c077 Version=0111\nN: Name=\"Mouse\"\nH: Handlers=mouse0 event4\n"
                "B: EV=17\nB: KEY=ffff0000 0 0 0 0 0 0 0 0\nB: REL=1943\n")
        device = inputs.parse_devices(text)[0]
        self.assertEqual(inputs.classify(device, word_bits=32), "mouse")
        self.assertIsNone(inputs.classify(device, word_bits=64))
        self.assertIsNone(inputs.input_devices(os.path.join(self.root, "nothing-here")))

    def test_absolute_pointers_touchscreens_and_pens(self):
        from hannah_os.state import inputs

        def kind(name, bitmaps):
            text = f"I: Bus=0003 Vendor=0627 Product=0001 Version=0001\nN: Name=\"{name}\"\nH: Handlers=event5\n" + \
                "".join(f"B: {key}={value}\n" for key, value in bitmaps.items())
            return inputs.classify(inputs.parse_devices(text)[0])
        # QEMU's USB tablet (the default VM pointer): absolute X/Y and mouse buttons, no relative axes.
        self.assertEqual(kind("QEMU QEMU USB Tablet", {"PROP": "0", "EV": "1f", "KEY": "1f0000 0 0 0 0", "REL": "900",
                                                        "ABS": "3", "MSC": "10"}), "mouse")
        # A touchscreen: INPUT_PROP_DIRECT, BTN_TOUCH, absolute and multitouch X/Y.
        self.assertEqual(kind("ELAN Touchscreen", {"PROP": "2", "EV": "b", "KEY": "400 0 0 0 0 0",
                                                   "ABS": "60000000000003"}), "touchscreen")
        # A multitouch-only direct device (no ABS_X/ABS_Y) is still a touchscreen.
        self.assertEqual(kind("MT panel", {"PROP": "2", "EV": "b", "KEY": "400 0 0 0 0 0", "ABS": "60000000000000"}),
                         "touchscreen")
        # A pen tablet: BTN_TOOL_PEN (0x140), BTN_TOUCH and BTN_STYLUS; a pen isn't a touchpad.
        self.assertEqual(kind("Wacom Intuos Pen", {"PROP": "1", "EV": "b", "KEY": "c01 0 0 0 0 0", "ABS": "3"}), "tablet")
        # BTN_TOOL_PEN alone (no BTN_STYLUS) is enough for udev, and so here.
        self.assertEqual(kind("Pen only", {"EV": "b", "KEY": "1 0 0 0 0 0", "ABS": "3"}), "tablet")
        # A finger tool on a direct device is a touchscreen, not a touchpad.
        self.assertEqual(kind("Direct finger", {"PROP": "2", "EV": "b", "KEY": "420 0 0 0 0 0", "ABS": "3"}), "touchscreen")

    def test_device_list_names_the_commands_it_ran(self):
        found = hal.enumerate_devices(self.root, self.alex, run=self.run)
        self.assertEqual([c["argv"] for c in found["commands"]], [["lpstat", "-e"], ["lpstat", "-p"], ["lpstat", "-d"]])
        self.assertEqual(hal.enumerate_devices(os.path.join(self.root, "nothing-here"), self.alex)["commands"], [])

    def test_printers_from_lpstat(self):
        devices = self.devices()
        printers = {k: d for k, d in devices.items() if d["bus"] == "printer"}
        self.assertEqual(sorted(printers), ["printer:HP_LaserJet_M404", "printer:Office_Color", "printer:Old_Inkjet"])
        hp = printers["printer:HP_LaserJet_M404"]["details"]
        self.assertEqual((hp["default"], hp["state"], hp["enabled"]), (True, "idle", True))
        office = printers["printer:Office_Color"]["details"]
        self.assertEqual((office["state"], office["job"], office["default"]), ("printing", "Office_Color-42", False))
        old = printers["printer:Old_Inkjet"]
        self.assertEqual((old["details"]["state"], old["details"]["enabled"], old["details"]["message"]), ("disabled", False, "Paused"))
        self.assertIn("disabled (Paused)", old["configuration"][0])
        self.assertEqual(self.run.calls, [("lpstat", "-e"), ("lpstat", "-p"), ("lpstat", "-d")])

    def test_printers_absent_or_unavailable(self):
        missing = hal.enumerate_devices(self.root, self.alex, run=lpstat({}))
        self.assertEqual(missing["unreadable"], {"printer": "CUPS not installed (lpstat isn't on this system)."})
        self.assertFalse(any(d["bus"] == "printer" for d in missing["devices"]))
        stopped = hal.enumerate_devices(self.root, self.alex,
                                        run=lpstat({("lpstat", "-e"): (1, "", "lpstat: Scheduler is not running.\n")}))
        self.assertIn("cupsd", stopped["unreadable"]["printer"])
        none = hal.enumerate_devices(self.root, self.alex, run=lpstat({("lpstat", "-e"): (0, "", "")}))
        self.assertEqual(none["unreadable"], {})  # CUPS runs and has no queues: nothing missing, nothing listed
        from hannah_os.state import printers as printer_state
        self.assertIsNone(printer_state.parse_default(fixture("lpstat-d-none.txt")))
        self.assertEqual(printer_state.parse_default(fixture("lpstat-d.txt")), "HP_LaserJet_M404")
        no_states = printer_state.printers(lpstat({("lpstat", "-e"): (0, "Lab\n", "")}))
        self.assertEqual(no_states["printers"][0]["state"], None)
        self.assertIn("didn't report", no_states["printers"][0]["stateReason"])


def _reader(fd, want):
    """Drain the pty's controller side in a thread: tcdrain() on the device side waits until it is read."""
    import threading
    got = bytearray()

    def run():
        while len(got) < want:
            chunk = os.read(fd, 64)
            if not chunk:
                break
            got.extend(chunk)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return got, thread


class SerialWriteTest(unittest.TestCase):
    def test_writes_bytes_raw_to_a_real_pty(self):
        controller, device = pty.openpty()
        try:
            name = os.ttyname(device)
            got, thread = _reader(controller, 8)
            written = serial_write.write(name, 115200, b"\x01\x02hello\n")
            thread.join(5)
            self.assertEqual(written, 8)
            self.assertEqual(bytes(got), b"\x01\x02hello\n")  # raw: no \n -> \r\n translation
            attrs = termios.tcgetattr(device)
            self.assertEqual(attrs[1] & termios.OPOST, 0)
            self.assertEqual(attrs[3] & termios.ICANON, 0)
        finally:
            os.close(controller)
            os.close(device)

    def test_cli_reports_json_and_refuses_bad_input(self):
        controller, device = pty.openpty()
        try:
            name = os.ttyname(device)
            import contextlib
            import io
            out = io.StringIO()
            got, thread = _reader(controller, 2)
            with contextlib.redirect_stdout(out):
                self.assertEqual(serial_write.main([name, "9600", "4869"]), 0)
            thread.join(5)
            self.assertEqual(json.loads(out.getvalue()), {"port": name, "baud": 9600, "written": 2})
            self.assertEqual(bytes(got), b"Hi")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(serial_write.main([name, "12345", "00"]), 1)
                self.assertEqual(serial_write.main([name, "9600", "zz"]), 1)
                self.assertEqual(serial_write.main([name]), 2)
        finally:
            os.close(controller)
            os.close(device)


if __name__ == "__main__":
    unittest.main()
