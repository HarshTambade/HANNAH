"""LOOPBACK tests: the Zigbee adapter against a FAKE Zigbee2MQTT bridge on HANNAH's own test broker.

The fake publishes and answers as Zigbee2MQTT documents its MQTT API. It is
not Zigbee2MQTT and there is no coordinator or radio: nothing here shows that
a real Zigbee device works. It needs hardware validation.
"""
import json
import unittest

from hannah_edge import adapters
from hannah_edge.adapters.base import AdapterError
from hannah_edge.adapters.zigbee_device import ZigbeeDevice
from hannah_edge.discovery import discover
from hannah_edge.mqtt import MqttClient
from hannah_edge.sim.broker import Broker
from hannah_edge.sim.zigbee2mqtt_bridge import FakeZigbee2Mqtt
from hannah_edge.zigbee2mqtt import ZigbeeError, base_topic, friendly_name, list_devices, online_text, permit_join, summarize_devices
from tests.support import wait

BULB = {
    "protocol": {"adapter": "zigbee"},
    "points": [
        {"id": "power", "name": "Power", "kind": "actuator", "type": "boolean", "access": "read-write", "binding": {"state": {"property": "state", "on": "ON", "off": "OFF"}, "command": {"property": "state", "on": "ON", "off": "OFF"}}},
        {"id": "level", "name": "Brightness", "kind": "actuator", "type": "number", "range": [0, 100], "unit": "%", "access": "read-write",
         "binding": {"state": {"property": "brightness", "scale": 0.3937007874}, "command": {"property": "brightness", "scale": 0.3937007874}}},
        {"id": "mode", "name": "Effect", "kind": "actuator", "type": "enum", "choices": ["steady", "breathe"], "access": "read-write", "binding": {"state": {"property": "effect"}, "command": {"property": "effect"}}},
        {"id": "x", "name": "Colour x", "kind": "sensor", "type": "number", "range": [0, 1], "access": "read", "binding": {"state": {"property": "color.x"}}},
    ],
}


class Topics(unittest.TestCase):
    def test_names_and_topics(self):
        self.assertEqual(base_topic(None), "zigbee2mqtt")
        self.assertEqual(base_topic("home/z2m"), "home/z2m")
        self.assertEqual(friendly_name("living room/bulb"), "living room/bulb")
        for bad in ("z2m/#", "z2m/+", "/z2m", "z2m/", "a//b", "a\u0001b"):
            with self.assertRaises(ZigbeeError, msg=bad):
                base_topic(bad)
        for bad in ("", "bulb/set", "bulb/get", "bulb/availability", "bridge/devices", "bulb/#", "a\u0000b"):
            with self.assertRaises(ZigbeeError, msg=bad):
                friendly_name(bad)
        self.assertIs(online_text(b'{"state":"online"}'), True)
        self.assertIs(online_text(b"offline"), False)
        self.assertIsNone(online_text(b"???"))

    def test_the_device_list_is_reduced_to_what_a_person_needs(self):
        listed = summarize_devices(json.dumps([
            {"friendly_name": "bulb", "ieee_address": "0x01", "type": "Router", "supported": True, "interview_completed": True,
             "definition": {"vendor": "V", "model": "M", "description": "A bulb", "exposes": [{"type": "light", "features": [{"property": "state"}, {"property": "brightness"}]}, {"property": "linkquality"}]}},
            "junk", {"no": "name"}]).encode())
        self.assertEqual(listed, [{"friendlyName": "bulb", "ieeeAddress": "0x01", "type": "Router", "supported": True, "interviewed": True, "vendor": "V", "model": "M", "description": "A bulb", "properties": ["brightness", "linkquality", "state"]}])
        with self.assertRaises(ZigbeeError):
            summarize_devices(b"not json")


class Bridge(unittest.TestCase):
    def setUp(self):
        self.broker = Broker()
        self.bridge = FakeZigbee2Mqtt(self.broker)
        self.bridge.online()
        self.bridge.add("living room/bulb", {"state": "OFF", "brightness": 127, "effect": "steady", "color": {"x": 0.4, "y": 0.3}, "linkquality": 90}, vendor="Example", model="BULB-1")
        self.bridge.add("sensor", {"temperature": 21.5})
        self.clock = [1000.0]
        self.device = self.make("living room/bulb")

    def make(self, name, **settings):
        return ZigbeeDevice({"id": "z1", "profile": BULB, "settings": {"host": self.broker.host, "port": self.broker.port, "friendlyName": name, **settings}}, clock=lambda: self.clock[0], client_id=f"hub-{name}")

    def tearDown(self):
        self.device.stop()
        self.bridge.close()
        self.broker.close()

    def values(self):
        return {key: value["value"] for key, value in self.device.readings().items()}

    def online(self):
        return wait(lambda: self.device.connection()["state"] == "online", 3)

    def test_reads_the_retained_list_and_the_device_state(self):
        self.device.start()
        self.assertTrue(self.online())
        self.assertEqual(self.values(), {"power": False, "level": 50.0, "mode": "steady", "x": 0.4})
        self.assertEqual(self.device.model, "Example BULB-1")
        self.bridge.report("living room/bulb", state="ON", linkquality=80)
        self.assertTrue(wait(lambda: self.values()["power"] is True, 2))

    def test_writes_go_to_set_as_json_and_come_back_as_state(self):
        self.device.start()
        self.assertTrue(self.online())
        self.device.write("power", True)
        self.device.write("level", 100)
        self.device.write("mode", "breathe")
        self.assertTrue(wait(lambda: len([item for item in self.bridge.received if item[0].endswith("/set")]) == 3, 2))
        self.assertEqual([item for item in self.bridge.received if item[0].endswith("/set")], [
            ("zigbee2mqtt/living room/bulb/set", {"state": "ON"}), ("zigbee2mqtt/living room/bulb/set", {"brightness": 254}), ("zigbee2mqtt/living room/bulb/set", {"effect": "breathe"})])
        self.assertTrue(wait(lambda: self.values() == {"power": True, "level": 100.0, "mode": "breathe", "x": 0.4}, 2))
        self.device.refresh("x")
        self.assertTrue(wait(lambda: ("zigbee2mqtt/living room/bulb/get", {"color": ""}) in self.bridge.received, 2))

    def test_writes_outside_the_profile_never_reach_the_bridge(self):
        self.device.start()
        self.assertTrue(self.online())
        for point, value, reason in (("x", 0.5, "not-writable"), ("level", 101, "out-of-range"), ("mode", "strobe", "bad-value"), ("power", "ON", "bad-value"), ("permit_join", True, "unknown-point")):
            with self.assertRaises(AdapterError) as raised:
                self.device.write(point, value)
            self.assertEqual(raised.exception.reason, reason)
        self.assertEqual([item for item in self.bridge.received if "/set" in item[0] or "/bridge/request" in item[0]], [])

    def test_a_device_the_bridge_does_not_know_an_unavailable_one_and_the_bridge_offline(self):
        missing = self.make("kitchen/plug")
        missing.start()
        self.assertTrue(wait(lambda: missing.connection()["reason"] == "unknown-device", 2))
        self.assertIn("Pair it in Zigbee2MQTT first", missing.connection()["message"])
        with self.assertRaises(AdapterError) as raised:
            missing.write("power", True)
        self.assertEqual(raised.exception.reason, "unknown-device")
        missing.stop()
        self.device.start()
        self.assertTrue(self.online())
        self.bridge.set_available("living room/bulb", False)
        self.assertTrue(wait(lambda: self.device.connection()["reason"] == "device-offline", 2))
        self.bridge.online(False)
        self.assertTrue(wait(lambda: self.device.connection()["reason"] == "bridge-offline", 2))
        with self.assertRaises(AdapterError) as raised:
            self.device.write("power", True)
        self.assertEqual(raised.exception.reason, "offline")

    def test_a_custom_base_topic(self):
        other = FakeZigbee2Mqtt(self.broker, base="home/z2m")
        try:
            other.online()
            other.add("lamp", {"state": "ON", "brightness": 254, "effect": "steady", "color": {"x": 0.1}})
            device = self.make("lamp", baseTopic="home/z2m")
            device.start()
            self.assertTrue(wait(lambda: device.connection()["state"] == "online", 3))
            self.assertEqual(device.reading("power")["value"], True)
            device.write("power", False)
            self.assertTrue(wait(lambda: ("home/z2m/lamp/set", {"state": "OFF"}) in other.received, 2))
            device.stop()
        finally:
            other.close()
        bad = self.make("lamp", baseTopic="z2m/#")
        bad.start()
        self.assertEqual((bad.connection()["state"], bad.connection()["reason"]), ("error", "bad-setting"))
        bad.stop()

    def test_a_lost_broker_is_retried_with_a_pause(self):
        self.device.start()
        self.assertTrue(self.online())
        self.broker.drop_clients("hub-")
        self.assertTrue(wait(lambda: self.device.connection()["reason"] == "disconnected", 2))
        self.device.poll()
        self.assertEqual(self.device.connection()["state"], "error")
        self.clock[0] += 3
        self.device.poll()
        self.assertTrue(self.online())

    def test_pairing_is_never_sent_by_the_adapter_and_only_time_limited_on_request(self):
        self.device.start()
        self.assertTrue(self.online())
        self.device.write("power", True)
        self.assertEqual(self.bridge.permit_joins, [])
        client = MqttClient(self.broker.host, self.broker.port, client_id="person")
        client.connect()
        try:
            for bad in (0, 255, 3600, True, 10.5, None):
                with self.assertRaises(ZigbeeError, msg=bad):
                    permit_join(client, "zigbee2mqtt", bad)
            permit_join(client, "zigbee2mqtt", 60)
            self.assertTrue(wait(lambda: self.bridge.permit_joins == [{"time": 60}], 2))
        finally:
            client.close()

    def test_discovery_lists_the_bridges_devices_without_publishing(self):
        before = len(self.bridge.received)
        devices = list_devices({"host": self.broker.host, "port": self.broker.port}, 2, "look")
        self.assertEqual([item["friendlyName"] for item in devices], ["living room/bulb", "sensor"])
        self.assertEqual(devices[1]["properties"], ["temperature"])
        answer = discover({"kind": "zigbee", "settings": {"host": self.broker.host, "port": self.broker.port}, "seconds": 2, "clientId": "look2"})
        self.assertEqual(len(answer["devices"]), 2)
        self.assertIn("Nothing was published", answer["note"])
        self.assertEqual(len(self.bridge.received), before)
        with self.assertRaises(ZigbeeError) as raised:
            list_devices({"host": self.broker.host, "port": self.broker.port, "baseTopic": "nobody"}, 1, "look3")
        self.assertEqual(raised.exception.reason, "no-bridge")

    def test_runs_in_its_own_worker_process(self):
        worker = adapters.create({"id": "z3", "profile": BULB, "settings": {"host": self.broker.host, "port": self.broker.port, "friendlyName": "living room/bulb"}}, client_id="hub-worker", isolated=True)
        try:
            worker.start()
            self.assertTrue(wait(lambda: (worker.poll(), worker.connection()["state"] == "online")[1], 3))
            worker.write("power", True)
            self.assertTrue(wait(lambda: (worker.poll(), (worker.reading("power") or {}).get("value") is True)[1], 3))
        finally:
            worker.stop()


if __name__ == "__main__":
    unittest.main()
