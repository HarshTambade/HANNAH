"""UNIT and LOOPBACK tests: Modbus RTU framing, the serial line set up through termios, and the client and adapter against a simulated slave on a pseudo-terminal.

A pty has no baud rate, no RS-485 transceiver and no electrical noise. These
tests show the framing, the CRC, the timing logic and the error handling; they
don't show that a real device on a real line works. That needs hardware validation.
"""
import os
import termios
import struct
import tempfile
import time
import unittest
from unittest import mock

from hannah_edge import adapters, modbus
from hannah_edge.adapters.base import AdapterError
from hannah_edge.adapters.modbus_rtu_device import ModbusRtuDevice
from hannah_edge.modbus import ModbusError
from hannah_edge.modbus_rtu import RtuClient, check_frame, check_port, crc16, expected_length, frame, silence
from hannah_edge.sim.modbus_rtu_slave import RtuSlave
from tests.support import wait

METER = {
    "protocol": {"adapter": "modbus-rtu"},
    "points": [
        {"id": "voltage", "name": "Voltage", "kind": "sensor", "type": "number", "unit": "V", "range": [0, 300], "access": "read", "binding": {"register": {"table": "input", "address": 0, "type": "uint16", "scale": 0.1}}},
        {"id": "power", "name": "Power", "kind": "sensor", "type": "number", "unit": "W", "range": [0, 10000], "access": "read", "binding": {"register": {"table": "input", "address": 1, "type": "uint32"}}},
        {"id": "limit", "name": "Power limit", "kind": "actuator", "type": "number", "unit": "W", "range": [100, 3000], "step": 100, "access": "read-write", "binding": {"register": {"table": "holding", "address": 0, "type": "uint16"}}},
        {"id": "setpoint", "name": "Setpoint", "kind": "actuator", "type": "number", "range": [0, 100], "access": "read-write", "binding": {"register": {"table": "holding", "address": 10, "type": "float32", "wordOrder": "little"}}},
        {"id": "relay", "name": "Load relay", "kind": "actuator", "type": "boolean", "access": "read-write", "binding": {"register": {"table": "coil", "address": 0}}},
    ],
}


def meter(unit: int = 7) -> RtuSlave:
    slave = RtuSlave(unit=unit)
    slave.input.update({0: 2301, 1: 0, 2: 1500})
    slave.holding.update({0: 1000, 10: 0, 11: 0, 20: 5})
    slave.read_only_holding.add(20)
    slave.coils.update({0: False, 1: True})
    slave.discrete.update({3: True})
    return slave


class Frames(unittest.TestCase):
    def test_crc_matches_the_standards_examples(self):
        # Modbus over Serial Line V1.02 and the Application Protocol: read 3 holding registers from 0x006B on unit 17.
        self.assertEqual(frame(17, bytes.fromhex("03006B0003")), bytes.fromhex("1103006B00037687"))
        self.assertEqual(frame(1, bytes.fromhex("030000000A")), bytes.fromhex("01030000000AC5CD"))
        self.assertEqual(crc16(b""), 0xFFFF)
        self.assertTrue(check_frame(bytes.fromhex("1103006B00037687")))
        self.assertFalse(check_frame(bytes.fromhex("1103006B00037688")))

    def test_silence_and_answer_lengths(self):
        self.assertAlmostEqual(silence(9600, "N", 1), 3.5 * 10 / 9600)
        self.assertAlmostEqual(silence(9600, "E", 1), 3.5 * 11 / 9600)
        self.assertAlmostEqual(silence(1200, "N", 2), 3.5 * 11 / 1200)
        self.assertEqual(silence(38400), 0.00175)
        self.assertEqual(silence(115200), 0.00175)
        self.assertIsNone(expected_length(bytes((1,))))
        self.assertIsNone(expected_length(bytes((1, 3))))
        self.assertEqual(expected_length(bytes((1, 3, 4))), 9)
        self.assertEqual(expected_length(bytes((1, 0x83))), 5)
        self.assertEqual(expected_length(bytes((1, 16))), 8)
        self.assertEqual(expected_length(bytes((1, 43))), -1)

    def test_only_a_serial_device_is_opened(self):
        for path, reason in (("/etc/passwd", "bad-port"), ("/dev/../etc/passwd", "bad-port"), ("ttyUSB0", "bad-port"), ("/dev/ttyHANNAH-none", "unreachable"), ("/dev/null", "bad-port")):
            with self.assertRaises(ModbusError, msg=path) as raised:
                RtuClient(path, unit=1).connect()
            self.assertEqual(raised.exception.reason, reason, path)
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ModbusError):
                check_port(os.path.join(folder, "tty"))
        for bad in ({"baud": 9601}, {"parity": "mark"}, {"stop_bits": 3}, {"unit": 0}, {"unit": 248}):
            with self.assertRaises(ModbusError, msg=bad) as raised:
                RtuClient("/dev/null", **bad)
            self.assertEqual(raised.exception.reason, "bad-setting")


class ClientAndSlave(unittest.TestCase):
    def setUp(self):
        self.slave = meter()
        # No parity on the test line: a pseudo-terminal drops PARENB, and glibc 2.43 (Ubuntu 26.04) then fails a
        # reopen at the same speed with EINVAL, since nothing it asked for took effect. Real UARTs keep parity;
        # what parity the client asks for is checked in the next test, against the request itself.
        self.client = RtuClient(self.slave.port, 19200, "none", 1, unit=7, timeout=0.6)
        self.client.connect()

    def tearDown(self):
        self.client.close()
        self.slave.close()

    def test_the_line_is_raw_eight_bits_with_the_parity_and_speed_asked_for(self):
        # What the client asks the driver for. (A pseudo-terminal doesn't keep parity, stop bits or speed on
        # every system, so the settings are taken from the request, not read back from the test line.)
        requested = []
        real = termios.tcsetattr

        def capture(fd, when, attributes):
            requested.append(attributes)
            return real(fd, when, attributes)

        other = meter(unit=2)
        try:
            with mock.patch.object(termios, "tcsetattr", capture):
                for baud, parity, stop_bits in ((19200, "even", 1), (4800, "odd", 2)):
                    client = RtuClient(other.port, baud, parity, stop_bits, unit=2)
                    client.connect()
                    client.close()
        finally:
            other.close()
        (iflag, oflag, cflag, lflag, ispeed, ospeed, cc), second = requested[0], requested[1]
        self.assertEqual(cflag & termios.CSIZE, termios.CS8)
        self.assertTrue(cflag & termios.PARENB and cflag & termios.CREAD and cflag & termios.CLOCAL)
        self.assertFalse(cflag & termios.PARODD or cflag & termios.CSTOPB)
        self.assertFalse(lflag & (termios.ICANON | termios.ECHO | termios.ISIG) or iflag & (termios.IXON | termios.ICRNL) or oflag & termios.OPOST)
        self.assertEqual((ispeed, ospeed), (termios.B19200, termios.B19200))
        self.assertEqual((cc[termios.VMIN], cc[termios.VTIME]), (0, 0))
        self.assertTrue(second[2] & termios.PARODD and second[2] & termios.CSTOPB)
        self.assertEqual(second[4], termios.B4800)
        # The test line itself still reads back as raw.
        line = self.client.line_settings()
        self.assertFalse(line["icanon"] or line["echo"])

    def test_reads_every_table_and_writes(self):
        self.assertEqual(self.client.read("input", 0, 3), [2301, 0, 1500])
        self.assertEqual(self.client.read("holding", 0), [1000])
        self.assertEqual(self.client.read("coil", 0, 2), [False, True])
        self.assertEqual(self.client.read("discrete", 3), [True])
        self.client.write_coil(0, True)
        self.assertEqual(self.client.read("coil", 0), [True])
        self.client.write_registers(0, [1200])
        self.client.write_registers(10, modbus.words_of(42.5, "float32"))
        self.assertEqual(self.client.read("holding", 0), [1200])
        self.assertEqual(modbus.number_of(self.client.read("holding", 10, 2), "float32"), 42.5)
        functions = [request[1] for request, _quiet, _at in self.slave.frames]
        self.assertEqual(functions, [4, 3, 1, 2, 5, 1, 6, 16, 3, 3])
        self.assertEqual(self.slave.frames[7][0][:7], bytes.fromhex("0710000A000204"))

    def test_every_request_waits_for_three_and_a_half_characters_of_silence(self):
        for _ in range(6):
            self.client.read("holding", 0)
        gap = silence(19200, "N", 1)
        self.assertEqual(len(self.slave.frames), 6)
        for _request, quiet, _at in self.slave.frames[1:]:
            self.assertGreaterEqual(quiet, gap)

    def test_exceptions_are_typed(self):
        with self.assertRaises(ModbusError) as raised:
            self.client.read("holding", 500)
        self.assertEqual((raised.exception.reason, raised.exception.code), ("exception", 2))
        with self.assertRaises(ModbusError) as raised:
            self.client.write_registers(20, [1])
        self.assertEqual((raised.exception.reason, raised.exception.code), ("exception", 3))
        self.assertIn("refused the value", str(raised.exception))
        self.assertEqual(self.client.read("input", 0), [2301])

    def test_a_wrong_crc_is_refused_and_the_line_stays_usable(self):
        self.slave.fault, self.slave.fault_count = "crc", 1
        with self.assertRaises(ModbusError) as raised:
            self.client.read("holding", 0)
        self.assertEqual(raised.exception.reason, "crc")
        self.assertEqual(self.client.frames_refused, 1)
        self.assertEqual(self.client.read("holding", 0), [1000])

    def test_silence_a_short_answer_another_unit_and_trailing_bytes(self):
        for fault, reason in (("silent", "timeout"), ("short", "timeout"), ("other-unit", "protocol"), ("extra", "protocol")):
            self.slave.fault, self.slave.fault_count = fault, 1
            started = time.monotonic()
            with self.assertRaises(ModbusError, msg=fault) as raised:
                self.client.read("holding", 0)
            self.assertEqual(raised.exception.reason, reason, fault)
            self.assertLess(time.monotonic() - started, 0.6 + 0.4, fault)  # one deadline for the whole exchange
            self.assertEqual(self.client.read("holding", 0), [1000], fault)
        self.slave.fault, self.slave.fault_count = "trickle", 1
        self.assertEqual(self.client.read("input", 0, 3), [2301, 0, 1500])

    def test_a_trickling_answer_can_not_hold_the_line_past_the_deadline(self):
        self.slave.fault, self.slave.fault_count = "trickle", 1
        self.slave.trickle_s = 0.1  # 11 bytes over 1.1 s: the client's deadline is 0.6 s
        started = time.monotonic()
        with self.assertRaises(ModbusError) as raised:
            self.client.read("input", 0, 3)
        self.assertEqual(raised.exception.reason, "timeout")
        self.assertLess(time.monotonic() - started, 1.0)

    def test_a_bad_crc_request_is_ignored_by_the_slave(self):
        request = bytearray(frame(7, struct.pack(">BHH", 3, 0, 1)))
        request[-1] ^= 0xFF
        self.client._line.write(bytes(request), time.monotonic() + 1)
        self.assertTrue(wait(lambda: self.slave.bad_crc == 1, 1))

    def test_one_port_one_owner(self):
        second = RtuClient(self.slave.port, 19200, "none", 1, unit=7)
        with self.assertRaises(ModbusError) as raised:
            second.connect()
        self.assertEqual(raised.exception.reason, "busy")
        self.client.close()
        second.connect()
        self.assertEqual(second.read("holding", 0), [1000])
        second.close()


class Adapter(unittest.TestCase):
    def setUp(self):
        self.slave = meter()
        self.clock = [1000.0]
        self.device = ModbusRtuDevice({"id": "rtu1", "profile": METER, "settings": {"serialPort": self.slave.port, "baud": 9600, "parity": "none", "stopBits": 1, "unit": 7, "pollS": 1}}, clock=lambda: self.clock[0])

    def tearDown(self):
        self.device.stop()
        self.slave.close()

    def values(self):
        return {key: value["value"] for key, value in self.device.readings().items()}

    def test_reads_the_points_with_the_modbus_tcp_mapping_and_writes(self):
        self.device.start()
        self.assertEqual(self.device.connection()["state"], "online")
        self.assertEqual(self.values(), {"voltage": 230.1, "power": 1500, "limit": 1000, "setpoint": 0.0, "relay": False})
        self.device.write("limit", 1500)
        self.device.write("setpoint", 37.5)
        self.device.write("relay", True)
        self.assertEqual(self.slave.holding[0], 1500)
        self.assertEqual(modbus.number_of([self.slave.holding[10], self.slave.holding[11]], "float32", "little"), 37.5)
        self.assertTrue(self.slave.coils[0])
        self.device.refresh("setpoint")
        self.assertEqual(self.values()["setpoint"], 37.5)
        for point, value, reason in (("limit", 150, "bad-step"), ("limit", 9000, "out-of-range"), ("voltage", 1, "not-writable"), ("nothing", 1, "unknown-point")):
            with self.assertRaises(AdapterError) as raised:
                self.device.write(point, value)
            self.assertEqual(raised.exception.reason, reason)

    def test_a_bad_crc_spoils_one_reading_not_the_connection(self):
        self.device.start()
        self.slave.fault, self.slave.fault_count = "crc", 1
        self.clock[0] += 2
        self.device.poll()
        state = self.device.connection()
        self.assertEqual((state["state"], state["reason"]), ("online", "partial"))
        self.assertIn("CRC", state["message"])
        self.clock[0] += 2
        self.device.poll()
        self.assertEqual(self.device.connection()["state"], "online")
        self.assertIn("1 answer(s) refused for a bad CRC", self.device.connection()["message"])

    def test_a_silent_device_is_reported_and_the_port_reopened_after_a_pause(self):
        self.device.start()
        self.slave.fault, self.slave.fault_count = "silent", -1
        self.clock[0] += 2
        self.device.poll()
        self.assertEqual((self.device.connection()["state"], self.device.connection()["reason"]), ("error", "timeout"))
        self.slave.fault_count = 0
        self.device.poll()
        self.assertEqual(self.device.connection()["state"], "error")  # still pausing
        self.clock[0] += 3
        self.device.poll()
        self.assertEqual(self.device.connection()["state"], "online")

    def test_a_missing_port_and_a_bad_setting_are_named(self):
        for settings, reason in (({"serialPort": "/dev/ttyHANNAH-none"}, "unreachable"), ({"serialPort": self.slave.port, "baud": 1234}, "bad-setting"), ({"serialPort": self.slave.port, "unit": "x"}, "bad-setting")):
            device = ModbusRtuDevice({"id": "rtu2", "profile": METER, "settings": settings})
            device.start()
            self.assertEqual((device.connection()["state"], device.connection()["reason"]), ("error", reason), settings)
            device.stop()

    def test_runs_in_its_own_worker_process(self):
        worker = adapters.create({"id": "rtu3", "profile": METER, "settings": {"serialPort": self.slave.port, "unit": 7, "pollS": 1}}, isolated=True)
        try:
            worker.start()
            self.assertEqual(worker.connection()["state"], "online")
            worker.write("relay", True)
            self.assertTrue(self.slave.coils[0])
            self.assertEqual(worker.reading("voltage")["value"], 230.1)
        finally:
            worker.stop()


if __name__ == "__main__":
    unittest.main()
