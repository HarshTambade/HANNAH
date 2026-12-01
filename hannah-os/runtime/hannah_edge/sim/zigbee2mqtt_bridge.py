"""A fake Zigbee2MQTT bridge on HANNAH's test broker. Not Zigbee2MQTT, and no radio.

It publishes what Zigbee2MQTT documents: a retained bridge/state and
bridge/devices, each device's JSON state on <base>/<name> and its availability
on <base>/<name>/availability. A JSON message on <base>/<name>/set changes the
state and is published back, as a real device's report would be; .../get
publishes the state again. A permit_join request is recorded and answered on
bridge/response/permit_join. Nothing here shows that a real bridge or device works.
"""
from __future__ import annotations

import json
import threading

from ..mqtt import MqttClient


class FakeZigbee2Mqtt:
    def __init__(self, broker, base: str = "zigbee2mqtt"):
        self.base = base
        self.devices: dict = {}      # friendly name -> {"state": {...}, "definition": {...}, "ieee": "0x..."}
        self.received: list = []     # (topic, parsed JSON) of each /set, /get and bridge request
        self.permit_joins: list = []
        self.read_only: set = set()  # properties a /set may not change, as a device would ignore them
        self._lock = threading.Lock()
        self._client = MqttClient(broker.host, broker.port, client_id="fake-zigbee2mqtt", on_message=self._message)
        self._client.connect()
        self._client.subscribe([f"{base}/#"], qos=1)  # a friendly name may contain "/", so "+" isn't enough

    def add(self, name: str, state: dict, vendor: str = "Example", model: str = "EX-1", exposes=None, available: bool = True) -> None:
        with self._lock:
            self.devices[name] = {"state": dict(state), "ieee": f"0x{len(self.devices) + 1:016x}", "definition": {"vendor": vendor, "model": model, "description": f"{vendor} {model}", "exposes": exposes or [{"property": key} for key in state]}}
        self.publish_devices()
        self.set_available(name, available)
        self.report(name)

    def online(self, on: bool = True) -> None:
        self._client.publish(f"{self.base}/bridge/state", json.dumps({"state": "online" if on else "offline"}), qos=1, retain=True)

    def publish_devices(self) -> None:
        with self._lock:
            listed = [{"ieee_address": "0x00124b0000000000", "friendly_name": "Coordinator", "type": "Coordinator", "supported": True, "interview_completed": True}]
            listed += [{"ieee_address": entry["ieee"], "friendly_name": name, "type": "Router", "supported": True, "interview_completed": True, "definition": entry["definition"]} for name, entry in self.devices.items()]
        self._client.publish(f"{self.base}/bridge/devices", json.dumps(listed), qos=1, retain=True)

    def set_available(self, name: str, on: bool) -> None:
        self._client.publish(f"{self.base}/{name}/availability", json.dumps({"state": "online" if on else "offline"}), qos=1, retain=True)

    def report(self, name: str, **changes) -> None:
        with self._lock:
            self.devices[name]["state"].update(changes)
            state = dict(self.devices[name]["state"])
        self._client.publish(f"{self.base}/{name}", json.dumps(state), qos=1)

    def _message(self, topic: str, payload: bytes, _retained: bool) -> None:
        if not (topic.startswith(f"{self.base}/bridge/request/") or topic.endswith("/set") or topic.endswith("/get")):
            return  # its own publications, and anything else on the base topic
        try:
            body = json.loads(payload.decode("utf-8")) if payload else {}
        except ValueError:
            body = None
        self.received.append((topic, body))
        if topic.startswith(f"{self.base}/bridge/request/"):
            if topic.endswith("/permit_join") and isinstance(body, dict):
                self.permit_joins.append(body)
                self._client.publish(f"{self.base}/bridge/response/permit_join", json.dumps({"data": body, "status": "ok"}))
            return
        name, action = topic[len(self.base) + 1:].rsplit("/", 1)
        if name not in self.devices or not isinstance(body, dict):
            return
        if action == "set":
            changes = {key: value for key, value in body.items() if key not in self.read_only}
            threading.Thread(target=self.report, args=(name,), kwargs=changes, daemon=True).start()
        elif action == "get":
            threading.Thread(target=self.report, args=(name,), daemon=True).start()

    def close(self) -> None:
        self._client.close()
