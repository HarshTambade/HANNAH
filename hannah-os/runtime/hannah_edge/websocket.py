"""A WebSocket client (RFC 6455), enough to talk JSON to a local controller.

Matter (python-matter-server) and Z-Wave (zwave-js-server) both run their
radio stacks in a separate program that offers a WebSocket API on the local
network. This is the hub's side of that: the opening handshake with its
Sec-WebSocket-Accept check, masked client frames, text messages (fragmented or
not), ping/pong, the closing handshake, and limits on everything a server can
make the hub hold.

What it refuses rather than guesses at: an answer other than 101, a wrong
accept key, a masked or reserved-bit frame from the server (no extension is
negotiated), a control frame over 125 bytes or fragmented, a message over the
size limit, text that isn't UTF-8, and a binary message (neither API sends one).

It never follows a redirect, and a plain ws:// connection is only made to an
address on the local network (netpolicy). wss:// uses TLS with the system's
certificate store.
"""
from __future__ import annotations

import base64
import hashlib
import os
import select
import socket
import ssl
import struct
import time
import urllib.parse

from .netpolicy import PolicyError, require_local_or_tls

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_HEADER = 8192
MAX_MESSAGE = 8 * 1024 * 1024
TEXT, BINARY, CLOSE, PING, PONG, CONTINUATION = 0x1, 0x2, 0x8, 0x9, 0xA, 0x0


class WebSocketError(Exception):
    def __init__(self, message: str, reason: str = "error"):
        super().__init__(message)
        self.reason = reason


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")


def frame(opcode: int, payload: bytes, mask: bool = True, fin: bool = True, mask_key: bytes | None = None) -> bytes:
    """One frame. A client masks every frame it sends (RFC 6455 5.3)."""
    head = bytearray([(0x80 if fin else 0) | opcode])
    size = len(payload)
    bit = 0x80 if mask else 0
    if size < 126:
        head.append(bit | size)
    elif size < 65536:
        head.append(bit | 126)
        head += struct.pack(">H", size)
    else:
        head.append(bit | 127)
        head += struct.pack(">Q", size)
    if not mask:
        return bytes(head) + payload
    key = mask_key if mask_key is not None else os.urandom(4)
    return bytes(head) + key + _masked(payload, key)


def _masked(payload: bytes, key: bytes) -> bytes:
    if not payload:
        return b""
    whole = (key * (len(payload) // 4 + 1))[:len(payload)]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(whole, "big")).to_bytes(len(payload), "big")


def parse_url(url: str):
    """(tls, host, port, path) of a ws:// or wss:// address."""
    parsed = urllib.parse.urlsplit(str(url or ""))
    if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
        raise WebSocketError("The address must start with ws:// or wss://.", "bad-address")
    if parsed.username or parsed.password:
        raise WebSocketError("The address can't carry a user name or password.", "bad-address")
    try:
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
    except ValueError:
        raise WebSocketError("The port in the address isn't a number from 1 to 65535.", "bad-address") from None
    path = (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
    if any(ord(char) < 33 or ord(char) > 126 for char in path):
        raise WebSocketError("The path in the address has characters that can't be sent.", "bad-address")
    return parsed.scheme == "wss", parsed.hostname, port, path


class WebSocketClient:
    """One connection. Not thread-safe: one owner sends and receives."""

    def __init__(self, url: str, timeout: float = 5.0, max_message: int = MAX_MESSAGE, ca_file: str | None = None):
        self.tls, self.host, self.port, self.path = parse_url(url)
        self.timeout = float(timeout)
        self.max_message = int(max_message)
        self._ca_file = ca_file
        self._socket = None
        self._buffer = b""
        self.closed = True
        self.close_code = None

    # --- connection ---
    def connect(self) -> None:
        try:
            require_local_or_tls(self.host, self.tls, "A WebSocket connection")
        except PolicyError as error:
            raise WebSocketError(str(error), "insecure") from None
        deadline = time.monotonic() + self.timeout
        try:
            raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except socket.timeout:
            raise WebSocketError(f"No answer from {self.host}:{self.port}.", "timeout") from None
        except OSError as error:
            raise WebSocketError(f"Can't reach {self.host}:{self.port} ({type(error).__name__}).", "unreachable") from None
        if self.tls:
            try:
                context = ssl.create_default_context(cafile=self._ca_file) if self._ca_file else ssl.create_default_context()
                raw = context.wrap_socket(raw, server_hostname=self.host)
            except (ssl.SSLError, OSError) as error:
                raw.close()
                raise WebSocketError(f"The server's certificate wasn't accepted ({type(error).__name__}).", "tls") from None
        self._socket = raw
        self._buffer = b""
        try:
            self._handshake(deadline)
        except WebSocketError:
            self._drop()
            raise
        self.closed = False
        self.close_code = None

    def _handshake(self, deadline: float) -> None:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host = self.host if ":" not in self.host else f"[{self.host}]"
        default = 443 if self.tls else 80
        request = (f"GET {self.path} HTTP/1.1\r\nHost: {host}{'' if self.port == default else ':' + str(self.port)}\r\n"
                   f"Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                   "User-Agent: hannah-hub\r\n\r\n")
        self._send_raw(request.encode("ascii"), deadline)
        while b"\r\n\r\n" not in self._buffer:
            if len(self._buffer) > MAX_HEADER:
                raise WebSocketError("The server's handshake answer was too long.", "protocol")
            self._fill(deadline)
        head, self._buffer = self._buffer.split(b"\r\n\r\n", 1)
        if len(head) > MAX_HEADER:
            raise WebSocketError("The server's handshake answer was too long.", "protocol")
        lines = head.decode("latin-1").split("\r\n")
        status = lines[0].split(" ", 2)
        if len(status) < 2 or not status[0].startswith("HTTP/1."):
            raise WebSocketError("The server didn't answer in HTTP.", "protocol")
        if status[1] != "101":
            raise WebSocketError(f"The server answered {status[1][:3]} instead of switching to WebSocket.", "refused")
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        if headers.get("upgrade", "").lower() != "websocket" or "upgrade" not in headers.get("connection", "").lower():
            raise WebSocketError("The server didn't agree to the WebSocket upgrade.", "protocol")
        if headers.get("sec-websocket-accept") != accept_key(key):
            raise WebSocketError("The server's accept key is wrong.", "protocol")
        if headers.get("sec-websocket-extensions"):
            raise WebSocketError("The server named an extension that wasn't asked for.", "protocol")

    def close(self, code: int = 1000) -> None:
        if self._socket and not self.closed:
            self.closed = True
            try:
                self._send_raw(frame(CLOSE, struct.pack(">H", code)), time.monotonic() + 1.0)
            except WebSocketError:
                pass
        self._drop()

    def _drop(self) -> None:
        self.closed = True
        if self._socket:
            try:
                self._socket.close()
            except OSError:
                pass
            self._socket = None

    # --- bytes ---
    def _send_raw(self, data: bytes, deadline: float) -> None:
        if not self._socket:
            raise WebSocketError("Not connected.", "disconnected")
        left = deadline - time.monotonic()
        if left <= 0:
            raise WebSocketError("The server didn't answer in time.", "timeout")
        try:
            self._socket.settimeout(left)
            self._socket.sendall(data)
        except socket.timeout:
            self._drop()
            raise WebSocketError("The server didn't take what was sent in time.", "timeout") from None
        except OSError:
            self._drop()
            raise WebSocketError("The connection dropped.", "disconnected") from None

    def _fill(self, deadline: float) -> None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise WebSocketError("The server didn't answer in time.", "timeout")
        try:
            self._socket.settimeout(left)
            chunk = self._socket.recv(65536)
        except socket.timeout:
            raise WebSocketError("The server didn't answer in time.", "timeout") from None
        except (OSError, AttributeError):
            self._drop()
            raise WebSocketError("The connection dropped.", "disconnected") from None
        if not chunk:
            self._drop()
            raise WebSocketError("The server closed the connection.", "disconnected")
        self._buffer += chunk

    def _exact(self, count: int, deadline: float) -> bytes:
        while len(self._buffer) < count:
            self._fill(deadline)
        out, self._buffer = self._buffer[:count], self._buffer[count:]
        return out

    # --- messages ---
    def send_text(self, text: str) -> None:
        data = text.encode("utf-8")
        if len(data) > self.max_message:
            raise WebSocketError("The message is too large to send.", "too-large")
        self._send_raw(frame(TEXT, data), time.monotonic() + self.timeout)

    def pending(self) -> bool:
        """Is anything waiting to be read right now?"""
        if self._buffer:
            return True
        if not self._socket:
            return False
        if isinstance(self._socket, ssl.SSLSocket) and self._socket.pending():
            return True
        try:
            readable, _, _ = select.select([self._socket], [], [], 0)
        except (OSError, ValueError):
            return True  # let the read report what is wrong
        return bool(readable)

    def receive(self, timeout: float | None = None) -> str:
        """The next text message. The timeout bounds the whole message, not each read: a server
        that sends one byte at a time can't hold the hub. Pings are answered on the way."""
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        try:
            return self._receive(deadline)
        except WebSocketError as error:
            if error.reason == "timeout":
                self._drop()  # part of a frame may have been read: the stream can't be trusted any more
            raise

    def _receive(self, deadline: float) -> str:
        parts: list = []
        size = 0
        first = None
        while True:
            if self.closed or not self._socket:
                raise WebSocketError("The connection is closed.", "disconnected")
            fin, opcode, payload = self._frame(deadline, self.max_message - size)
            if opcode >= 0x8:
                self._control(opcode, payload, deadline)
                continue
            if opcode == CONTINUATION:
                if first is None:
                    self._fail(1002, "A continuation frame came without a message to continue.")
            elif first is not None:
                self._fail(1002, "A new message started before the last one finished.")
            elif opcode == TEXT:
                first = opcode
            elif opcode == BINARY:
                first = opcode
            else:
                self._fail(1002, f"The server sent an unknown frame type ({opcode}).")
            parts.append(payload)
            size += len(payload)
            if fin:
                break
        if first == BINARY:
            self._fail(1003, "The server sent a binary message; only text is expected.")
        try:
            return b"".join(parts).decode("utf-8")
        except UnicodeDecodeError:
            self._fail(1007, "The server sent text that isn't UTF-8.")

    def _frame(self, deadline: float, room: int):
        first, second = self._exact(2, deadline)
        fin, opcode = bool(first & 0x80), first & 0x0F
        if first & 0x70:
            self._fail(1002, "The server set reserved bits that weren't negotiated.")
        if second & 0x80:
            self._fail(1002, "The server masked a frame; servers must not.")
        size = second & 0x7F
        if opcode >= 0x8 and (size > 125 or not fin):
            self._fail(1002, "The server sent a malformed control frame.")
        if size == 126:
            size = struct.unpack(">H", self._exact(2, deadline))[0]
        elif size == 127:
            size = struct.unpack(">Q", self._exact(8, deadline))[0]
            if size >> 63:
                self._fail(1002, "The server sent an impossible frame length.")
        if opcode < 0x8 and size > room:
            self._fail(1009, f"The server's message is larger than {self.max_message} bytes.")
        return fin, opcode, self._exact(size, deadline)

    def _control(self, opcode: int, payload: bytes, deadline: float) -> None:
        if opcode == PING:
            self._send_raw(frame(PONG, payload), deadline)
        elif opcode == PONG:
            return
        elif opcode == CLOSE:
            self.close_code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 1005
            try:
                self._send_raw(frame(CLOSE, payload[:2]), deadline)
            except WebSocketError:
                pass
            self._drop()
            raise WebSocketError(f"The server closed the connection (code {self.close_code}).", "closed")
        else:
            self._fail(1002, f"The server sent an unknown control frame ({opcode}).")

    def ping(self, payload: bytes = b"hannah") -> None:
        self._send_raw(frame(PING, payload[:125]), time.monotonic() + self.timeout)

    def _fail(self, code: int, message: str):
        """Close with a reason code and raise. Nothing more is read from a server that broke the protocol."""
        self.close(code)
        raise WebSocketError(message, "too-large" if code == 1009 else "protocol")
