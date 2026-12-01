"""A Zigbee device, reached through a Zigbee2MQTT bridge over MQTT.

The hub has no Zigbee radio. Zigbee2MQTT owns the coordinator, the network
key and pairing; the device must already be paired there. A profile names the
JSON properties of the device's state message (such as "temperature" or
"state"); the adapter reads them from <base>/<friendly name>, sends a change
to <base>/<friendly name>/set and asks for a fresh value on .../get. It never
asks the bridge to pair anything.
"""
from __future__ import annotations

import json

from ..mqtt import MqttError
from ..zigbee2mqtt import ZigbeeError, _client, base_topic, friendly_name, online_text
from .base import AdapterError, DeviceAdapter, dig

RETRY_S = (2, 5, 15, 30)


def _raw(point: dict, command: dict, value):
    if point["type"] == "boolean":
        return command.get("on", "ON") if value else command.get("off", "OFF")
    if point["type"] == "enum":
        return (command.get("values") or {}).get(value, value)
    number = round((value - command.get("offset", 0)) / (command.get("scale", 1) or 1), 6)
    return int(number) if float(number).is_integer() else number


class ZigbeeDevice(DeviceAdapter):
    NAME = "zigbee"
    ABOUT = {
        "protocol": "Zigbee, through a Zigbee2MQTT bridge", "version": "Zigbee2MQTT's MQTT API (state, /set, /get, bridge/devices, bridge/state, availability) over MQTT 3.1.1",
        "authentication": "The MQTT broker's user name and password, when it has them. The Zigbee network key stays in Zigbee2MQTT",
        "encryption": "Zigbee's own encryption is handled by the coordinator. The hub's link to the broker is TLS, or plain only to a broker on the local network",
        "reads": "The JSON properties a profile lists from the device's state message (such as temperature, state, brightness), as bool, number or a choice",
        "writes": "One listed property in a JSON message to <base>/<name>/set for a writable point; never another device, the bridge, or a property the profile doesn't name",
        "rateLimit": "One request at a time; state arrives when the device reports it",
        "errors": "Unreachable broker, refused sign-in, the bridge offline, a device the bridge doesn't know, the device unavailable, malformed state messages and a dropped connection are each named; it reconnects with a growing pause",
        "permissions": "network-local",
        "security": "Pairing (permit join) stays in Zigbee2MQTT and is never sent by this adapter. Values that don't fit a point are dropped",
        "diagnostics": "Broker connection, the bridge's state, whether the bridge knows the device and its model, the device's availability, time since each point was heard",
        "tested": "Against a fake Zigbee2MQTT bridge on HANNAH's own test broker only. Not against any physical device, Zigbee2MQTT itself or a coordinator; needs hardware validation",
        "notSupported": "Pairing from the adapter, groups, scenes, OTA updates, device options and configuration, nested properties in a command, ZHA or deCONZ",
    }

    def __init__(self, device: dict, clock=None, client_id: str = "hannah-hub"):
        super().__init__(device, **({"clock": clock} if clock else {}))
        self._client = None
        self._client_id = client_id
        self._attempts = 0
        self._next_try = 0.0
        self._bridge = None       # True online, False offline, None not heard
        self._known = None        # True when the bridge lists the device, False when it doesn't, None before the list
        self._available = None
        self.model = None
        self._problem = None
        try:
            self._base = base_topic(self.settings.get("baseTopic"))
            self._name = friendly_name(self.settings.get("friendlyName"))
        except ZigbeeError as error:
            self._problem = error

    @property
    def _topic(self) -> str:
        return f"{self._base}/{self._name}"

    def start(self) -> None:
        self._connect()

    def _connect(self) -> None:
        self._set_state("connecting")
        if self._problem:
            self._set_state("error", self._problem.reason, str(self._problem))
            return
        client = _client(self.settings, self._client_id, self._message, self._dropped)
        try:
            client.connect()
            client.subscribe([f"{self._base}/bridge/state", f"{self._base}/bridge/devices", self._topic, f"{self._topic}/availability"], qos=1)
        except MqttError as error:
            client.close()
            self._client = None
            self._attempts += 1
            self._next_try = self.clock() + RETRY_S[min(self._attempts, len(RETRY_S)) - 1]
            self._set_state("error", error.reason, str(error))
            return
        self._client = client
        self._attempts = 0
        self._ask_for_state()
        self._update_state()

    def _ask_for_state(self) -> None:
        # Zigbee2MQTT doesn't retain device state by default: ask for the listed properties once.
        wanted = sorted({str(((point.get("binding") or {}).get("state") or {}).get("property") or "").split(".")[0] for point in self.points.values()} - {""})
        if wanted:
            try:
                self._client.publish(f"{self._topic}/get", json.dumps({prop: "" for prop in wanted}), qos=1)
            except MqttError:
                pass

    def _dropped(self) -> None:
        self._client = None
        self._next_try = self.clock() + RETRY_S[0]
        self._set_state("error", "disconnected", "The connection to the broker dropped. Trying again.")

    def _update_state(self) -> None:
        if not self._client:
            return
        if self._bridge is False:
            self._set_state("offline", "bridge-offline", "The broker is reachable; Zigbee2MQTT says it is offline.")
        elif self._known is False:
            self._set_state("error", "unknown-device", f"Zigbee2MQTT has no device named “{self._name}”. Pair it in Zigbee2MQTT first, and use its exact friendly name.")
        elif self._available is False:
            self._set_state("offline", "device-offline", "Zigbee2MQTT reports the device as unavailable.")
        elif self._readings:
            self._set_state("online")
        else:
            self._set_state("no-data", "nothing-heard", "Connected to the broker. Nothing has been heard from the device yet.")

    def _message(self, topic: str, payload: bytes, _retained: bool) -> None:
        if topic == f"{self._base}/bridge/state":
            self._bridge = online_text(payload)
        elif topic == f"{self._base}/bridge/devices":
            self._take_devices(payload)
        elif topic == f"{self._topic}/availability":
            self._available = online_text(payload)
        elif topic == self._topic:
            self._take_state(payload)
        self._update_state()

    def _take_devices(self, payload: bytes) -> None:
        try:
            devices = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return
        if not isinstance(devices, list):
            return
        entry = next((item for item in devices if isinstance(item, dict) and item.get("friendly_name") == self._name), None)
        self._known = entry is not None
        if entry and isinstance(entry.get("definition"), dict):
            self.model = f"{entry['definition'].get('vendor', '')} {entry['definition'].get('model', '')}".strip()[:120] or None

    def _take_state(self, payload: bytes) -> None:
        try:
            state = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self.rejected += 1
            return
        if not isinstance(state, dict):
            self.rejected += 1
            return
        for point in self.points.values():
            binding = (point.get("binding") or {}).get("state") or {}
            found, raw = dig(state, str(binding.get("property") or ""))
            if binding.get("property") and found and raw is not None:
                self._record(point["id"], raw, binding)

    def poll(self) -> None:
        if not self._client and not self._problem and self.clock() >= self._next_try:
            self._connect()

    def has_feedback(self, point_id: str) -> bool:
        return bool(((self.points.get(point_id, {}).get("binding") or {}).get("state") or {}).get("property"))

    def refresh(self, point_id: str) -> None:
        binding = ((self.points.get(point_id, {}).get("binding") or {}).get("state") or {})
        prop = str(binding.get("property") or "").split(".")[0]
        if self._client and prop:
            try:
                self._client.publish(f"{self._topic}/get", json.dumps({prop: ""}), qos=1)
            except MqttError:
                pass

    def write(self, point_id: str, value) -> None:
        point, value = self.point_for_write(point_id, value)
        command = (point.get("binding") or {}).get("command")
        if not command or not command.get("property"):
            raise AdapterError(f"The profile has no property to set for {point.get('name') or point_id}.", "not-writable")
        if not self._client:
            raise AdapterError("The broker isn't connected.", "offline")
        if self._bridge is False:
            raise AdapterError("Zigbee2MQTT is offline.", "offline")
        if self._known is False:
            raise AdapterError(f"Zigbee2MQTT has no device named “{self._name}”.", "unknown-device")
        try:
            self._client.publish(f"{self._topic}/set", json.dumps({command["property"]: _raw(point, command, value)}), qos=1)
        except MqttError as error:
            raise AdapterError(str(error), error.reason) from None

    def stop(self) -> None:
        if self._client:
            self._client.on_disconnect = None
            self._client.close()
            self._client = None
        self._set_state("stopped")
