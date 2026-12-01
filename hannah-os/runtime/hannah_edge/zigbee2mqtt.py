"""Zigbee through a Zigbee2MQTT bridge: its topics, its device list, and the one pairing request HANNAH may send.

The hub has no Zigbee radio or stack. Zigbee2MQTT owns the coordinator, the
network key and pairing; it publishes each device's state as JSON on
<base>/<friendly name> and takes commands on <base>/<friendly name>/set and
reads on .../get. Its device list is retained on <base>/bridge/devices.

Pairing (permit join) stays in Zigbee2MQTT. permit_join() exists for a person
who asks for it explicitly: it is always time-limited (1 to 254 seconds, the
bridge's own maximum) and is never sent by the device adapter. It uses the
Zigbee2MQTT 2.x request ({"time": N}); 1.x bridges are not supported for it.
"""
from __future__ import annotations

import json
import re
import threading

from .mqtt import MqttClient, MqttError

DEFAULT_BASE = "zigbee2mqtt"
# Topic levels: no wildcards, no control characters, no empty levels.
TOPIC = re.compile(r"^[^\s+#/\u0000-\u001f][^+#\u0000-\u001f]{0,119}$")
RESERVED_ENDINGS = ("set", "get", "availability")
MAX_DEVICES = 256


class ZigbeeError(Exception):
    def __init__(self, message: str, reason: str = "error"):
        super().__init__(message)
        self.reason = reason


def base_topic(value) -> str:
    text = str(value or DEFAULT_BASE).strip()
    if not TOPIC.match(text) or text.endswith("/") or "//" in text:
        raise ZigbeeError("The Zigbee2MQTT base topic must be one plain topic such as zigbee2mqtt: no wildcards, spaces at the ends or empty levels.", "bad-setting")
    return text


def friendly_name(value) -> str:
    text = str(value or "").strip()
    if not text:
        raise ZigbeeError("The device's Zigbee2MQTT name (friendly name) is needed.", "missing-setting")
    if not TOPIC.match(text) or text.endswith("/") or "//" in text or text.split("/")[-1] in RESERVED_ENDINGS or text.split("/")[0] == "bridge":
        raise ZigbeeError("The friendly name must be the device's exact name in Zigbee2MQTT: no wildcards, and not ending in /set, /get or /availability.", "bad-setting")
    return text


def online_text(payload: bytes):
    """Zigbee2MQTT says online/offline as JSON {"state": "online"} (current) or plain text (older). Returns True, False or None."""
    text = payload.decode("utf-8", "replace").strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            text = str(parsed.get("state", ""))
    except ValueError:
        pass
    return True if text == "online" else False if text == "offline" else None


def summarize_devices(payload: bytes) -> list:
    """The bridge's device list, reduced to what a person needs to pick one. Malformed entries are skipped."""
    try:
        devices = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ZigbeeError("The bridge's device list isn't JSON.", "protocol") from None
    if not isinstance(devices, list):
        raise ZigbeeError("The bridge's device list isn't a list.", "protocol")
    out = []
    for item in devices[:MAX_DEVICES]:
        if not isinstance(item, dict) or not isinstance(item.get("friendly_name"), str):
            continue
        definition = item.get("definition") if isinstance(item.get("definition"), dict) else {}
        out.append({
            "friendlyName": item["friendly_name"][:120], "ieeeAddress": str(item.get("ieee_address", ""))[:24], "type": str(item.get("type", ""))[:20],
            "supported": bool(item.get("supported", False)), "interviewed": bool(item.get("interview_completed", False)),
            "vendor": str(definition.get("vendor", ""))[:60], "model": str(definition.get("model", ""))[:60], "description": str(definition.get("description", ""))[:120],
            "properties": sorted(_properties(definition.get("exposes")))[:64],
        })
    return out


def _properties(exposes, depth: int = 0) -> set:
    found = set()
    if depth > 4 or not isinstance(exposes, list):
        return found
    for item in exposes:
        if isinstance(item, dict):
            if isinstance(item.get("property"), str):
                found.add(item["property"][:60])
            found |= _properties(item.get("features"), depth + 1)
    return found


def list_devices(settings: dict, seconds: float, client_id: str) -> list:
    """Connect, read the retained device list, disconnect. Nothing is published."""
    base = base_topic(settings.get("baseTopic"))
    got = threading.Event()
    answer: dict = {}

    def heard(topic: str, payload: bytes, _retained: bool) -> None:
        if topic == f"{base}/bridge/devices" and not got.is_set():
            answer["payload"] = payload
            got.set()

    client = _client(settings, client_id, heard)
    try:
        client.connect()
        client.subscribe([f"{base}/bridge/devices"], qos=1)
        if not got.wait(max(1.0, min(15.0, float(seconds)))):
            raise ZigbeeError(f"No device list on {base}/bridge/devices. Is Zigbee2MQTT running, and is its base topic {base}?", "no-bridge")
    except MqttError as error:
        raise ZigbeeError(str(error), error.reason) from None
    finally:
        client.close()
    return [device for device in summarize_devices(answer["payload"]) if device["type"] != "Coordinator"]


def permit_join(client: MqttClient, base: str, seconds: int) -> None:
    """Open the Zigbee network for pairing for a limited time. Only on a person's explicit request."""
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= 254:
        raise ZigbeeError("Pairing can be opened for 1 to 254 seconds, never indefinitely.", "bad-value")
    try:
        client.publish(f"{base_topic(base)}/bridge/request/permit_join", json.dumps({"time": seconds}), qos=1)
    except MqttError as error:
        raise ZigbeeError(str(error), error.reason) from None


def _client(settings: dict, client_id: str, on_message, on_disconnect=None) -> MqttClient:
    return MqttClient(str(settings.get("host", "")), int(settings.get("port") or (8883 if settings.get("tls") else 1883)), client_id=client_id,
                      username=settings.get("username") or None, password=settings.get("password") or None, tls=bool(settings.get("tls")), ca_file=settings.get("caFile") or None,
                      keepalive=30, timeout=4.0, on_message=on_message, on_disconnect=on_disconnect)
