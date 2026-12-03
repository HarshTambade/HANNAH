"""Malware scanners on this system: ClamAV over its own protocol, and YARA rules. Files never leave it."""
from __future__ import annotations

import logging
import pathlib
import re
import socket
import struct

from ..domain.enums import ScanStatus
from ..domain.messages import ScanResult

log = logging.getLogger("emailsec.scanners")
_CHUNK = 64 * 1024


class ClamAV:
    """clamd's INSTREAM command. The file is streamed to the daemon; nothing is written to disk here."""

    name = "clamav"

    def __init__(self, address: str, timeout: float = 120):
        host, _, port = address.rpartition(":")
        self._address, self._timeout = (host.strip("[]"), int(port)), timeout

    def _talk(self, payload: bytes, data: bytes | None = None) -> str:
        with socket.create_connection(self._address, timeout=self._timeout) as connection:
            connection.sendall(payload)
            if data is not None:
                for start in range(0, len(data), _CHUNK):
                    piece = data[start:start + _CHUNK]
                    connection.sendall(struct.pack(">I", len(piece)) + piece)
                connection.sendall(struct.pack(">I", 0))
            reply = bytearray()
            while not reply.endswith(b"\0") and len(reply) < 4096:
                part = connection.recv(4096)
                if not part:
                    break
                reply += part
        return reply.rstrip(b"\0").decode("utf-8", "replace")

    def available(self) -> bool:
        try:
            return self._talk(b"zPING\0") == "PONG"
        except OSError:
            return False

    def scan(self, data: bytes) -> ScanResult:
        try:
            reply = self._talk(b"zINSTREAM\0", data)
        except OSError as error:
            return ScanResult(scanner=self.name, status=ScanStatus.ERROR, detail=f"ClamAV can't be reached ({type(error).__name__}).")
        found = re.fullmatch(r"stream: (.{1,200}) FOUND", reply)
        if found:
            return ScanResult(scanner=self.name, status=ScanStatus.MALICIOUS, detail=found.group(1))
        if reply == "stream: OK":
            return ScanResult(scanner=self.name, status=ScanStatus.CLEAN)
        # "size limit exceeded" and the like: not scanned, so not clean.
        return ScanResult(scanner=self.name, status=ScanStatus.ERROR, detail=f"ClamAV didn't scan it: {reply[:120]}")


class Yara:
    """Rules from a folder. A rule's `severity` meta (low, medium, high) says how much a match counts."""

    name = "yara"

    def __init__(self, folder: str):
        import yara

        files = sorted(pathlib.Path(folder).glob("*.yar"))
        if not files:
            raise ValueError("No .yar files in the YARA rules folder.")
        self._rules = yara.compile(filepaths={path.stem: str(path) for path in files})
        self._error = yara.Error

    def scan(self, data: bytes) -> tuple[ScanResult, list[tuple[str, str]]]:
        """The result, and each matching rule with its severity."""
        try:
            matches = self._rules.match(data=data, timeout=20)
        except self._error as error:
            return ScanResult(scanner=self.name, status=ScanStatus.ERROR, detail=f"YARA failed ({str(error)[:80]})."), []
        found = [(match.rule, str(match.meta.get("severity", "medium")).lower()) for match in matches]
        status = ScanStatus.MALICIOUS if any(level == "high" for _, level in found) else ScanStatus.SUSPICIOUS if found else ScanStatus.CLEAN
        return ScanResult(scanner=self.name, status=status, detail=", ".join(rule for rule, _ in found)[:300]), found


def load_yara(folder: str) -> Yara | None:
    if not folder:
        return None
    try:
        return Yara(folder)
    except ImportError:
        log.error("YARA rules are configured but yara-python isn't installed: pip install yara-python")
    except Exception:
        log.exception("YARA rules couldn't be loaded")
    return None
