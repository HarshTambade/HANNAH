"""A serial line for sensors that talk text: raw mode through termios, read without blocking.

Opened with os.open and configured with termios, so it needs nothing outside
the standard library and works on a pseudo-terminal (os.openpty) the same way
as on a USB serial adapter, which is how the tests drive it.

The line never writes: the sensors here only talk.
"""
from __future__ import annotations

import os
import select

try:  # POSIX only. Without it (Windows) the runtime still loads; only a real serial line can't open.
    import termios
except ImportError:  # pragma: no cover
    termios = None

BAUD_RATES = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400)


class SerialError(Exception):
    pass


class SerialLine:
    def __init__(self, path: str, baudrate: int = 9600):
        if termios is None:
            raise SerialError("serial sensors need a POSIX system (termios); this one doesn't have it")
        if baudrate not in BAUD_RATES or not hasattr(termios, f"B{baudrate}"):
            raise SerialError(f"unsupported baud rate {baudrate}")
        self.path = path
        self.baudrate = baudrate
        self.fd: int | None = None

    def open(self) -> None:
        if self.fd is not None:
            return
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as error:
            raise SerialError(f"can't open {self.path} ({error.strerror or type(error).__name__})") from None
        try:
            attrs = termios.tcgetattr(fd)
            attrs[0] = 0                                                   # iflag: no translation of CR/NL, no flow control
            attrs[1] = 0                                                   # oflag
            attrs[2] = (attrs[2] & ~(termios.CSIZE | termios.PARENB | termios.CSTOPB)) | termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0                                                   # lflag: not canonical, no echo, no signals
            speed = getattr(termios, f"B{self.baudrate}")
            attrs[4] = attrs[5] = speed
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
        except termios.error as error:
            os.close(fd)
            raise SerialError(f"{self.path} isn't a serial line ({error})") from None
        self.fd = fd

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            finally:
                self.fd = None

    def read_available(self, limit: int = 4096, wait_s: float = 0.0) -> bytes:
        """Whatever has arrived, up to `limit` bytes; b"" when nothing has. Raises SerialError when the line is gone."""
        if self.fd is None:
            raise SerialError("the line isn't open")
        try:
            ready, _, _ = select.select([self.fd], [], [], max(0.0, wait_s))
            if not ready:
                return b""
            data = os.read(self.fd, limit)
        except BlockingIOError:
            return b""
        except OSError as error:
            raise SerialError(f"reading {self.path} failed ({error.strerror or type(error).__name__})") from None
        if data == b"":
            # Readable with nothing to read: the other end hung up (a USB adapter pulled out).
            raise SerialError(f"{self.path} was closed at the other end")
        return data


class LineSplitter:
    """Turns a byte stream into lines. Partial lines wait for the rest; overlong runs are thrown away.

    `terminators` ends a line (NMEA uses CR LF; MaxBotix ends each frame with CR).
    A run longer than `max_length` with no terminator is noise, not a line: it
    is dropped and counted, so a line that never ends can't grow memory.
    """

    def __init__(self, terminators: bytes = b"\r\n", max_length: int = 128):
        self.terminators = terminators
        self.max_length = max_length
        self._buffer = bytearray()
        self._skipping = False   # inside an overlong run: everything up to the next terminator is dropped with it
        self.dropped = 0

    def feed(self, data: bytes) -> list[bytes]:
        lines = []
        for byte in data:
            if byte in self.terminators:
                if self._buffer and not self._skipping:
                    lines.append(bytes(self._buffer))
                self._buffer.clear()
                self._skipping = False
                continue
            if self._skipping:
                continue
            self._buffer.append(byte)
            if len(self._buffer) > self.max_length:
                self._buffer.clear()
                self._skipping = True
                self.dropped += 1
        return lines

    @property
    def pending(self) -> bytes:
        return bytes(self._buffer)


class LineFed:
    """For a SensorChannel that reads text lines from a SerialLine: poll() reads, splits and hands each line to on_line().

    A line that can't be opened or read faults the sensor; it is tried again on
    the next poll, so a cable put back in recovers without a restart.
    """

    line: SerialLine | None = None
    splitter: LineSplitter

    def on_line(self, text: bytes) -> None:  # pragma: no cover - each driver defines it
        raise NotImplementedError

    def feed_bytes(self, data: bytes) -> None:
        for text in self.splitter.feed(data):
            self.on_line(text)

    def poll(self) -> None:
        if self.line is None:
            return
        try:
            self.line.open()
            for _ in range(16):   # bounded: a flooding line can't hold the control loop
                data = self.line.read_available()
                if not data:
                    break
                self.feed_bytes(data)
        except SerialError as error:
            self.line.close()
            self.fault(str(error))

    def close(self) -> None:
        if self.line is not None:
            self.line.close()
