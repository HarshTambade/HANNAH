"""Matter and Z-Wave devices, reached through the controller program that owns the radio.

The hub has no Matter or Z-Wave stack and no radio of its own. A Matter device
is reached through python-matter-server, a Z-Wave device through
zwave-js-server; both run on the local network (often on the hub itself) and
offer a WebSocket API. Pairing, commissioning, inclusion and security keys all
stay in those programs. A profile names one node and its points; the hub
listens for that node's changes and reads, writes or commands only what the
profile lists.

Neither adapter has been validated against a real controller and radio. The
tests use fake servers that answer as the projects document; a real device is
needed before either is called verified.
"""
from __future__ import annotations

import re

from ..controller_api import ControllerError, MatterClient, ZWaveClient
from .base import AdapterError, DeviceAdapter

RETRY_S = (2, 5, 15, 30)
MATTER_PATH = re.compile(r"^\d{1,5}/\d{1,10}/\d{1,10}$")
COMMAND_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,63}$")


def _template(value, sent):
    """A payload with "{value}" put where the profile asked for it. Nothing else is filled in."""
    if value == "{value}":
        return sent
    if isinstance(value, dict):
        return {key: _template(item, sent) for key, item in value.items()}
    if isinstance(value, list):
        return [_template(item, sent) for item in value]
    return value


def _raw(point: dict, command: dict, value):
    """The value the device is sent: mapped for on/off and choices, scaled back for numbers."""
    if point["type"] == "boolean":
        if "on" in command or "off" in command:
            return command.get("on") if value else command.get("off")
        return value
    if point["type"] == "enum":
        return (command.get("values") or {}).get(value, value)
    number = (value - command.get("offset", 0)) / (command.get("scale", 1) or 1)
    return int(number) if float(number).is_integer() else round(number, 6)


class _ControllerDevice(DeviceAdapter):
    CLIENT = None
    DEFAULT_PORT = 0
    PATH = ""

    def __init__(self, device: dict, clock=None, client_id: str = ""):
        super().__init__(device, **({"clock": clock} if clock else {}))
        self._client = None
        self._attempts = 0
        self._next_try = 0.0
        self._available = None
        try:
            self._node = int(self.settings.get("node"))
        except (TypeError, ValueError):
            self._node = None

    def _url(self) -> str:
        host = str(self.settings.get("host", ""))
        host = f"[{host}]" if ":" in host else host
        return f"{'wss' if self.settings.get('tls') else 'ws'}://{host}:{int(self.settings.get('port') or self.DEFAULT_PORT)}{self.PATH}"

    def start(self) -> None:
        self._connect()

    def _connect(self) -> None:
        self._set_state("connecting")
        if self._node is None:
            self._set_state("error", "missing-setting", "The node number is needed and wasn't given.")
            return
        client = None
        try:
            client = self.CLIENT(self._url(), timeout=5.0, on_event=self._on_event)
            client.connect()
            self._client = client
            self._listen()
        except ControllerError as error:
            if client:
                client.close()
            self._fail(error)
            return
        self._attempts = 0
        self._update_state()

    def _fail(self, error: ControllerError) -> None:
        if self._client:
            self._client.close()
        self._client = None
        self._attempts += 1
        self._next_try = self.clock() + RETRY_S[min(self._attempts, len(RETRY_S)) - 1]
        self._set_state("error", error.reason, str(error))

    def _update_state(self) -> None:
        if not self._client:
            return
        if self._available is False:
            self._set_state("offline", "device-offline", "The controller is reachable; it reports the device as unreachable.")
        elif self._readings:
            self._set_state("online")
        else:
            self._set_state("no-data", "nothing-heard", "Connected to the controller. Nothing has been heard from the device yet.")

    def poll(self) -> None:
        if not self._client:
            if self.clock() >= self._next_try:
                self._connect()
            return
        try:
            self._client.pump()
        except ControllerError as error:
            self._fail(error)
            return
        self._update_state()

    def _write_failed(self, error: ControllerError):
        if error.reason != "refused":
            self._fail(error)
        raise AdapterError(str(error), error.reason) from None

    def stop(self) -> None:
        if self._client:
            self._client.on_event = None
            self._client.close()
            self._client = None
        self._set_state("stopped")

    # --- subclasses ---
    def _listen(self) -> None:
        raise NotImplementedError

    def _on_event(self, message: dict) -> None:
        raise NotImplementedError


class MatterDevice(_ControllerDevice):
    NAME = "matter"
    CLIENT = MatterClient
    DEFAULT_PORT = 5580
    PATH = "/ws"
    ABOUT = {
        "protocol": "Matter, through python-matter-server's WebSocket API", "version": "Matter 1.x via the server; WebSocket RFC 6455; JSON API as documented by python-matter-server",
        "authentication": "None on the WebSocket API: the Matter server trusts its local network. Device security (the fabric's certificates) stays in the Matter server",
        "encryption": "Matter traffic to the device is encrypted by the Matter server. The hub's link to the server is ws:// on the local network only, or wss:// when it is offered",
        "reads": "The attributes a profile lists (endpoint/cluster/attribute), from the server's live updates or an explicit read, as bool, number or a choice",
        "writes": "One listed cluster command (such as OnOff On/Off) or one listed attribute write for a writable point; never a node or command the profile doesn't name",
        "rateLimit": "One request at a time; events are taken from the connection about once a second",
        "errors": "Unreachable server, refused commands, an unavailable node, oversize, malformed or non-JSON messages and a dropped connection are each named; it reconnects with a growing pause",
        "permissions": "network-local",
        "security": "Commissioning (pairing) stays in the Matter server and is never offered here. Messages are bounded at 8 MiB; values that don't fit a point are dropped",
        "diagnostics": "Server connection, server schema and SDK version, the node's availability, time since each point was heard",
        "tested": "Against a fake server in HANNAH's tests only. Not against any physical device, Matter controller or radio; needs hardware validation",
        "notSupported": "Commissioning, Thread or Wi-Fi credentials, bindings, events and subscriptions beyond attribute updates, timed or group commands",
    }

    def _listen(self) -> None:
        nodes = self._client.start_listening()
        node = next((item for item in nodes if isinstance(item, dict) and item.get("node_id") == self._node), None)
        if node is None:
            raise ControllerError(f"The Matter server has no node {self._node}. Commission the device in the Matter server first.", "unknown-node")
        self._take_node(node)

    def _take_node(self, node: dict) -> None:
        if "available" in node:
            self._available = bool(node["available"])
        attributes = node.get("attributes") if isinstance(node.get("attributes"), dict) else {}
        for point in self.points.values():
            state = (point.get("binding") or {}).get("state") or {}
            if state.get("attribute") in attributes:
                self._record(point["id"], attributes[state["attribute"]], state)

    def _on_event(self, message: dict) -> None:
        event, data = message.get("event"), message.get("data")
        if event == "attribute_updated" and isinstance(data, list) and len(data) == 3 and data[0] == self._node:
            for point in self.points.values():
                state = (point.get("binding") or {}).get("state") or {}
                if state.get("attribute") == data[1]:
                    self._record(point["id"], data[2], state)
        elif event in ("node_updated", "node_added") and isinstance(data, dict) and data.get("node_id") == self._node:
            self._take_node(data)
        elif event == "node_removed" and data == self._node:
            self._available = False
        elif event == "server_shutdown":
            self._available = None

    def has_feedback(self, point_id: str) -> bool:
        return bool(((self.points.get(point_id, {}).get("binding") or {}).get("state") or {}).get("attribute"))

    def refresh(self, point_id: str) -> None:
        state = ((self.points.get(point_id, {}).get("binding") or {}).get("state") or {})
        if self._client and MATTER_PATH.match(str(state.get("attribute", ""))):
            try:
                self._record(point_id, self._client.read_attribute(self._node, state["attribute"]), state)
            except ControllerError as error:
                if error.reason != "refused":
                    self._fail(error)

    def write(self, point_id: str, value) -> None:
        point, value = self.point_for_write(point_id, value)
        command = (point.get("binding") or {}).get("command")
        if not command:
            raise AdapterError(f"The profile has no command for {point.get('name') or point_id}.", "not-writable")
        if not self._client:
            raise AdapterError("The Matter server isn't connected.", "offline")
        sent = _raw(point, command, value)
        try:
            if command.get("attribute"):
                if not MATTER_PATH.match(str(command["attribute"])):
                    raise AdapterError("The profile's attribute isn't endpoint/cluster/attribute.", "not-writable")
                self._client.write_attribute(self._node, command["attribute"], sent)
                return
            name = sent if point["type"] == "boolean" and ("on" in command or "off" in command) else command.get("name")
            if not COMMAND_NAME.match(str(name or "")) or not isinstance(command.get("cluster"), int) or not isinstance(command.get("endpoint"), int):
                raise AdapterError("The profile's command needs an endpoint, a cluster and a command name.", "not-writable")
            payload = _template(command.get("payload") or {}, sent)
            self._client.device_command(self._node, command["endpoint"], command["cluster"], name, payload)
        except ControllerError as error:
            self._write_failed(error)


class ZWaveDevice(_ControllerDevice):
    NAME = "zwave"
    CLIENT = ZWaveClient
    DEFAULT_PORT = 3000
    PATH = ""
    ABOUT = {
        "protocol": "Z-Wave, through zwave-js-server's WebSocket API", "version": "Z-Wave JS server API schema up to 35; WebSocket RFC 6455",
        "authentication": "None on the WebSocket API: zwave-js-server trusts its local network. Z-Wave security keys stay in the server",
        "encryption": "Z-Wave S0/S2 to the device is handled by Z-Wave JS. The hub's link to the server is ws:// on the local network only, or wss:// when it is offered",
        "reads": "The values a profile lists (command class, endpoint, property, property key), from live value updates or an explicit get, as bool, number or a choice",
        "writes": "One listed value (such as Binary Switch targetValue) for a writable point; never a node or value the profile doesn't name",
        "rateLimit": "One request at a time; events are taken from the connection about once a second",
        "errors": "Unreachable server, an incompatible API schema, refused or failed set_value, a dead node, malformed or non-JSON messages and a dropped connection are each named; it reconnects with a growing pause",
        "permissions": "network-local",
        "security": "Inclusion, exclusion and keys stay in Z-Wave JS and are never offered here. Messages are bounded at 8 MiB; values that don't fit a point are dropped",
        "diagnostics": "Server connection, driver and server version, the node's status (alive, asleep, dead), time since each point was heard",
        "tested": "Against a fake server in HANNAH's tests only. Not against any physical device, Z-Wave controller or radio; needs hardware validation",
        "notSupported": "Inclusion and exclusion, configuration parameters, associations, firmware updates, multicast and broadcast",
    }

    @staticmethod
    def _value_id(spec: dict) -> dict:
        if not isinstance(spec, dict) or not isinstance(spec.get("commandClass"), int) or not isinstance(spec.get("property"), (str, int)):
            raise AdapterError("The profile's value needs a commandClass and a property.", "not-writable")
        out = {"commandClass": spec["commandClass"], "endpoint": int(spec.get("endpoint") or 0), "property": spec["property"]}
        if spec.get("propertyKey") is not None:
            out["propertyKey"] = spec["propertyKey"]
        return out

    @staticmethod
    def _same(spec: dict, other: dict) -> bool:
        return (isinstance(spec, dict) and isinstance(other, dict) and spec.get("commandClass") == other.get("commandClass")
                and int(spec.get("endpoint") or 0) == int(other.get("endpoint") or 0) and spec.get("property") == other.get("property")
                and spec.get("propertyKey") == other.get("propertyKey"))

    def _listen(self) -> None:
        state = self._client.start_listening()
        node = next((item for item in state["nodes"] if isinstance(item, dict) and item.get("nodeId") == self._node), None)
        if node is None:
            raise ControllerError(f"The Z-Wave network has no node {self._node}. Include the device in Z-Wave JS first.", "unknown-node")
        self._take_status(node.get("status"))
        for value in node.get("values") or []:
            self._take_value(value, value.get("value") if isinstance(value, dict) else None)

    def _take_status(self, status) -> None:
        # NodeStatus: 0 unknown, 1 asleep, 2 awake, 3 dead, 4 alive. An asleep battery device is not offline.
        if status == 3:
            self._available = False
        elif status in (1, 2, 4):
            self._available = True

    def _take_value(self, spec, value) -> None:
        if not isinstance(spec, dict):
            return
        for point in self.points.values():
            state = (point.get("binding") or {}).get("state") or {}
            if self._same(state.get("value"), spec):
                self._record(point["id"], value, state)

    def _on_event(self, message: dict) -> None:
        event = message.get("event") if message.get("type") == "event" else None
        if not isinstance(event, dict) or event.get("source") != "node" or event.get("nodeId") != self._node:
            return
        name, args = event.get("event"), event.get("args") if isinstance(event.get("args"), dict) else {}
        if name in ("value updated", "value notification", "value added"):
            self._take_value(args, args.get("newValue", args.get("value")))
        elif name == "dead":
            self._available = False
        elif name in ("alive", "wake up", "sleep"):
            self._available = True

    def has_feedback(self, point_id: str) -> bool:
        return bool(((self.points.get(point_id, {}).get("binding") or {}).get("state") or {}).get("value"))

    def refresh(self, point_id: str) -> None:
        state = ((self.points.get(point_id, {}).get("binding") or {}).get("state") or {})
        if self._client and state.get("value"):
            try:
                self._record(point_id, self._client.get_value(self._node, self._value_id(state["value"])), state)
            except AdapterError:
                pass
            except ControllerError as error:
                if error.reason != "refused":
                    self._fail(error)

    def write(self, point_id: str, value) -> None:
        point, value = self.point_for_write(point_id, value)
        command = (point.get("binding") or {}).get("command")
        if not command or not command.get("value"):
            raise AdapterError(f"The profile has no value to set for {point.get('name') or point_id}.", "not-writable")
        if not self._client:
            raise AdapterError("The Z-Wave JS server isn't connected.", "offline")
        try:
            self._client.set_value(self._node, self._value_id(command["value"]), _raw(point, command, value))
        except ControllerError as error:
            self._write_failed(error)
