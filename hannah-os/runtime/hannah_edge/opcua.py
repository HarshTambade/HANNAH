"""OPC UA over TCP (opc.tcp, UA Binary): the client a hub needs, with no library.

What it does: Hello/Acknowledge, OpenSecureChannel, GetEndpoints,
CreateSession, ActivateSession (anonymous), Read of the Value attribute,
Write of the Value attribute, Browse of one node's forward hierarchical
references, CloseSession and CloseSecureChannel.

Security: SecurityPolicy None and MessageSecurityMode None ONLY. Nothing is
signed or encrypted, so, like Modbus, the client refuses any address that isn't
on the local network. Sign and SignAndEncrypt (Basic256Sha256, Aes128/256 and
the rest) are NOT implemented: they need X.509 application certificates and
RSA, which the standard library doesn't have. Before a session is made the
client asks the server for its endpoints; a server that offers no
None/None endpoint is refused with reason "security-required". It is never
silently downgraded: a server that asks for signing or encryption gets no
connection at all. User name, certificate and issued-token sign-in are not
implemented either; a server with no anonymous token on its None endpoint is
refused with "auth-required".

Limits: every chunk, message and chunk count is bounded (Hello states them; an
answer over them is refused before it is read), each exchange has one deadline
for the whole answer, and an answer that is cut short or doesn't decode raises
OpcUaError("malformed"). Nothing a server sends can crash the caller.

Not implemented: subscriptions and monitored items (points are polled),
BrowseNext (Browse returns at most 1000 references), method calls, history,
attributes other than Value, reverse connect, the HTTPS and WebSocket
transports, and discovery servers.

The standard: OPC 10000-4 (Services) and OPC 10000-6 (Mappings), version 1.04.
"""
from __future__ import annotations

import os
import socket
import struct
import threading
import time
import uuid

from .netpolicy import PolicyError, is_local

NONE_POLICY = "http://opcfoundation.org/UA/SecurityPolicy#None"
UATCP_PROFILE = "http://opcfoundation.org/UA-Profile/Transport/uatcp-uasc-uabinary"
PROTOCOL_VERSION = 0
RECEIVE_BUFFER = 65536
MIN_BUFFER = 8192
MAX_MESSAGE = 1024 * 1024
MAX_CHUNKS = 64
MAX_ARRAY = 10_000
MAX_DEPTH = 8
VALUE = 13  # AttributeId of Value
EPOCH = 11644473600  # seconds from 1601-01-01 to 1970-01-01

# Binary encoding ids of the services used (namespace 0).
OPEN_REQ, OPEN_RES = 446, 449
CLOSE_CHANNEL_REQ = 452
ENDPOINTS_REQ, ENDPOINTS_RES = 428, 431
CREATE_REQ, CREATE_RES = 461, 464
ACTIVATE_REQ, ACTIVATE_RES = 467, 470
CLOSE_SESSION_REQ, CLOSE_SESSION_RES = 473, 476
READ_REQ, READ_RES = 631, 634
WRITE_REQ, WRITE_RES = 673, 676
BROWSE_REQ, BROWSE_RES = 527, 530
SERVICE_FAULT = 397
ANONYMOUS_TOKEN = 321

STATUS = {
    0x80010000: "BadUnexpectedError", 0x80020000: "BadInternalError", 0x80070000: "BadDecodingError", 0x800A0000: "BadTimeout",
    0x800B0000: "BadServiceUnsupported", 0x800E0000: "BadNothingToDo", 0x80100000: "BadTooManyOperations", 0x801F0000: "BadUserAccessDenied",
    0x80200000: "BadIdentityTokenInvalid", 0x80210000: "BadIdentityTokenRejected", 0x80220000: "BadSecureChannelIdInvalid",
    0x80250000: "BadSessionIdInvalid", 0x80260000: "BadSessionClosed", 0x80270000: "BadSessionNotActivated", 0x80320000: "BadWaitingForInitialData",
    0x80330000: "BadNodeIdInvalid", 0x80340000: "BadNodeIdUnknown", 0x80350000: "BadAttributeIdInvalid", 0x803A0000: "BadNotReadable",
    0x803B0000: "BadNotWritable", 0x803C0000: "BadOutOfRange", 0x803E0000: "BadNotFound", 0x80550000: "BadSecurityPolicyRejected",
    0x80560000: "BadTooManySessions", 0x80740000: "BadTypeMismatch", 0x80800000: "BadTcpMessageTooLarge", 0x807E0000: "BadTcpMessageTypeInvalid",
    0x80860000: "BadSecurityModeRejected", 0x80130000: "BadSecurityChecksFailed",
}

# Built-in types a value can be written as. Reading understands all 25.
TYPES = {"Boolean": 1, "SByte": 2, "Byte": 3, "Int16": 4, "UInt16": 5, "Int32": 6, "UInt32": 7, "Int64": 8, "UInt64": 9, "Float": 10, "Double": 11, "String": 12}
_SCALAR = {1: "<?", 2: "<b", 3: "<B", 4: "<h", 5: "<H", 6: "<i", 7: "<I", 8: "<q", 9: "<Q", 10: "<f", 11: "<d", 13: "<q", 19: "<I"}


class OpcUaError(Exception):
    def __init__(self, message: str, reason: str = "error", status: int = 0):
        super().__init__(message)
        self.reason = reason
        self.status = status


def status_name(code: int) -> str:
    return STATUS.get(code & 0xFFFF0000, f"0x{code:08X}")


def is_bad(code: int) -> bool:
    return bool(code & 0x80000000)


def now_datetime() -> int:
    return int((time.time() + EPOCH) * 10_000_000)


# --- NodeIds ---
class NodeId(tuple):
    """(namespace, identifier): identifier is an int (numeric), str (string), uuid.UUID (guid) or bytes (opaque)."""

    def __new__(cls, namespace: int, identifier):
        return super().__new__(cls, (int(namespace), identifier))

    @property
    def namespace(self) -> int:
        return self[0]

    @property
    def identifier(self):
        return self[1]

    def __str__(self) -> str:
        kind = {int: "i", str: "s", bytes: "b"}.get(type(self[1]), "g")
        value = self[1].hex() if isinstance(self[1], bytes) else self[1]
        return (f"ns={self[0]};" if self[0] else "") + f"{kind}={value}"

    @classmethod
    def parse(cls, text) -> "NodeId":
        """The standard text form: "i=2258", "ns=2;s=Boiler.Temperature", "ns=3;g=…", "ns=1;b=<hex>"."""
        if isinstance(text, NodeId):
            return text
        text = str(text or "").strip()
        namespace = 0
        if text.startswith("ns="):
            head, _, text = text.partition(";")
            if not head[3:].isdigit() or int(head[3:]) > 65535:
                raise OpcUaError(f"{head!r} isn't a namespace index.", "bad-node")
            namespace = int(head[3:])
        kind, _, value = text.partition("=")
        try:
            if kind == "i" and value.isdigit() and int(value) <= 0xFFFFFFFF:
                return cls(namespace, int(value))
            if kind == "s" and 0 < len(value) <= 4096:
                return cls(namespace, value)
            if kind == "g":
                return cls(namespace, uuid.UUID(value))
            if kind == "b" and value:
                return cls(namespace, bytes.fromhex(value))
        except ValueError:
            pass
        raise OpcUaError(f"{text!r} isn't a NodeId such as ns=2;s=Temperature or ns=2;i=1001.", "bad-node")


NULL_NODE = NodeId(0, 0)


# --- encoding ---
def u8(value: int) -> bytes:
    return struct.pack("<B", value)


def u16(value: int) -> bytes:
    return struct.pack("<H", value)


def u32(value: int) -> bytes:
    return struct.pack("<I", value)


def i32(value: int) -> bytes:
    return struct.pack("<i", value)


def f64(value: float) -> bytes:
    return struct.pack("<d", value)


def boolean(value: bool) -> bytes:
    return b"\x01" if value else b"\x00"


def string(value) -> bytes:
    if value is None:
        return i32(-1)
    raw = value.encode("utf-8") if isinstance(value, str) else bytes(value)
    return i32(len(raw)) + raw


bytestring = string


def array(items, encode) -> bytes:
    if items is None:
        return i32(-1)
    return i32(len(items)) + b"".join(encode(item) for item in items)


def nodeid(node: NodeId) -> bytes:
    namespace, identifier = node
    if isinstance(identifier, int):
        if namespace == 0 and identifier < 256:
            return b"\x00" + u8(identifier)
        if namespace < 256 and identifier < 65536:
            return b"\x01" + u8(namespace) + u16(identifier)
        return b"\x02" + u16(namespace) + u32(identifier)
    if isinstance(identifier, str):
        return b"\x03" + u16(namespace) + string(identifier)
    if isinstance(identifier, uuid.UUID):
        return b"\x04" + u16(namespace) + identifier.bytes_le
    return b"\x05" + u16(namespace) + bytestring(identifier)


def localized_text(text: str | None, locale: str | None = None) -> bytes:
    mask = (1 if locale is not None else 0) | (2 if text is not None else 0)
    return u8(mask) + (string(locale) if locale is not None else b"") + (string(text) if text is not None else b"")


def qualified_name(namespace: int, name: str) -> bytes:
    return u16(namespace) + string(name)


def extension_object(type_id: int | None, body: bytes | None = None) -> bytes:
    if type_id is None:
        return nodeid(NULL_NODE) + b"\x00"
    return nodeid(NodeId(0, type_id)) + b"\x01" + bytestring(body)


def request_header(token: NodeId, handle: int, timeout_ms: int) -> bytes:
    return nodeid(token) + struct.pack("<q", now_datetime()) + u32(handle) + u32(0) + string(None) + u32(timeout_ms) + extension_object(None)


def response_header(handle: int, result: int = 0) -> bytes:
    return struct.pack("<q", now_datetime()) + u32(handle) + u32(result) + b"\x00" + i32(-1) + extension_object(None)


def variant(type_id: int, value) -> bytes:
    """A scalar Variant of a type a value can be written as."""
    if type_id == 0:
        return b"\x00"
    if type_id == 12:
        return u8(12) + string(value)
    code = _SCALAR.get(type_id)
    if not code:
        raise OpcUaError("That type can't be written.", "bad-type")
    try:
        return u8(type_id) + struct.pack(code, value)
    except (struct.error, OverflowError):
        raise OpcUaError("The value doesn't fit the node's type.", "bad-value") from None


def datavalue(type_id: int, value, status: int | None = None) -> bytes:
    if status is not None and is_bad(status):
        return b"\x02" + u32(status)
    return b"\x01" + variant(type_id, value)


def application_description(uri: str, product: str, name: str, kind: int, urls=None) -> bytes:
    return string(uri) + string(product) + localized_text(name) + u32(kind) + string(None) + string(None) + array(urls, string)


def endpoint_description(url: str, mode: int, policy: str, tokens: list, server_uri: str = "urn:hannah:sim") -> bytes:
    """tokens: [(policyId, tokenType)]"""
    return (string(url) + application_description(server_uri, "urn:hannah", "HANNAH test server", 0, [url]) + bytestring(None) + u32(mode) + string(policy)
            + array(tokens, lambda token: string(token[0]) + u32(token[1]) + string(None) + string(None) + string(None)) + string(UATCP_PROFILE) + u8(0))


# --- decoding ---
class Reader:
    """Reads UA Binary. Anything cut short, too long or impossible raises OpcUaError("malformed"), never IndexError."""

    def __init__(self, data: bytes):
        self.data = bytes(data)
        self.pos = 0

    @property
    def left(self) -> int:
        return len(self.data) - self.pos

    def take(self, count: int) -> bytes:
        if count < 0 or count > self.left:
            raise OpcUaError("The server's answer was cut short or malformed.", "malformed")
        out = self.data[self.pos:self.pos + count]
        self.pos += count
        return out

    def unpack(self, code: str):
        return struct.unpack(code, self.take(struct.calcsize(code)))[0]

    def u8(self) -> int:
        return self.unpack("<B")

    def u16(self) -> int:
        return self.unpack("<H")

    def u32(self) -> int:
        return self.unpack("<I")

    def i32(self) -> int:
        return self.unpack("<i")

    def i64(self) -> int:
        return self.unpack("<q")

    def f64(self) -> float:
        return self.unpack("<d")

    def boolean(self) -> bool:
        return self.u8() != 0

    def bytestring(self):
        size = self.i32()
        if size == -1:
            return None
        if size < -1:
            raise OpcUaError("The server's answer has an impossible length.", "malformed")
        return self.take(size)

    def string(self):
        raw = self.bytestring()
        if raw is None:
            return None
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            raise OpcUaError("The server sent text that isn't UTF-8.", "malformed") from None

    def array(self, decode) -> list:
        count = self.i32()
        if count == -1:
            return []
        # Every element takes at least one byte, so a count beyond what is left is a lie.
        if count < -1 or count > self.left or count > MAX_ARRAY:
            raise OpcUaError("The server's answer has an impossible array length.", "malformed")
        return [decode() for _ in range(count)]

    def _node(self, kind: int) -> NodeId:
        if kind == 0:
            return NodeId(0, self.u8())
        if kind == 1:
            return NodeId(self.u8(), self.u16())
        if kind == 2:
            return NodeId(self.u16(), self.u32())
        if kind == 3:
            namespace = self.u16()
            return NodeId(namespace, self.string() or "")
        if kind == 4:
            namespace = self.u16()
            return NodeId(namespace, uuid.UUID(bytes_le=self.take(16)))
        if kind == 5:
            namespace = self.u16()
            return NodeId(namespace, self.bytestring() or b"")
        raise OpcUaError("The server sent an unknown NodeId encoding.", "malformed")

    def nodeid(self) -> NodeId:
        mask = self.u8()
        if mask & 0xC0:
            raise OpcUaError("The server sent an ExpandedNodeId where a NodeId belongs.", "malformed")
        return self._node(mask)

    def expanded_nodeid(self) -> dict:
        mask = self.u8()
        node = self._node(mask & 0x3F)
        out = {"node": node}
        if mask & 0x80:
            out["namespaceUri"] = self.string()
        if mask & 0x40:
            out["serverIndex"] = self.u32()
        return out

    def qualified_name(self) -> tuple:
        return self.u16(), self.string()

    def localized_text(self) -> dict:
        mask = self.u8()
        out = {}
        if mask & 1:
            out["locale"] = self.string()
        if mask & 2:
            out["text"] = self.string()
        return out

    def extension_object(self):
        type_id = self.nodeid()
        encoding = self.u8()
        if encoding == 0:
            return type_id, None
        if encoding in (1, 2):
            return type_id, self.bytestring()
        raise OpcUaError("The server sent an unknown ExtensionObject encoding.", "malformed")

    def diagnostic_info(self, depth: int = 0) -> dict:
        if depth > MAX_DEPTH:
            raise OpcUaError("The server's answer nests too deeply.", "malformed")
        mask = self.u8()
        out = {}
        for bit, name in ((0x01, "symbolicId"), (0x02, "namespaceUri"), (0x08, "locale"), (0x04, "localizedText")):
            if mask & bit:
                out[name] = self.i32()
        if mask & 0x10:
            out["additionalInfo"] = self.string()
        if mask & 0x20:
            out["innerStatus"] = self.u32()
        if mask & 0x40:
            out["inner"] = self.diagnostic_info(depth + 1)
        return out

    def _scalar(self, type_id: int, depth: int):
        if type_id in _SCALAR:
            return self.unpack(_SCALAR[type_id])
        if type_id in (12, 16):
            return self.string()
        if type_id == 14:
            return uuid.UUID(bytes_le=self.take(16))
        if type_id == 15:
            return self.bytestring()
        if type_id == 17:
            return self.nodeid()
        if type_id == 18:
            return self.expanded_nodeid()
        if type_id == 20:
            return self.qualified_name()
        if type_id == 21:
            return self.localized_text()
        if type_id == 22:
            return self.extension_object()
        if type_id == 23:
            return self.datavalue(depth + 1)
        if type_id == 24:
            return self.variant(depth + 1)
        if type_id == 25:
            return self.diagnostic_info(depth + 1)
        raise OpcUaError(f"The server sent an unknown value type ({type_id}).", "malformed")

    def variant(self, depth: int = 0) -> tuple:
        """(type id, value). An array is a list."""
        if depth > MAX_DEPTH:
            raise OpcUaError("The server's answer nests too deeply.", "malformed")
        mask = self.u8()
        type_id = mask & 0x3F
        if type_id == 0:
            return 0, None
        if mask & 0x80:
            value = self.array(lambda: self._scalar(type_id, depth))
            if mask & 0x40:
                self.array(self.i32)
            return type_id, value
        if mask & 0x40:
            raise OpcUaError("The server sent dimensions for a value that isn't an array.", "malformed")
        return type_id, self._scalar(type_id, depth)

    def datavalue(self, depth: int = 0) -> dict:
        if depth > MAX_DEPTH:
            raise OpcUaError("The server's answer nests too deeply.", "malformed")
        mask = self.u8()
        out = {"type": 0, "value": None, "status": 0}
        if mask & 0x01:
            out["type"], out["value"] = self.variant(depth + 1)
        if mask & 0x02:
            out["status"] = self.u32()
        if mask & 0x04:
            out["sourceTime"] = self.i64()
        if mask & 0x10:
            self.u16()
        if mask & 0x08:
            out["serverTime"] = self.i64()
        if mask & 0x20:
            self.u16()
        return out

    def response_header(self) -> dict:
        header = {"time": self.i64(), "handle": self.u32(), "result": self.u32()}
        self.diagnostic_info()
        self.array(self.string)
        self.extension_object()
        return header

    def request_header(self) -> dict:
        header = {"token": self.nodeid(), "time": self.i64(), "handle": self.u32()}
        self.u32()
        self.string()
        header["timeoutHint"] = self.u32()
        self.extension_object()
        return header

    def application_description(self) -> dict:
        return {"uri": self.string(), "product": self.string(), "name": self.localized_text(), "type": self.u32(), "gateway": self.string(), "discoveryProfile": self.string(), "urls": self.array(self.string)}

    def endpoint(self) -> dict:
        out = {"url": self.string(), "server": self.application_description(), "certificate": self.bytestring(), "mode": self.u32(), "policy": self.string()}
        out["tokens"] = self.array(lambda: {"policyId": self.string(), "type": self.u32(), "issuedType": self.string(), "issuer": self.string(), "policy": self.string()})
        out["transport"] = self.string()
        out["level"] = self.u8()
        return out


def choose_endpoint(endpoints: list) -> tuple:
    """The None/None endpoint with anonymous sign-in, or a typed refusal. Never a weaker choice than the server allows."""
    plain = [item for item in endpoints if item["mode"] == 1 and item["policy"] == NONE_POLICY and item["transport"] in (None, "", UATCP_PROFILE)]
    if not plain:
        secured = sorted({(item["policy"] or "").rsplit("#", 1)[-1] for item in endpoints if item["mode"] in (2, 3)})
        raise OpcUaError("This server accepts only signed or encrypted connections" + (f" ({', '.join(secured)})" if secured else "")
                         + ". HANNAH's OPC UA client implements SecurityPolicy None only and won't connect with less protection than the server asks for.", "security-required")
    for item in plain:
        for token in item["tokens"]:
            if token["type"] == 0:
                return item, token["policyId"]
    raise OpcUaError("This server doesn't allow anonymous sign-in on its unencrypted endpoint. HANNAH's OPC UA client signs in anonymously only.", "auth-required")


class OpcUaClient:
    """One secure channel with one session. Thread-safe: one request at a time."""

    def __init__(self, host: str, port: int = 4840, path: str = "", timeout: float = 5.0, max_message: int = MAX_MESSAGE, max_chunks: int = MAX_CHUNKS, session_timeout_ms: int = 60_000):
        self.host, self.port, self.timeout = str(host), int(port), float(timeout)
        path = str(path or "")
        if path and not path.startswith("/"):
            path = "/" + path
        if any(ord(char) < 33 or ord(char) > 126 for char in path) or len(path) > 200:
            raise OpcUaError("The endpoint path has characters that can't be used.", "bad-address")
        host_part = f"[{self.host}]" if ":" in self.host else self.host
        self.endpoint_url = f"opc.tcp://{host_part}:{self.port}{path}"
        self.max_message, self.max_chunks = int(max_message), int(max_chunks)
        self.session_timeout_ms = int(session_timeout_ms)
        self._socket = None
        self._lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self._buffer = b""
        self._channel = 0
        self._token = 0
        self._sequence = 0
        self._request = 0
        self._handle = 0
        self._server_sequence = None
        self._send_limit = MIN_BUFFER
        self._server_max_message = 0
        self._auth = NULL_NODE
        self._channel_expires = 0.0
        self.session = False

    @property
    def connected(self) -> bool:
        return self._socket is not None and self.session

    def renewal_due(self) -> bool:
        """The secure channel's token is past three quarters of its life: reconnect before the server drops it."""
        return self._socket is not None and time.monotonic() >= self._channel_expires

    # --- connection ---
    def connect(self) -> None:
        try:
            local = is_local(self.host)
        except PolicyError as error:
            raise OpcUaError(str(error), "unreachable") from None
        if not local:
            raise OpcUaError(f"HANNAH's OPC UA client has no encryption (SecurityPolicy None only), so it must stay on the local network. {self.host} is not on it.", "insecure")
        with self._lock:
            self._reset()
            deadline = time.monotonic() + self.timeout
            try:
                self._socket = socket.create_connection((self.host, self.port), timeout=self.timeout)
            except socket.timeout:
                raise OpcUaError(f"No answer from {self.host}:{self.port}.", "timeout") from None
            except OSError as error:
                raise OpcUaError(f"Can't reach an OPC UA server at {self.host}:{self.port} ({type(error).__name__}).", "unreachable") from None
            try:
                self._hello(deadline)
                self._open(deadline)
                endpoints = self._endpoints(deadline)
                _endpoint, policy_id = choose_endpoint(endpoints)
                self._create(deadline)
                self._activate(policy_id, deadline)
            except OpcUaError:
                self._drop()
                raise
            self.session = True

    def close(self) -> None:
        with self._lock:
            if not self._socket:
                return
            deadline = time.monotonic() + min(self.timeout, 2.0)
            try:
                if self.session:
                    self.session = False
                    self._service(CLOSE_SESSION_REQ, CLOSE_SESSION_RES, boolean(True), deadline)
            except OpcUaError:
                pass
            try:
                if self._socket:
                    self._send(b"CLO", self._symmetric(), CLOSE_CHANNEL_REQ, request_header(NULL_NODE, self._next_handle(), 1000), deadline)
            except OpcUaError:
                pass
            self._drop()

    def _abandon(self) -> None:
        """An answer that didn't decode: the stream can't be trusted, so the connection goes."""
        with self._lock:
            self._drop()

    def _drop(self) -> None:
        if self._socket:
            try:
                self._socket.close()
            except OSError:
                pass
        self._socket = None
        self.session = False

    # --- transport ---
    def _recv_exact(self, count: int, deadline: float) -> bytes:
        # The deadline bounds the whole answer, not each read: a server that sends one byte at a time can't hold the hub.
        while len(self._buffer) < count:
            left = deadline - time.monotonic()
            if left <= 0:
                raise OpcUaError("The server didn't answer in time.", "timeout")
            try:
                self._socket.settimeout(left)
                chunk = self._socket.recv(max(count - len(self._buffer), 4096))
            except socket.timeout:
                raise OpcUaError("The server didn't answer in time.", "timeout") from None
            except OSError:
                raise OpcUaError("The connection to the server dropped.", "disconnected") from None
            if not chunk:
                raise OpcUaError("The server closed the connection.", "disconnected")
            self._buffer += chunk
        out, self._buffer = self._buffer[:count], self._buffer[count:]
        return out

    def _send_raw(self, data: bytes, deadline: float) -> None:
        left = deadline - time.monotonic()
        if left <= 0:
            raise OpcUaError("The server didn't answer in time.", "timeout")
        try:
            self._socket.settimeout(left)
            self._socket.sendall(data)
        except socket.timeout:
            raise OpcUaError("The server didn't take the request in time.", "timeout") from None
        except OSError:
            raise OpcUaError("The connection to the server dropped.", "disconnected") from None

    def _chunk(self, deadline: float) -> tuple:
        """One chunk: (message type, chunk type, body after the 8-byte header)."""
        header = self._recv_exact(8, deadline)
        kind, chunk, size = header[:3], header[3:4], struct.unpack("<I", header[4:])[0]
        if kind not in (b"ACK", b"ERR", b"OPN", b"MSG", b"CLO"):
            raise OpcUaError("The answer wasn't OPC UA.", "protocol")
        if chunk not in (b"F", b"C", b"A"):
            raise OpcUaError("The answer had an unknown chunk type.", "protocol")
        if size < 8 or size > RECEIVE_BUFFER:
            # Refused before reading: the size is the server's claim, not memory the hub owes it.
            raise OpcUaError(f"The server sent a chunk of {size} bytes; the limit agreed in Hello is {RECEIVE_BUFFER}.", "too-large")
        body = self._recv_exact(size - 8, deadline)
        if kind == b"ERR":
            reader = Reader(body)
            code = reader.u32()
            reason = reader.string() or ""
            raise OpcUaError(f"The server refused the connection: {status_name(code)}{' (' + reason[:120] + ')' if reason else ''}.",
                             "security-required" if code & 0xFFFF0000 in (0x80550000, 0x80860000) else "server-error", code)
        return kind, chunk, body

    def _hello(self, deadline: float) -> None:
        body = u32(PROTOCOL_VERSION) + u32(RECEIVE_BUFFER) + u32(RECEIVE_BUFFER) + u32(self.max_message) + u32(self.max_chunks) + string(self.endpoint_url)
        self._send_raw(b"HELF" + u32(len(body) + 8) + body, deadline)
        kind, chunk, answer = self._chunk(deadline)
        if kind != b"ACK" or chunk != b"F":
            raise OpcUaError("The server didn't acknowledge Hello.", "protocol")
        reader = Reader(answer)
        _version, receive, send, max_message, _max_chunks = (reader.u32() for _ in range(5))
        if receive < MIN_BUFFER or send < MIN_BUFFER:
            raise OpcUaError("The server's buffer sizes are below the minimum of 8192 bytes.", "protocol")
        if send > RECEIVE_BUFFER:
            raise OpcUaError("The server wants to send chunks larger than the hub accepts.", "protocol")
        self._send_limit = receive
        self._server_max_message = max_message

    def _next_handle(self) -> int:
        self._handle = self._handle % 0xFFFFFFFE + 1
        return self._handle

    def _symmetric(self) -> bytes:
        return u32(self._channel) + u32(self._token)

    def _send(self, kind: bytes, security: bytes, type_id: int, body: bytes, deadline: float) -> int:
        self._sequence = self._sequence % 0xFFFFFBFF + 1
        self._request = self._request % 0xFFFFFFFE + 1
        payload = security + u32(self._sequence) + u32(self._request) + nodeid(NodeId(0, type_id)) + body
        size = len(payload) + 8
        if size > self._send_limit or (self._server_max_message and size > self._server_max_message):
            raise OpcUaError("The request is larger than the server accepts in one chunk.", "too-large")
        self._send_raw(kind + b"F" + u32(size) + payload, deadline)
        return self._request

    def _receive(self, kind: bytes, request_id: int, deadline: float) -> Reader:
        parts, total, chunks = [], 0, 0
        while True:
            got, chunk, body = self._chunk(deadline)
            chunks += 1
            if got != kind:
                raise OpcUaError(f"The server answered {got.decode()} to {kind.decode()}.", "protocol")
            reader = Reader(body)
            channel = reader.u32()
            if kind == b"OPN":
                policy = reader.string()
                reader.bytestring()
                reader.bytestring()
                if policy != NONE_POLICY:
                    raise OpcUaError("The server answered with a security policy that wasn't asked for.", "security-required")
            else:
                if channel != self._channel:
                    raise OpcUaError("The answer belongs to another secure channel.", "protocol")
                if reader.u32() != self._token:
                    raise OpcUaError("The answer uses another security token.", "protocol")
            sequence, answer_id = reader.u32(), reader.u32()
            if self._server_sequence is not None and sequence != self._server_sequence + 1 and not (self._server_sequence > 0xFFFFFBFF and sequence < 1024):
                raise OpcUaError("The server's sequence numbers skipped.", "protocol")
            self._server_sequence = sequence
            if answer_id != request_id:
                raise OpcUaError("The server answered a different request.", "protocol")
            rest = reader.take(reader.left)
            if chunk == b"A":
                abort = Reader(rest)
                code = abort.u32()
                raise OpcUaError(f"The server abandoned its answer: {status_name(code)}.", "server-error", code)
            if kind == b"OPN" and chunk == b"C":
                raise OpcUaError("The server split an OpenSecureChannel answer.", "protocol")
            total += len(rest)
            if total > self.max_message or chunks > self.max_chunks:
                raise OpcUaError(f"The server's answer is larger than the {self.max_message} bytes / {self.max_chunks} chunks the hub accepts.", "too-large")
            parts.append(rest)
            if chunk == b"F":
                if kind == b"OPN":
                    self._channel = channel
                return Reader(b"".join(parts))

    def _expect(self, reader: Reader, type_id: int, handle: int) -> dict:
        got = reader.nodeid()
        if got == NodeId(0, SERVICE_FAULT):
            header = reader.response_header()
            raise OpcUaError(f"The server refused the request: {status_name(header['result'])}.", "bad-status", header["result"])
        if got != NodeId(0, type_id):
            raise OpcUaError(f"The server answered with {got} instead of i={type_id}.", "protocol")
        header = reader.response_header()
        if header["handle"] != handle:
            raise OpcUaError("The server answered a different request.", "protocol")
        if is_bad(header["result"]):
            raise OpcUaError(f"The server refused the request: {status_name(header['result'])}.", "bad-status", header["result"])
        return header

    def _service(self, request_type: int, response_type: int, body: bytes, deadline: float) -> Reader:
        handle = self._next_handle()
        timeout_ms = max(1, int((deadline - time.monotonic()) * 1000))
        request_id = self._send(b"MSG", self._symmetric(), request_type, request_header(self._auth, handle, timeout_ms) + body, deadline)
        reader = self._receive(b"MSG", request_id, deadline)
        self._expect(reader, response_type, handle)
        return reader

    def _open(self, deadline: float) -> None:
        security = u32(0) + string(NONE_POLICY) + bytestring(None) + bytestring(None)
        handle = self._next_handle()
        body = request_header(NULL_NODE, handle, int(self.timeout * 1000)) + u32(PROTOCOL_VERSION) + u32(0) + u32(1) + bytestring(b"") + u32(3_600_000)
        request_id = self._send(b"OPN", security, OPEN_REQ, body, deadline)
        reader = self._receive(b"OPN", request_id, deadline)
        self._expect(reader, OPEN_RES, handle)
        reader.u32()
        channel, token, _created, lifetime = reader.u32(), reader.u32(), reader.i64(), reader.u32()
        reader.bytestring()
        if channel != self._channel:
            raise OpcUaError("The server's channel id doesn't match its token.", "protocol")
        self._token = token
        self._channel_expires = time.monotonic() + max(lifetime, 10_000) * 0.75 / 1000

    def _endpoints(self, deadline: float) -> list:
        reader = self._service(ENDPOINTS_REQ, ENDPOINTS_RES, string(self.endpoint_url) + array([], string) + array([], string), deadline)
        return reader.array(reader.endpoint)

    def _create(self, deadline: float) -> None:
        client = application_description("urn:hannah:hub", "urn:hannah", "HANNAH hub", 1)
        body = client + string(None) + string(self.endpoint_url) + string("hannah-hub") + bytestring(os.urandom(32)) + bytestring(None) + f64(float(self.session_timeout_ms)) + u32(self.max_message)
        reader = self._service(CREATE_REQ, CREATE_RES, body, deadline)
        reader.nodeid()
        self._auth = reader.nodeid()

    def _activate(self, policy_id, deadline: float) -> None:
        signature = string(None) + bytestring(None)
        body = signature + array(None, bytestring) + array(["en"], string) + extension_object(ANONYMOUS_TOKEN, string(policy_id)) + signature
        reader = self._service(ACTIVATE_REQ, ACTIVATE_RES, body, deadline)
        reader.bytestring()
        for code in reader.array(reader.u32):
            if is_bad(code):
                raise OpcUaError(f"The server refused the session: {status_name(code)}.", "auth-required", code)

    def _call(self, request_type: int, response_type: int, body: bytes) -> Reader:
        with self._lock:
            if not self._socket or not self.session:
                raise OpcUaError("Not connected to the server.", "disconnected")
            try:
                return self._service(request_type, response_type, body, time.monotonic() + self.timeout)
            except OpcUaError as error:
                if error.reason != "bad-status":
                    self._drop()  # a timeout or a broken answer leaves the stream unusable
                raise

    # --- services ---
    def read(self, nodes: list) -> list:
        """The Value of each node: [{"type", "value", "status"}] in the same order."""
        nodes = [NodeId.parse(node) for node in nodes]
        if not nodes or len(nodes) > 1000:
            raise OpcUaError("Read 1 to 1000 nodes at a time.", "bad-request")
        body = f64(0.0) + u32(3) + array(nodes, lambda node: nodeid(node) + u32(VALUE) + string(None) + qualified_name(0, None))
        reader = self._call(READ_REQ, READ_RES, body)
        try:
            results = reader.array(reader.datavalue)
        except OpcUaError:
            self._abandon()
            raise
        if len(results) != len(nodes):
            self._abandon()
            raise OpcUaError("The server answered for a different number of nodes.", "malformed")
        return results

    def write(self, node, type_name: str, value) -> None:
        if type_name not in TYPES:
            raise OpcUaError(f"{type_name!r} isn't a type a value can be written as. Use one of: {', '.join(TYPES)}.", "bad-type")
        payload = nodeid(NodeId.parse(node)) + u32(VALUE) + string(None) + datavalue(TYPES[type_name], value)
        reader = self._call(WRITE_REQ, WRITE_RES, array([payload], lambda item: item))
        try:
            results = reader.array(reader.u32)
        except OpcUaError:
            self._abandon()
            raise
        if len(results) != 1:
            self._abandon()
            raise OpcUaError("The server answered for a different number of nodes.", "malformed")
        if is_bad(results[0]):
            raise OpcUaError(f"The server refused the write: {status_name(results[0])}.", "refused", results[0])

    def browse(self, node="i=85") -> list:
        """The node's forward hierarchical references: [{"node", "name", "displayName", "nodeClass"}], at most 1000."""
        view = nodeid(NULL_NODE) + struct.pack("<q", 0) + u32(0)
        description = nodeid(NodeId.parse(node)) + u32(0) + nodeid(NodeId(0, 33)) + boolean(True) + u32(0) + u32(63)
        reader = self._call(BROWSE_REQ, BROWSE_RES, view + u32(1000) + array([description], lambda item: item))
        try:
            results = reader.array(lambda: (reader.u32(), reader.bytestring(), reader.array(lambda: {
                "referenceType": reader.nodeid(), "forward": reader.boolean(), "node": reader.expanded_nodeid()["node"], "name": reader.qualified_name()[1],
                "displayName": reader.localized_text().get("text"), "nodeClass": reader.u32(), "typeDefinition": reader.expanded_nodeid()["node"]})))
        except OpcUaError:
            self._abandon()
            raise
        if len(results) != 1:
            self._abandon()
            raise OpcUaError("The server answered for a different number of nodes.", "malformed")
        code, _more, references = results[0]
        if is_bad(code):
            raise OpcUaError(f"The server refused to browse {node}: {status_name(code)}.", "refused", code)
        return references
