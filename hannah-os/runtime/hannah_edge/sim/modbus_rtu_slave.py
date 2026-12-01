"""A simulated Modbus RTU slave on a pseudo-terminal, for tests. Not a product, and not a model of any product.

os.openpty() gives a pair: the hub opens the terminal end (`port`) as if it
were /dev/ttyUSB0, and this slave answers on the other end. The tables and the
answers are the Modbus TCP test server's; only the framing (address, CRC) and
the line timing differ. A pty has no baud rate: bytes arrive as fast as they
are written, so this checks framing and timing logic, not electrical behaviour.

Faults a test can ask for: a wrong CRC on the next answer, silence, an answer
from another unit, an answer cut in half, an answer sent a byte at a time.
"""
from __future__ import annotations

import os
import select
import threading
import time
import tty

from ..modbus_rtu import check_frame, frame
from .modbus_server import Registers


def _request_length(data: bytes) -> int | None:
    if len(data) < 2:
        return None
    function = data[1]
    if function in (1, 2, 3, 4, 5, 6):
        return 8
    if function in (15, 16):
        return None if len(data) < 7 else 9 + data[6]
    return len(data)  # unknown function: take what came; it is answered with exception 1


class RtuSlave(Registers):
    def __init__(self, unit: int = 1):
        super().__init__(unit)
        self._master, self._slave = os.openpty()
        tty.setraw(self._slave)
        self.port = os.ttyname(self._slave)
        self.frames: list = []        # each request as received: (bytes, seconds of silence before it, when it started)
        self.bad_crc = 0
        self.fault = None             # "crc", "silent", "other-unit", "short", "trickle", "extra"
        self.fault_count = 0
        self.delay = 0.0
        self.trickle_s = 0.003
        self._last_activity = time.monotonic()
        self._running = True
        self._thread = threading.Thread(target=self._serve, name="sim-modbus-rtu", daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        buffer = b""
        started = 0.0
        quiet_before = 0.0
        while self._running:
            try:
                ready = select.select([self._master], [], [], 0.05)[0]
            except (OSError, ValueError):
                return
            if not ready:
                if buffer and time.monotonic() - self._last_activity > 0.2:
                    buffer = b""  # a broken frame: a real slave resynchronises on the silence
                continue
            try:
                chunk = os.read(self._master, 512)
            except OSError:
                return
            now = time.monotonic()
            if not buffer:
                quiet_before = now - self._last_activity
                started = now
            self._last_activity = now
            buffer += chunk
            while True:
                want = _request_length(buffer)
                if want is None or len(buffer) < want:
                    break
                request, buffer = buffer[:want], buffer[want:]
                self.frames.append((request, quiet_before, started))
                self._handle(request)
                quiet_before = 0.0

    def _send(self, data: bytes) -> None:
        try:
            os.write(self._master, data)
        except OSError:
            return  # closed while answering
        self._last_activity = time.monotonic()

    def _handle(self, request: bytes) -> None:
        if not check_frame(request):
            self.bad_crc += 1
            return  # a slave never answers a frame with a bad CRC
        if request[0] != self.unit:
            return  # another unit's request: stay silent, as on a shared bus
        self.requests += 1
        answer = frame(self.unit, self._answer(request[1], request[2:-2]))
        fault = self.fault if self.fault_count != 0 else None
        if self.fault_count > 0:
            self.fault_count -= 1
        if self.delay:
            time.sleep(self.delay)
        if fault == "silent":
            return
        if fault == "crc":
            answer = answer[:-1] + bytes(((answer[-1] + 1) & 0xFF,))
        elif fault == "other-unit":
            answer = frame((self.unit % 247) + 1, answer[1:-2])
        elif fault == "short":
            answer = answer[: len(answer) // 2]
        elif fault == "extra":
            answer = answer + b"\x00\x01"
        if fault == "trickle":
            for index in range(len(answer)):
                self._send(answer[index:index + 1])
                time.sleep(self.trickle_s)
            return
        self._send(answer)

    def close(self) -> None:
        self._running = False
        self._thread.join(timeout=1.0)
        for fd in (self._slave, self._master):
            try:
                os.close(fd)
            except OSError:
                pass

