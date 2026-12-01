"""Clients for two local controller programs that own a radio, over their WebSocket JSON APIs.

Matter: python-matter-server (https://github.com/home-assistant-libs/python-matter-server),
default ws://<host>:5580/ws. It holds the Matter fabric, its certificates and
the Thread/Wi-Fi/Bluetooth side. Commissioning (pairing) a device happens in
that server or the app that drives it, never here: the hub only lists nodes,
reads attributes and sends cluster commands to nodes that are already on the
fabric.

Z-Wave: zwave-js-server (https://github.com/zwave-js/zwave-js-server), default
ws://<host>:3000. It owns the Z-Wave controller stick. Inclusion, exclusion and
security keys stay in it; the hub only lists nodes and gets and sets values.

Both clients are single-threaded: a call sends one request and reads until its
answer arrives, handing any event that comes first to `on_event`; `pump()`
handles events that are already waiting, without blocking. Answers are bounded
by the WebSocket client's message limit, every call has one deadline, and an
answer that isn't a JSON object raises ControllerError("malformed").

The message shapes follow each project's published API documentation. Neither
has been run against the real program from this repository: the tests use fake
servers that answer the same way, and a real controller with a real radio is
needed to validate either end to end.
"""
from __future__ import annotations

import json
import time

from .websocket import WebSocketClient, WebSocketError

MAX_EVENTS_PER_PUMP = 200


class ControllerError(Exception):
    def __init__(self, message: str, reason: str = "error"):
        super().__init__(message)
        self.reason = reason


class _JsonSocket:
    NAME = "controller"

    def __init__(self, url: str, timeout: float = 5.0, on_event=None, max_message: int | None = None):
        self.timeout = float(timeout)
        self.on_event = on_event
        try:
            self._ws = WebSocketClient(url, timeout=timeout, **({"max_message": max_message} if max_message else {}))
        except WebSocketError as error:
            raise ControllerError(str(error), error.reason) from None
        self._next_id = 0

    @property
    def connected(self) -> bool:
        return not self._ws.closed

    def _receive(self, deadline: float) -> dict:
        left = deadline - time.monotonic()
        if left <= 0:
            raise ControllerError(f"The {self.NAME} didn't answer in time.", "timeout")
        try:
            text = self._ws.receive(left)
        except WebSocketError as error:
            raise ControllerError(f"{self.NAME[0].upper() + self.NAME[1:]}: {error}", error.reason) from None
        try:
            message = json.loads(text)
        except (ValueError, RecursionError):
            self._ws.close(1007)
            raise ControllerError(f"The {self.NAME} sent something that isn't JSON.", "malformed") from None
        if not isinstance(message, dict):
            self._ws.close(1007)
            raise ControllerError(f"The {self.NAME} sent JSON that isn't an object.", "malformed")
        return message

    def _send(self, message: dict) -> None:
        try:
            self._ws.send_text(json.dumps(message))
        except WebSocketError as error:
            raise ControllerError(str(error), error.reason) from None

    def _id(self) -> str:
        self._next_id += 1
        return f"hannah-{self._next_id}"

    def _event(self, message: dict) -> None:
        if self.on_event:
            self.on_event(message)

    def pump(self) -> int:
        """Handle the events already waiting. Returns how many were handled."""
        handled = 0
        while handled < MAX_EVENTS_PER_PUMP and not self._ws.closed and self._ws.pending():
            message = self._receive(time.monotonic() + self.timeout)
            self._dispatch_unsolicited(message)
            handled += 1
        if self._ws.closed:
            raise ControllerError(f"The connection to the {self.NAME} closed.", "disconnected")
        return handled

    def _dispatch_unsolicited(self, message: dict) -> None:
        self._event(message)

    def close(self) -> None:
        self._ws.close()


class MatterClient(_JsonSocket):
    """python-matter-server's WebSocket API: {"message_id", "command", "args"} in; {"message_id", "result"} or
    {"message_id", "error_code", "details"} back; {"event", "data"} at any time; server info first."""

    NAME = "Matter server"

    def __init__(self, url: str, timeout: float = 5.0, on_event=None, max_message: int | None = None):
        super().__init__(url, timeout, on_event, max_message)
        self.server_info: dict = {}

    def connect(self) -> dict:
        try:
            self._ws.connect()
        except WebSocketError as error:
            raise ControllerError(str(error), error.reason) from None
        info = self._receive(time.monotonic() + self.timeout)
        if not isinstance(info.get("schema_version"), int) or "sdk_version" not in info:
            self.close()
            raise ControllerError("The server didn't introduce itself as a Matter server.", "protocol")
        self.server_info = info
        return info

    def call(self, command: str, args: dict | None = None):
        message_id = self._id()
        self._send({"message_id": message_id, "command": command, "args": args or {}})
        deadline = time.monotonic() + self.timeout
        while True:
            message = self._receive(deadline)
            if message.get("message_id") != message_id:
                self._event(message)
                continue
            if "error_code" in message:
                raise ControllerError(f"The Matter server refused {command}: {str(message.get('details') or message['error_code'])[:200]}.", "refused")
            if "result" not in message:
                raise ControllerError("The Matter server's answer has no result.", "malformed")
            return message["result"]

    def start_listening(self) -> list:
        """Every node the server knows; from now on attribute changes arrive as events."""
        nodes = self.call("start_listening")
        if not isinstance(nodes, list):
            raise ControllerError("The Matter server's node list isn't a list.", "malformed")
        return nodes

    def get_nodes(self) -> list:
        nodes = self.call("get_nodes")
        if not isinstance(nodes, list):
            raise ControllerError("The Matter server's node list isn't a list.", "malformed")
        return nodes

    def get_node(self, node_id: int) -> dict:
        node = self.call("get_node", {"node_id": int(node_id)})
        if not isinstance(node, dict):
            raise ControllerError("The Matter server's node isn't an object.", "malformed")
        return node

    def read_attribute(self, node_id: int, path: str):
        result = self.call("read_attribute", {"node_id": int(node_id), "attribute_path": path})
        # Newer servers answer {path: value}; older ones the value itself.
        return result[path] if isinstance(result, dict) and path in result else result

    def write_attribute(self, node_id: int, path: str, value):
        return self.call("write_attribute", {"node_id": int(node_id), "attribute_path": path, "value": value})

    def device_command(self, node_id: int, endpoint: int, cluster: int, command: str, payload: dict | None = None):
        return self.call("device_command", {"node_id": int(node_id), "endpoint_id": int(endpoint), "cluster_id": int(cluster), "command_name": command, "payload": payload or {}})


class ZWaveClient(_JsonSocket):
    """zwave-js-server's WebSocket API: {"messageId", "command", …} in; {"type": "result", "messageId", "success", "result"}
    back; {"type": "event", "event"} at any time; {"type": "version"} first."""

    NAME = "Z-Wave JS server"
    SCHEMA = 35  # the newest API schema whose messages this client was written against

    def __init__(self, url: str, timeout: float = 5.0, on_event=None, max_message: int | None = None):
        super().__init__(url, timeout, on_event, max_message)
        self.version: dict = {}
        self.schema = 0

    def connect(self) -> dict:
        try:
            self._ws.connect()
        except WebSocketError as error:
            raise ControllerError(str(error), error.reason) from None
        version = self._receive(time.monotonic() + self.timeout)
        low, high = version.get("minSchemaVersion"), version.get("maxSchemaVersion")
        if version.get("type") != "version" or not isinstance(low, int) or not isinstance(high, int):
            self.close()
            raise ControllerError("The server didn't introduce itself as Z-Wave JS server.", "protocol")
        if low > self.SCHEMA:
            self.close()
            raise ControllerError(f"The Z-Wave JS server needs API schema {low} or newer; this hub speaks up to {self.SCHEMA}.", "unsupported")
        self.version = version
        self.schema = min(high, self.SCHEMA)
        self.call("set_api_schema", schemaVersion=self.schema)
        return version

    def call(self, command: str, **args):
        message_id = self._id()
        self._send({"messageId": message_id, "command": command, **args})
        deadline = time.monotonic() + self.timeout
        while True:
            message = self._receive(deadline)
            if message.get("type") != "result" or message.get("messageId") != message_id:
                self._event(message)
                continue
            if message.get("success") is not True:
                detail = message.get("message") or message.get("zwaveErrorMessage") or message.get("errorCode") or "no reason given"
                raise ControllerError(f"The Z-Wave JS server refused {command}: {str(detail)[:200]}.", "refused")
            return message.get("result")

    def start_listening(self) -> dict:
        """The driver's state, with every node; from now on changes arrive as events."""
        result = self.call("start_listening")
        state = result.get("state") if isinstance(result, dict) else None
        if not isinstance(state, dict) or not isinstance(state.get("nodes"), list):
            raise ControllerError("The Z-Wave JS server's state has no node list.", "malformed")
        return state

    def get_value(self, node_id: int, value_id: dict):
        result = self.call("node.get_value", nodeId=int(node_id), valueId=value_id)
        if not isinstance(result, dict) or "value" not in result:
            raise ControllerError("The Z-Wave JS server's answer has no value.", "malformed")
        return result["value"]

    def set_value(self, node_id: int, value_id: dict, value) -> None:
        result = self.call("node.set_value", nodeId=int(node_id), valueId=value_id, value=value)
        if not isinstance(result, dict):
            raise ControllerError("The Z-Wave JS server's answer isn't an object.", "malformed")
        if "success" in result:  # API schemas before 29
            if result["success"] is not True:
                raise ControllerError("The Z-Wave node didn't accept the value.", "refused")
            return
        status = (result.get("result") or {}).get("status") if isinstance(result.get("result"), dict) else None
        # SetValueStatus: 1 working, 254 success (unsupervised), 255 success. Everything else is a failure.
        if status not in (1, 254, 255):
            raise ControllerError(f"The Z-Wave node didn't accept the value (status {status}).", "refused")
