"""Modbus RTU over a serial line (RS-485 or RS-232), with the standard library only.

The line is opened with os.open and set up with termios: the baud rate, parity,
one or two stop bits, eight data bits, raw mode (no echo, no line editing, no
translation of bytes, no flow control). The port is locked for this process so
two adapters can't talk over each other on one bus.

Framing: address, function, data, CRC-16/Modbus (low byte first). Before each
request the line must have been silent for 3.5 character times (fixed at
1.75 ms above 19200 baud, as the standard says), and any stale bytes are
dropped. An answer is read until its length, known from its function code,
is complete; the whole exchange has one deadline. A frame with a wrong CRC is
refused. An exception answer becomes a ModbusError that names it.

Not enforced: the 1.5-character gap inside a frame. USB serial adapters
deliver bytes in bursts, so a gap inside a frame is common and harmless; a
frame cut short still fails on its length or its CRC.

The function codes and number formats are Modbus TCP's (modbus.py): 1-6 and 16.
The standard: Modbus over Serial Line V1.02 and Modbus Application Protocol V1.1b3.
"""
from __future__ import annotations

import errno
import fcntl
import os
import re
import select
import stat
import struct
import termios
import threading
import time

from .modbus import EXCEPTIONS, ModbusClient, ModbusError

BAUDS = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)
# Linux keeps the line speed in c_cflag too (CBAUD, with BOTHER in CBAUDEX; CIBAUD for input); macOS has none of these.
SPEED_BITS = getattr(termios, "CBAUD", 0) | getattr(termios, "CBAUDEX", 0) | getattr(termios, "CIBAUD", 0)
PARITIES = {"none": "N", "even": "E", "odd": "O", "N": "N", "E": "E", "O": "O"}
# A serial device node: /dev/ttyUSB0, /dev/ttyAMA0, /dev/serial/by-id/usb-FTDI_...-port0, /dev/pts/3 (a test pty).
PORT_PATH = re.compile(r"^/dev/(?:[A-Za-z0-9_.:+-]+/){0,3}[A-Za-z0-9_.:+-]{1,120}$")
MAX_FRAME = 256


def crc16(data: bytes) -> int:
    """CRC-16/Modbus: polynomial 0xA001 (reflected 0x8005), start 0xFFFF."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def frame(unit: int, pdu: bytes) -> bytes:
    """An RTU frame: unit address, PDU, then the CRC low byte first."""
    body = bytes((unit,)) + pdu
    return body + struct.pack("<H", crc16(body))


def check_frame(data: bytes) -> bool:
    return len(data) >= 4 and struct.unpack("<H", data[-2:])[0] == crc16(data[:-2])


def char_time(baud: int, parity: str = "N", stop_bits: int = 1) -> float:
    """Seconds one character takes on the line: start bit, 8 data bits, parity bit if any, stop bits."""
    return (1 + 8 + (0 if parity == "N" else 1) + stop_bits) / baud


def silence(baud: int, parity: str = "N", stop_bits: int = 1) -> float:
    """The quiet time that separates frames: 3.5 characters, or 1.75 ms above 19200 baud."""
    return 0.00175 if baud > 19200 else 3.5 * char_time(baud, parity, stop_bits)


def expected_length(head: bytes) -> int | None:
    """How long an answer is, once its first three bytes are known. None while it can't be told yet."""
    if len(head) < 2:
        return None
    function = head[1]
    if function & 0x80:
        return 5
    if function in (1, 2, 3, 4):
        return None if len(head) < 3 else 3 + head[2] + 2
    if function in (5, 6, 15, 16):
        return 8
    return -1


def check_port(path: str) -> str:
    """The port must be a character device under /dev. Nothing else is opened."""
    path = str(path or "")
    if not PORT_PATH.match(path) or "/../" in path or path.endswith("/.."):
        raise ModbusError(f"{path!r} isn't a serial port. Use a device such as /dev/ttyUSB0 or /dev/serial/by-id/….", "bad-port")
    try:
        mode = os.stat(path).st_mode
    except FileNotFoundError:
        raise ModbusError(f"There is no serial port {path}. Is the adapter plugged in?", "unreachable") from None
    except PermissionError:
        raise ModbusError(f"The hub may not use {path}. Add the hub's user to the group that owns it (often dialout).", "permission") from None
    if not stat.S_ISCHR(mode):
        raise ModbusError(f"{path} isn't a serial device.", "bad-port")
    return path


class SerialPort:
    """One serial line in raw mode. Not thread-safe by itself; RtuClient holds the lock."""

    def __init__(self, path: str, baud: int = 9600, parity: str = "N", stop_bits: int = 1):
        if int(baud) not in BAUDS:
            raise ModbusError(f"{baud} baud isn't supported. Use one of: {', '.join(map(str, BAUDS))}.", "bad-setting")
        if str(parity) not in PARITIES:
            raise ModbusError("Parity must be none, even or odd.", "bad-setting")
        if int(stop_bits) not in (1, 2):
            raise ModbusError("Stop bits must be 1 or 2.", "bad-setting")
        self.path, self.baud, self.parity, self.stop_bits = path, int(baud), PARITIES[str(parity)], int(stop_bits)
        self.fd = None

    def open(self) -> None:
        path = check_port(self.path)
        try:
            fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            raise ModbusError(f"The hub may not open {path}. Add the hub's user to the group that owns it (often dialout).", "permission") from None
        except OSError as error:
            raise ModbusError(f"{path} couldn't be opened ({errno.errorcode.get(error.errno, 'error')}).", "unreachable") from None
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ModbusError(f"{path} is already in use by another program or device.", "busy") from None
            self._configure(fd)
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd

    def _configure(self, fd: int) -> None:
        speed = getattr(termios, f"B{self.baud}", None)
        if speed is None:
            raise ModbusError(f"This system can't set {self.baud} baud.", "bad-setting")
        try:
            iflag, oflag, cflag, lflag, _ispeed, _ospeed, cc = termios.tcgetattr(fd)
        except termios.error:
            raise ModbusError(f"{self.path} isn't a terminal device, so it can't be a serial port.", "bad-port") from None
        iflag &= ~(termios.IGNBRK | termios.BRKINT | termios.PARMRK | termios.ISTRIP | termios.INLCR | termios.IGNCR | termios.ICRNL | termios.IXON | termios.IXOFF | termios.IXANY | termios.INPCK)
        oflag &= ~termios.OPOST
        lflag &= ~(termios.ECHO | termios.ECHONL | termios.ICANON | termios.ISIG | termios.IEXTEN)
        cflag &= ~(termios.CSIZE | termios.PARENB | termios.PARODD | termios.CSTOPB | getattr(termios, "CRTSCTS", 0))
        # The speed goes in the speed fields only. A line set before (by us or anyone) can carry speed bits in
        # c_cflag, BOTHER among them on Linux, and newer C libraries refuse those next to a standard speed (EINVAL).
        cflag &= ~SPEED_BITS
        cflag |= termios.CS8 | termios.CREAD | termios.CLOCAL
        if self.parity != "N":
            cflag |= termios.PARENB
            iflag |= termios.INPCK
            if self.parity == "O":
                cflag |= termios.PARODD
        if self.stop_bits == 2:
            cflag |= termios.CSTOPB
        cc = list(cc)
        cc[termios.VMIN] = 0
        cc[termios.VTIME] = 0
        try:
            termios.tcsetattr(fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, speed, speed, cc])
        except termios.error as error:
            code = errno.errorcode.get(error.args[0], str(error.args[0])) if error.args else "error"
            raise ModbusError(f"{self.path} refused the line settings ({code}).", "bad-setting") from None
        try:
            termios.tcflush(fd, termios.TCIOFLUSH)
        except termios.error:
            # Some drivers (and pseudo-terminals) refuse a flush; the stale bytes are read off before each request anyway.
            pass

    def settings(self) -> dict:
        """What the line is actually set to, read back from the driver."""
        iflag, _oflag, cflag, lflag, ispeed, ospeed, _cc = termios.tcgetattr(self.fd)
        return {"cs8": cflag & termios.CSIZE == termios.CS8, "parenb": bool(cflag & termios.PARENB), "parodd": bool(cflag & termios.PARODD), "cstopb": bool(cflag & termios.CSTOPB),
                "icanon": bool(lflag & termios.ICANON), "echo": bool(lflag & termios.ECHO), "ixon": bool(iflag & termios.IXON), "ispeed": ispeed, "ospeed": ospeed}

    def drain_input(self) -> None:
        try:
            termios.tcflush(self.fd, termios.TCIFLUSH)
        except termios.error:
            pass
        # A pty (and some drivers) ignore the flush: read off whatever is waiting.
        while select.select([self.fd], [], [], 0)[0]:
            try:
                if not os.read(self.fd, 4096):
                    break
            except BlockingIOError:
                break
            except OSError:
                raise ModbusError("The serial port went away.", "disconnected") from None

    def write(self, data: bytes, deadline: float) -> None:
        sent = 0
        while sent < len(data):
            left = deadline - time.monotonic()
            if left <= 0:
                raise ModbusError("The serial port didn't take the request in time.", "timeout")
            if not select.select([], [self.fd], [], left)[1]:
                continue
            try:
                sent += os.write(self.fd, data[sent:])
            except BlockingIOError:
                continue
            except OSError:
                raise ModbusError("The serial port went away.", "disconnected") from None
        try:
            termios.tcdrain(self.fd)
        except termios.error:
            pass

    def read(self, deadline: float, size: int = 256) -> bytes:
        """Some bytes, or b"" when the deadline passes first."""
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([self.fd], [], [], left)[0]:
            return b""
        try:
            data = os.read(self.fd, size)
        except BlockingIOError:
            return b""
        except OSError:
            raise ModbusError("The serial port went away.", "disconnected") from None
        if not data:
            raise ModbusError("The serial port went away.", "disconnected")
        return data

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)  # closing releases the lock
            except OSError:
                pass
            self.fd = None


class RtuClient(ModbusClient):
    """A Modbus RTU master for one slave unit on one serial line. read(), write_coil() and write_registers() are Modbus TCP's."""

    def __init__(self, port: str, baud: int = 9600, parity: str = "N", stop_bits: int = 1, unit: int = 1, timeout: float = 1.0):
        unit = int(unit)
        if not 1 <= unit <= 247:
            raise ModbusError("A Modbus RTU unit address is 1 to 247.", "bad-setting")
        self._line = SerialPort(port, baud, parity, stop_bits)
        self.host, self.port, self.unit, self.timeout = port, 0, unit, float(timeout)
        self._lock = threading.Lock()
        self._socket = None  # unused: kept so the TCP client's helpers see "not connected" correctly
        self._quiet_from = 0.0
        self._gap = silence(self._line.baud, self._line.parity, self._line.stop_bits)
        self.frames_refused = 0

    def connect(self) -> None:
        self._line.open()
        self._quiet_from = time.monotonic()

    @property
    def connected(self) -> bool:
        return self._line.fd is not None

    def close(self) -> None:
        with self._lock:
            self._line.close()

    def _wait_for_silence(self, deadline: float) -> None:
        # The bus must have been quiet for 3.5 characters before a frame starts.
        # Anything heard meanwhile is someone else's traffic or a late answer: dropped.
        while True:
            self._line.drain_input()
            quiet_until = self._quiet_from + self._gap
            now = time.monotonic()
            if now >= quiet_until:
                return
            if now >= deadline:
                raise ModbusError("The serial line never went quiet.", "timeout")
            if self._line.read(min(quiet_until, deadline), 4096):
                self._quiet_from = time.monotonic()

    def _call(self, function: int, data: bytes) -> bytes:
        with self._lock:
            if self._line.fd is None:
                raise ModbusError("The serial port isn't open.", "disconnected")
            deadline = time.monotonic() + self.timeout
            self._wait_for_silence(deadline)
            self._line.write(frame(self.unit, bytes((function,)) + data), deadline)
            answer = b""
            try:
                while True:
                    want = expected_length(answer[:3])
                    if want == -1:
                        raise ModbusError("The device answered with a function HANNAH didn't ask for.", "protocol")
                    if want is not None and len(answer) >= want:
                        break
                    chunk = self._line.read(deadline, MAX_FRAME)
                    if not chunk:
                        raise ModbusError("The device didn't answer in time." if not answer else "The device's answer was cut short.", "timeout")
                    answer += chunk
                    if len(answer) > MAX_FRAME:
                        raise ModbusError("The answer was longer than a Modbus frame can be.", "protocol")
                extra = answer[want:]
                answer = answer[:want]
                if extra:
                    raise ModbusError("The device sent more than one answer.", "protocol")
            finally:
                self._quiet_from = time.monotonic()
            if not check_frame(answer):
                self.frames_refused += 1
                raise ModbusError("The answer's CRC didn't match: noise on the line, or a wrong baud rate or parity. It was refused.", "crc")
            if answer[0] != self.unit:
                raise ModbusError(f"Unit {answer[0]} answered instead of unit {self.unit}.", "protocol")
            pdu = answer[1:-2]
            if pdu[0] == function | 0x80:
                code = pdu[1]
                raise ModbusError(f"Modbus exception {code}: {EXCEPTIONS.get(code, 'unknown')}.", "exception", code)
            if pdu[0] != function:
                raise ModbusError("The device answered a different function.", "protocol")
            return pdu[1:]

    def line_settings(self) -> dict:
        return self._line.settings()
