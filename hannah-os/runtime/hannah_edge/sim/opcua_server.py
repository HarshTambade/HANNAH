"""A small OPC UA server (opc.tcp, UA Binary, SecurityPolicy None) for tests and simulation.

Not a product, not a model of any product, and not a conformance test: it
answers the services HANNAH's client uses (GetEndpoints, CreateSession,
ActivateSession, Read, Write, Browse, CloseSession) the way the standard says
and nothing more. Because it shares the client's encoder, a test against it
proves the client follows its own reading of the standard; interoperability
with a real server is a separate check.

Variables live in `nodes`: {NodeId: {"type": built-in type id, "value": …,
"writable": bool, "name": str}}. `fault` makes the next answers misbehave for
tests: "secure-only" (offer only Sign/SignAndEncrypt endpoints), "no-anonymous",
"truncate", "garbage", "silent", "huge-chunk", "trickle", "service-fault",
"wrong-count", "err".
"""
from __future__ import annotations

import socket
import struct
import threading
import time

from .. import opcua as ua
from ..opcua import NodeId, OpcUaError, Reader

OBJECTS = NodeId(0, 85)


class OpcUaServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, path: str = "/hannah", chunk_size: int = 65536):
        self.nodes: dict = {}
        self.children: dict = {}
        self.fault = None
        self.requests: list = []
        self.chunk_size = int(chunk_size)
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind((host, port))
        self._server.listen(8)
        self.host, self.port = self._server.getsockname()[:2]
        self.path = path
        self.url = f"opc.tcp://{self.host}:{self.port}{path}"
        self._running = True
        self._connections: list = []
        self._lock = threading.Lock()
        self._channels = 0
        self.sessions_closed = 0
        threading.Thread(target=self._accept, name="sim-opcua", daemon=True).start()

    def add(self, node, type_id: int, value, writable: bool = False, name: str = "", parent: NodeId = OBJECTS) -> NodeId:
        node = NodeId.parse(node)
        self.nodes[node] = {"type": type_id, "value": value, "writable": writable, "name": name or str(node[1])}
        self.children.setdefault(parent, []).append(node)
        return node

    # --- sockets ---
    def _accept(self) -> None:
        while self._running:
            try:
                connection, _ = self._server.accept()
            except OSError:
                return
            self._connections.append(connection)
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    @staticmethod
    def _exact(connection, count: int) -> bytes:
        out = b""
        while len(out) < count:
            chunk = connection.recv(count - len(out))
            if not chunk:
                raise OSError("closed")
            out += chunk
        return out

    def _serve(self, connection) -> None:
        state = {"channel": 0, "token": 0, "sequence": 0, "session": None, "activated": False}
        try:
            while self._running:
                header = self._exact(connection, 8)
                kind, size = header[:3], struct.unpack("<I", header[4:])[0]
                body = self._exact(connection, size - 8)
                if kind == b"HEL":
                    self.requests.append("Hello")
                    if self.fault == "err":
                        connection.sendall(self._err(0x80550000, "no thanks"))
                        return
                    ack = ua.u32(0) + ua.u32(65536) + ua.u32(65536) + ua.u32(0) + ua.u32(0)
                    connection.sendall(b"ACKF" + ua.u32(len(ack) + 8) + ack)
                elif kind == b"OPN":
                    self._open(connection, body, state)
                elif kind == b"MSG":
                    self._message(connection, body, state)
                elif kind == b"CLO":
                    self.requests.append("CloseSecureChannel")
                    return
        except (OSError, OpcUaError, struct.error):
            pass
        finally:
            try:
                connection.close()
            except OSError:
                pass

    @staticmethod
    def _err(code: int, reason: str) -> bytes:
        body = ua.u32(code) + ua.string(reason)
        return b"ERRF" + ua.u32(len(body) + 8) + body

    def _open(self, connection, body: bytes, state: dict) -> None:
        reader = Reader(body)
        reader.u32()
        policy = reader.string()
        reader.bytestring()
        reader.bytestring()
        _sequence, request_id = reader.u32(), reader.u32()
        reader.nodeid()
        header = reader.request_header()
        self.requests.append("OpenSecureChannel")
        if policy != ua.NONE_POLICY:
            connection.sendall(self._err(0x80550000, "policy"))
            return
        with self._lock:
            self._channels += 1
            state["channel"], state["token"] = self._channels, 1
        answer = (ua.nodeid(NodeId(0, ua.OPEN_RES)) + ua.response_header(header["handle"]) + ua.u32(0)
                  + ua.u32(state["channel"]) + ua.u32(state["token"]) + struct.pack("<q", ua.now_datetime()) + ua.u32(3_600_000) + ua.bytestring(b""))
        state["sequence"] += 1
        payload = ua.u32(state["channel"]) + ua.string(ua.NONE_POLICY) + ua.bytestring(None) + ua.bytestring(None) + ua.u32(state["sequence"]) + ua.u32(request_id) + answer
        connection.sendall(b"OPNF" + ua.u32(len(payload) + 8) + payload)

    def _message(self, connection, body: bytes, state: dict) -> None:
        reader = Reader(body)
        channel, token = reader.u32(), reader.u32()
        _sequence, request_id = reader.u32(), reader.u32()
        type_id = reader.nodeid()[1]
        header = reader.request_header()
        if channel != state["channel"] or token != state["token"]:
            connection.sendall(self._err(0x80220000, "channel"))
            return
        handler = {ua.ENDPOINTS_REQ: self._endpoints, ua.CREATE_REQ: self._create, ua.ACTIVATE_REQ: self._activate, ua.READ_REQ: self._read,
                   ua.WRITE_REQ: self._write, ua.BROWSE_REQ: self._browse, ua.CLOSE_SESSION_REQ: self._close_session}.get(type_id)
        if handler is None:
            answer = ua.nodeid(NodeId(0, ua.SERVICE_FAULT)) + ua.response_header(header["handle"], 0x800B0000)
        elif type_id not in (ua.ENDPOINTS_REQ, ua.CREATE_REQ, ua.ACTIVATE_REQ) and not (state["activated"] and header["token"] == state["session"]):
            answer = ua.nodeid(NodeId(0, ua.SERVICE_FAULT)) + ua.response_header(header["handle"], 0x80270000 if state["session"] else 0x80250000)
        else:
            answer = handler(reader, header, state)
        self._reply(connection, state, request_id, answer)

    def _reply(self, connection, state: dict, request_id: int, answer: bytes) -> None:
        fault = self.fault
        if fault == "silent":
            return
        if fault == "garbage":
            connection.sendall(b"XYZF" + ua.u32(12) + b"\x00" * 4)
            return
        if fault == "huge-chunk":
            connection.sendall(b"MSGF" + ua.u32(50_000_000))
            return
        if fault == "truncate":
            answer = answer[:max(4, len(answer) // 2)]
        pieces = [answer[index:index + self.chunk_size] for index in range(0, len(answer), self.chunk_size)] or [b""]
        out = b""
        for index, piece in enumerate(pieces):
            state["sequence"] += 1
            payload = ua.u32(state["channel"]) + ua.u32(state["token"]) + ua.u32(state["sequence"]) + ua.u32(request_id) + piece
            out += b"MSG" + (b"F" if index == len(pieces) - 1 else b"C") + ua.u32(len(payload) + 8) + payload
        if fault == "trickle":
            for byte in out:
                connection.sendall(bytes((byte,)))
                time.sleep(0.05)
            return
        connection.sendall(out)

    # --- services ---
    def _endpoints(self, reader: Reader, header: dict, state: dict) -> bytes:
        self.requests.append("GetEndpoints")
        if self.fault == "secure-only":
            endpoints = [ua.endpoint_description(self.url, 2, "http://opcfoundation.org/UA/SecurityPolicy#Basic256Sha256", [("anon", 0)]),
                         ua.endpoint_description(self.url, 3, "http://opcfoundation.org/UA/SecurityPolicy#Basic256Sha256", [("anon", 0)])]
        elif self.fault == "no-anonymous":
            endpoints = [ua.endpoint_description(self.url, 1, ua.NONE_POLICY, [("user", 1)])]
        else:
            endpoints = [ua.endpoint_description(self.url, 3, "http://opcfoundation.org/UA/SecurityPolicy#Basic256Sha256", [("anon", 0)]),
                         ua.endpoint_description(self.url, 1, ua.NONE_POLICY, [("user", 1), ("anonymous", 0)])]
        return ua.nodeid(NodeId(0, ua.ENDPOINTS_RES)) + ua.response_header(header["handle"]) + ua.array(endpoints, lambda item: item)

    def _create(self, reader: Reader, header: dict, state: dict) -> bytes:
        self.requests.append("CreateSession")
        with self._lock:
            self._channels += 1
            state["session"] = NodeId(1, f"token-{self._channels}")
        state["activated"] = False
        return (ua.nodeid(NodeId(0, ua.CREATE_RES)) + ua.response_header(header["handle"]) + ua.nodeid(NodeId(1, self._channels)) + ua.nodeid(state["session"])
                + ua.f64(60000.0) + ua.bytestring(b"n" * 32) + ua.bytestring(None) + ua.array([], lambda item: item) + ua.array([], lambda item: item)
                + ua.string(None) + ua.bytestring(None) + ua.u32(0))

    def _activate(self, reader: Reader, header: dict, state: dict) -> bytes:
        self.requests.append("ActivateSession")
        reader.string()
        reader.bytestring()
        reader.array(lambda: (reader.bytestring(), reader.bytestring()))
        reader.array(reader.string)
        token_type, token_body = reader.extension_object()
        if header["token"] != state["session"] or token_type != NodeId(0, ua.ANONYMOUS_TOKEN) or Reader(token_body or b"").string() != "anonymous":
            return ua.nodeid(NodeId(0, ua.SERVICE_FAULT)) + ua.response_header(header["handle"], 0x80210000)
        state["activated"] = True
        return ua.nodeid(NodeId(0, ua.ACTIVATE_RES)) + ua.response_header(header["handle"]) + ua.bytestring(b"m" * 32) + ua.array([], ua.u32) + ua.array([], ua.u32)

    def _read(self, reader: Reader, header: dict, state: dict) -> bytes:
        reader.f64()
        reader.u32()
        wanted = reader.array(lambda: (reader.nodeid(), reader.u32(), reader.string(), reader.qualified_name()))
        self.requests.append(("Read", [str(node) for node, *_ in wanted]))
        if self.fault == "service-fault":
            return ua.nodeid(NodeId(0, ua.SERVICE_FAULT)) + ua.response_header(header["handle"], 0x80020000)
        results = []
        for node, attribute, _range, _encoding in wanted:
            item = self.nodes.get(node)
            if attribute != ua.VALUE:
                results.append(ua.datavalue(0, None, 0x80350000))
            elif not item:
                results.append(ua.datavalue(0, None, 0x80340000))
            else:
                results.append(ua.datavalue(item["type"], item["value"]))
        if self.fault == "wrong-count":
            results = results[:-1]
        return ua.nodeid(NodeId(0, ua.READ_RES)) + ua.response_header(header["handle"]) + ua.array(results, lambda item: item) + ua.array([], ua.u32)

    def _write(self, reader: Reader, header: dict, state: dict) -> bytes:
        def one():
            node, attribute, _range = reader.nodeid(), reader.u32(), reader.string()
            return node, attribute, reader.datavalue()
        results = []
        for node, attribute, value in reader.array(one):
            self.requests.append(("Write", str(node), value["type"], value["value"]))
            item = self.nodes.get(node)
            if not item:
                results.append(0x80340000)
            elif attribute != ua.VALUE:
                results.append(0x80350000)
            elif not item["writable"]:
                results.append(0x803B0000)
            elif value["type"] != item["type"]:
                results.append(0x80740000)
            else:
                item["value"] = value["value"]
                results.append(0)
        return ua.nodeid(NodeId(0, ua.WRITE_RES)) + ua.response_header(header["handle"]) + ua.array(results, ua.u32) + ua.array([], ua.u32)

    def _browse(self, reader: Reader, header: dict, state: dict) -> bytes:
        reader.nodeid()
        reader.i64()
        reader.u32()
        reader.u32()
        wanted = reader.array(lambda: (reader.nodeid(), reader.u32(), reader.nodeid(), reader.boolean(), reader.u32(), reader.u32()))
        self.requests.append("Browse")
        results = []
        for node, *_ in wanted:
            if node not in self.children and node not in self.nodes:
                results.append(ua.u32(0x80340000) + ua.bytestring(None) + ua.array([], lambda item: item))
                continue
            references = []
            for child in self.children.get(node, []):
                name = self.nodes[child]["name"]
                references.append(ua.nodeid(NodeId(0, 47)) + ua.boolean(True) + ua.nodeid(child) + ua.qualified_name(child[0], name)
                                  + ua.localized_text(name) + ua.u32(2) + ua.nodeid(NodeId(0, 63)))
            results.append(ua.u32(0) + ua.bytestring(None) + ua.array(references, lambda item: item))
        return ua.nodeid(NodeId(0, ua.BROWSE_RES)) + ua.response_header(header["handle"]) + ua.array(results, lambda item: item) + ua.array([], ua.u32)

    def _close_session(self, reader: Reader, header: dict, state: dict) -> bytes:
        self.requests.append("CloseSession")
        self.sessions_closed += 1
        state["session"], state["activated"] = None, False
        return ua.nodeid(NodeId(0, ua.CLOSE_SESSION_RES)) + ua.response_header(header["handle"])

    def close(self) -> None:
        self._running = False
        try:
            self._server.close()
        except OSError:
            pass
        for connection in self._connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
