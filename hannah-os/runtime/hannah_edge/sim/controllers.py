"""Fake Matter and Z-Wave controllers for tests: a small WebSocket server and two JSON APIs on it.

FakeMatterServer answers like python-matter-server's WebSocket API and
FakeZWaveServer like zwave-js-server's, as far as HANNAH uses them, from their
published documentation. They are not those programs, have no radio, and
prove nothing about a real device or controller: anything verified against
them still needs hardware validation.

`fault` makes the server misbehave for tests: "bad-accept", "masked",
"binary", "not-json", "fragmented", "ping", "close", "silent", "huge" (a frame
claiming 1 GiB), "trickle".
"""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
import time

from ..websocket import GUID, frame

BINARY, CLOSE, PING, PONG, TEXT = 0x2, 0x8, 0x9, 0xA, 0x1


class WebSocketServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        self.fault = None
        self.received: list = []
        self.pongs: list = []
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind((host, port))
        self._server.listen(8)
        self.host, self.port = self._server.getsockname()[:2]
        self._running = True
        self._connections: list = []
        self._lock = threading.Lock()
        threading.Thread(target=self._accept, name="sim-ws", daemon=True).start()

    # --- sockets ---
    def _accept(self) -> None:
        while self._running:
            try:
                connection, _ = self._server.accept()
            except OSError:
                return
            self._connections.append(connection)
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection) -> None:
        reader = {"buffer": b""}
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = connection.recv(4096)
                if not chunk:
                    return
                head += chunk
            head, reader["buffer"] = head.split(b"\r\n\r\n", 1)
            headers = {}
            for line in head.decode("latin-1").split("\r\n")[1:]:
                name, _, value = line.partition(":")
                headers[name.strip().lower()] = value.strip()
            accept = base64.b64encode(hashlib.sha1((headers.get("sec-websocket-key", "") + GUID).encode()).digest()).decode()
            if self.fault == "bad-accept":
                accept = base64.b64encode(b"x" * 20).decode()
            connection.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode())
            self.on_open(lambda message: self.send(connection, message))
            while self._running:
                opcode, payload, masked = self._frame(connection, reader)
                if not masked:
                    connection.sendall(frame(CLOSE, struct.pack(">H", 1002), mask=False))
                    return
                if opcode == CLOSE:
                    connection.sendall(frame(CLOSE, payload[:2], mask=False))
                    return
                if opcode == PONG:
                    self.pongs.append(payload)
                    continue
                if opcode == PING:
                    connection.sendall(frame(PONG, payload, mask=False))
                    continue
                message = json.loads(payload.decode())
                self.received.append(message)
                self.on_message(message, lambda answer: self.send(connection, answer))
        except (OSError, ValueError, struct.error):
            pass
        finally:
            try:
                connection.close()
            except OSError:
                pass

    @staticmethod
    def _exact(connection, reader: dict, count: int) -> bytes:
        while len(reader["buffer"]) < count:
            chunk = connection.recv(65536)
            if not chunk:
                raise OSError("closed")
            reader["buffer"] += chunk
        out, reader["buffer"] = reader["buffer"][:count], reader["buffer"][count:]
        return out

    def _frame(self, connection, reader: dict):
        first, second = self._exact(connection, reader, 2)
        size = second & 0x7F
        if size == 126:
            size = struct.unpack(">H", self._exact(connection, reader, 2))[0]
        elif size == 127:
            size = struct.unpack(">Q", self._exact(connection, reader, 8))[0]
        key = self._exact(connection, reader, 4) if second & 0x80 else b""
        payload = self._exact(connection, reader, size)
        if key:
            payload = bytes(byte ^ key[index % 4] for index, byte in enumerate(payload))
        return first & 0x0F, payload, bool(key)

    def send(self, connection, message) -> None:
        """Send one message the way `fault` says."""
        raw = json.dumps(message).encode() if not isinstance(message, bytes) else message
        fault = self.fault
        with self._lock:
            if fault == "silent":
                return
            if fault == "masked":
                connection.sendall(frame(TEXT, raw, mask=True))
            elif fault == "binary":
                connection.sendall(frame(BINARY, raw, mask=False))
            elif fault == "not-json":
                connection.sendall(frame(TEXT, b"<html>hello</html>", mask=False))
            elif fault == "fragmented":
                middle = len(raw) // 2
                connection.sendall(frame(TEXT, raw[:middle], mask=False, fin=False) + frame(PING, b"in-between", mask=False) + frame(0x0, raw[middle:], mask=False))
            elif fault == "ping":
                connection.sendall(frame(PING, b"are-you-there", mask=False) + frame(TEXT, raw, mask=False))
            elif fault == "close":
                connection.sendall(frame(CLOSE, struct.pack(">H", 1001), mask=False))
            elif fault == "huge":
                connection.sendall(bytes((0x81, 127)) + struct.pack(">Q", 1 << 30))
            elif fault == "trickle":
                for byte in frame(TEXT, raw, mask=False):
                    connection.sendall(bytes((byte,)))
                    time.sleep(0.05)
            else:
                connection.sendall(frame(TEXT, raw, mask=False))

    def broadcast(self, message) -> None:
        for connection in list(self._connections):
            try:
                self.send(connection, message)
            except OSError:
                pass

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

    # --- subclasses ---
    def on_open(self, send) -> None:
        pass

    def on_message(self, message: dict, send) -> None:
        pass


class FakeMatterServer(WebSocketServer):
    """Nodes are {node_id: {"available": bool, "attributes": {"1/6/0": value}}}. OnOff (cluster 6) On/Off/Toggle and
    LevelControl (cluster 8) MoveToLevel* change the attributes they would on a real light."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0):
        super().__init__(host, port)
        self.nodes: dict = {}
        self.commands: list = []

    def node(self, node_id: int) -> dict:
        item = self.nodes[node_id]
        return {"node_id": node_id, "date_commissioned": "2026-01-01T00:00:00", "last_interview": "2026-01-01T00:00:00", "interview_version": 6,
                "available": item.get("available", True), "is_bridge": False, "attributes": dict(item["attributes"]), "attribute_subscriptions": []}

    def on_open(self, send) -> None:
        send({"fabric_id": 1, "compressed_fabric_id": 1234, "schema_version": 11, "min_supported_schema_version": 9, "sdk_version": "fake",
              "wifi_credentials_set": False, "thread_credentials_set": False, "bluetooth_enabled": False})

    def set_attribute(self, node_id: int, path: str, value) -> None:
        self.nodes[node_id]["attributes"][path] = value
        self.broadcast({"event": "attribute_updated", "data": [node_id, path, value]})

    def on_message(self, message: dict, send) -> None:
        message_id, command, args = message.get("message_id"), message.get("command"), message.get("args") or {}
        error = lambda code, details: send({"message_id": message_id, "error_code": code, "details": details})
        if command in ("start_listening", "get_nodes"):
            return send({"message_id": message_id, "result": [self.node(node_id) for node_id in self.nodes]})
        node_id = args.get("node_id")
        if node_id not in self.nodes:
            return error(5, f"Node {node_id} does not exist or is not yet interviewed")
        attributes = self.nodes[node_id]["attributes"]
        if command == "get_node":
            return send({"message_id": message_id, "result": self.node(node_id)})
        if command == "read_attribute":
            path = args.get("attribute_path")
            if path not in attributes:
                return error(0, "Attribute not found")
            return send({"message_id": message_id, "result": {path: attributes[path]}})
        if command == "write_attribute":
            self.commands.append(("write_attribute", node_id, args.get("attribute_path"), args.get("value")))
            send({"message_id": message_id, "result": [{"Path": {"EndpointId": 1}, "Status": 0}]})
            return self.set_attribute(node_id, args["attribute_path"], args.get("value"))
        if command == "device_command":
            endpoint, cluster, name, payload = args.get("endpoint_id"), args.get("cluster_id"), args.get("command_name"), args.get("payload") or {}
            self.commands.append(("device_command", node_id, endpoint, cluster, name, payload))
            if not self.nodes[node_id].get("available", True):
                return error(0, "Node is not available")
            send({"message_id": message_id, "result": None})
            if cluster == 6 and name in ("On", "Off", "Toggle"):
                current = attributes.get(f"{endpoint}/6/0", False)
                return self.set_attribute(node_id, f"{endpoint}/6/0", (not current) if name == "Toggle" else name == "On")
            if cluster == 8 and name.startswith("MoveToLevel"):
                return self.set_attribute(node_id, f"{endpoint}/8/0", payload.get("level"))
            return None
        return error(1, f"Unknown command {command}")


class FakeZWaveServer(WebSocketServer):
    """Nodes are {node_id: {"status": 4, "values": [{"commandClass", "endpoint", "property", "value"}]}}. Setting a Binary or
    Multilevel Switch targetValue updates its currentValue and sends "value updated", as a real switch would report."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, min_schema: int = 0, max_schema: int = 40):
        super().__init__(host, port)
        self.nodes: dict = {}
        self.commands: list = []
        self.min_schema, self.max_schema = min_schema, max_schema
        self.schema = None
        self.set_status = 255

    def on_open(self, send) -> None:
        send({"type": "version", "driverVersion": "fake", "serverVersion": "fake", "homeId": 3735928559, "minSchemaVersion": self.min_schema, "maxSchemaVersion": self.max_schema})

    def _find(self, node_id: int, value_id: dict):
        for value in self.nodes[node_id]["values"]:
            if all(value.get(key) == value_id.get(key) for key in ("commandClass", "property", "propertyKey")) and value.get("endpoint", 0) == value_id.get("endpoint", 0):
                return value
        return None

    def update(self, node_id: int, value_id: dict, new) -> None:
        value = self._find(node_id, value_id)
        previous = value.get("value") if value else None
        if value is None:
            value = {**value_id}
            self.nodes[node_id]["values"].append(value)
        value["value"] = new
        self.broadcast({"type": "event", "event": {"source": "node", "event": "value updated", "nodeId": node_id,
                                                   "args": {**value_id, "endpoint": value_id.get("endpoint", 0), "newValue": new, "prevValue": previous}}})

    def on_message(self, message: dict, send) -> None:
        message_id, command = message.get("messageId"), message.get("command")
        ok = lambda result: send({"type": "result", "messageId": message_id, "success": True, "result": result})
        fail = lambda code, text: send({"type": "result", "messageId": message_id, "success": False, "errorCode": code, "message": text})
        if command == "set_api_schema":
            if not self.min_schema <= message.get("schemaVersion", -1) <= self.max_schema:
                return fail("schema_incompatible", "Schema version is incompatible")
            self.schema = message["schemaVersion"]
            return ok({})
        if self.schema is None:
            return fail("schema_incompatible", "set_api_schema first")
        if command == "start_listening":
            nodes = [{"nodeId": node_id, "status": item.get("status", 4), "ready": True, "values": [dict(value) for value in item["values"]]} for node_id, item in self.nodes.items()]
            return ok({"state": {"driver": {"logConfig": {}}, "controller": {"homeId": 3735928559}, "nodes": nodes}})
        node_id = message.get("nodeId")
        if node_id not in self.nodes:
            return fail("node_not_found", f"Node {node_id} not found")
        if command == "node.get_value":
            value = self._find(node_id, message.get("valueId") or {})
            return ok({"value": value.get("value") if value else None})
        if command == "node.set_value":
            value_id = message.get("valueId") or {}
            self.commands.append(("set_value", node_id, value_id, message.get("value")))
            if self.nodes[node_id].get("status") == 3:
                return ok({"result": {"status": 2, "message": "node is dead"}} if self.schema >= 29 else {"success": False})
            ok({"result": {"status": self.set_status}} if self.schema >= 29 else {"success": self.set_status in (1, 254, 255)})
            if self.set_status in (254, 255) and value_id.get("property") == "targetValue":
                self.update(node_id, {**value_id, "property": "currentValue"}, message.get("value"))
            return None
        return fail("unknown_command", f"Unknown command {command}")
