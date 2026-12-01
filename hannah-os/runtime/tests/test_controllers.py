"""UNIT and LOOPBACK tests: the WebSocket client, and the Matter and Z-Wave adapters against FAKE controller servers.

The fakes answer as python-matter-server and zwave-js-server document their
APIs. They are not those programs and there is no radio: nothing here shows
that a real Matter or Z-Wave device works. Both need hardware validation.
"""
import socket
import threading
import time
import unittest

from hannah_edge import adapters
from hannah_edge.adapters.base import AdapterError
from hannah_edge.adapters.controller_devices import MatterDevice, ZWaveDevice
from hannah_edge.controller_api import ControllerError, MatterClient, ZWaveClient
from hannah_edge.sim.controllers import FakeMatterServer, FakeZWaveServer
from hannah_edge.websocket import WebSocketClient, WebSocketError, accept_key, frame, parse_url
from tests.support import wait

LIGHT = {
    "protocol": {"adapter": "matter"},
    "points": [
        {"id": "power", "name": "Power", "kind": "actuator", "type": "boolean", "access": "read-write",
         "binding": {"state": {"attribute": "1/6/0"}, "command": {"endpoint": 1, "cluster": 6, "on": "On", "off": "Off"}}},
        {"id": "level", "name": "Brightness", "kind": "actuator", "type": "number", "range": [0, 254], "access": "read-write",
         "binding": {"state": {"attribute": "1/8/0"}, "command": {"endpoint": 1, "cluster": 8, "name": "MoveToLevelWithOnOff",
                                                                               "payload": {"level": "{value}", "transitionTime": 0, "optionsMask": 0, "optionsOverride": 0}}}},
        {"id": "temperature", "name": "Temperature", "kind": "sensor", "type": "number", "unit": "°C", "range": [-40, 80], "access": "read", "binding": {"state": {"attribute": "2/1026/0", "scale": 0.01}}},
        {"id": "setpoint", "name": "Heating setpoint", "kind": "actuator", "type": "number", "unit": "°C", "range": [7, 30], "step": 0.5, "access": "read-write",
         "binding": {"state": {"attribute": "3/513/18", "scale": 0.01}, "command": {"attribute": "3/513/18", "scale": 0.01}}},
    ],
}
SWITCH = {
    "protocol": {"adapter": "zwave"},
    "points": [
        {"id": "power", "name": "Power", "kind": "actuator", "type": "boolean", "access": "read-write",
         "binding": {"state": {"value": {"commandClass": 37, "property": "currentValue"}}, "command": {"value": {"commandClass": 37, "property": "targetValue"}}}},
        {"id": "level", "name": "Dimmer", "kind": "actuator", "type": "number", "range": [0, 99], "access": "read-write",
         "binding": {"state": {"value": {"commandClass": 38, "endpoint": 1, "property": "currentValue"}}, "command": {"value": {"commandClass": 38, "endpoint": 1, "property": "targetValue"}}}},
        {"id": "watts", "name": "Power use", "kind": "sensor", "type": "number", "unit": "W", "range": [0, 4000], "access": "read",
         "binding": {"state": {"value": {"commandClass": 50, "property": "value", "propertyKey": 66049}}}},
    ],
}


def matter_server() -> FakeMatterServer:
    server = FakeMatterServer()
    server.nodes[7] = {"available": True, "attributes": {"1/6/0": False, "1/8/0": 127, "2/1026/0": 2150, "3/513/18": 2000, "0/40/1": "Example vendor"}}
    server.nodes[8] = {"available": True, "attributes": {"1/6/0": True}}
    return server


def zwave_server(**options) -> FakeZWaveServer:
    server = FakeZWaveServer(**options)
    server.nodes[5] = {"status": 4, "values": [
        {"commandClass": 37, "endpoint": 0, "property": "currentValue", "value": False}, {"commandClass": 37, "endpoint": 0, "property": "targetValue", "value": False},
        {"commandClass": 38, "endpoint": 1, "property": "currentValue", "value": 20}, {"commandClass": 38, "endpoint": 1, "property": "targetValue", "value": 20},
        {"commandClass": 50, "endpoint": 0, "property": "value", "propertyKey": 66049, "value": 12.5}]}
    return server


class Frames(unittest.TestCase):
    def test_accept_key_and_masking_match_rfc_6455(self):
        # RFC 6455 section 1.3 and 5.7.
        self.assertEqual(accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")
        self.assertEqual(frame(0x1, b"Hello", mask=False), bytes.fromhex("810548656c6c6f"))
        self.assertEqual(frame(0x1, b"Hello", mask_key=bytes.fromhex("37fa213d")), bytes.fromhex("818537fa213d7f9f4d5158"))
        self.assertEqual(frame(0x2, b"x" * 256, mask=False)[:4], bytes.fromhex("827e0100"))
        self.assertEqual(frame(0x2, b"x" * 65536, mask=False)[:10], bytes.fromhex("827f0000000000010000"))

    def test_addresses(self):
        self.assertEqual(parse_url("ws://192.168.1.4:5580/ws"), (False, "192.168.1.4", 5580, "/ws"))
        self.assertEqual(parse_url("wss://hub.local"), (True, "hub.local", 443, "/"))
        for bad in ("http://x", "ws://", "ws://user:pw@x/", "ws://x:99999/", "ws://x/a b"):
            with self.assertRaises(WebSocketError, msg=bad):
                parse_url(bad)


class Client(unittest.TestCase):
    def setUp(self):
        self.server = matter_server()
        self.url = f"ws://127.0.0.1:{self.server.port}/ws"

    def tearDown(self):
        self.server.close()

    def connect(self, **options):
        client = WebSocketClient(self.url, timeout=1.5, **options)
        client.connect()
        return client

    def test_handshake_text_and_close(self):
        client = self.connect()
        self.assertIn("schema_version", client.receive())
        client.send_text('{"message_id": "1", "command": "get_nodes"}')
        self.assertIn('"message_id": "1"', client.receive())
        self.assertEqual(self.server.received[0]["command"], "get_nodes")  # the server unmasked it: it was masked
        client.close()
        self.assertTrue(client.closed)

    def test_pings_are_answered_and_fragments_joined(self):
        self.server.fault = "ping"
        client = self.connect()
        self.assertIn("schema_version", client.receive())
        self.assertTrue(wait(lambda: self.server.pongs == [b"are-you-there"], 2))
        client.close()
        self.server.fault = "fragmented"
        client = self.connect()
        self.assertIn("schema_version", client.receive())
        client.close()

    def test_a_server_that_breaks_the_protocol_is_refused_with_a_reason(self):
        for fault, reason in (("bad-accept", "protocol"), ("masked", "protocol"), ("binary", "protocol"), ("close", "closed"), ("silent", "timeout"), ("trickle", "timeout"), ("huge", "too-large")):
            self.server.fault = fault
            started = time.monotonic()
            with self.assertRaises(WebSocketError, msg=fault) as raised:
                client = WebSocketClient(self.url, timeout=1.0)
                client.connect()
                client.receive()
            self.assertEqual(raised.exception.reason, reason, fault)
            self.assertLess(time.monotonic() - started, 2.5, fault)
            self.assertTrue(client.closed, fault)

    def test_a_message_over_the_limit_is_refused(self):
        client = self.connect(max_message=64)
        with self.assertRaises(WebSocketError) as raised:
            client.receive()
        self.assertEqual(raised.exception.reason, "too-large")

    def test_not_a_websocket_server(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        def answer():
            connection, _ = listener.accept()
            connection.recv(4096)
            connection.sendall(b"HTTP/1.1 302 Found\r\nLocation: ws://8.8.8.8/\r\n\r\n")
            connection.close()
        threading.Thread(target=answer, daemon=True).start()
        with self.assertRaises(WebSocketError) as raised:
            WebSocketClient(f"ws://127.0.0.1:{port}/", timeout=1).connect()
        self.assertEqual(raised.exception.reason, "refused")
        listener.close()

    def test_plain_websocket_stays_on_the_local_network(self):
        with self.assertRaises(WebSocketError) as raised:
            WebSocketClient("ws://8.8.8.8:5580/ws").connect()
        self.assertEqual(raised.exception.reason, "insecure")


class MatterApi(unittest.TestCase):
    def setUp(self):
        self.server = matter_server()
        self.events = []
        self.client = MatterClient(f"ws://127.0.0.1:{self.server.port}/ws", timeout=1.5, on_event=self.events.append)
        self.client.connect()

    def tearDown(self):
        self.client.close()
        self.server.close()

    def test_lists_nodes_reads_and_commands(self):
        self.assertEqual(self.client.server_info["schema_version"], 11)
        self.assertEqual(sorted(node["node_id"] for node in self.client.get_nodes()), [7, 8])
        self.assertEqual(self.client.get_node(7)["attributes"]["0/40/1"], "Example vendor")
        self.assertEqual(self.client.read_attribute(7, "1/6/0"), False)
        self.client.device_command(7, 1, 6, "On")
        self.assertEqual(self.client.read_attribute(7, "1/6/0"), True)
        self.assertEqual(self.events[0]["event"], "attribute_updated")  # arrived while waiting for the read

    def test_a_refusal_and_a_non_json_answer_are_named(self):
        with self.assertRaises(ControllerError) as raised:
            self.client.get_node(99)
        self.assertEqual(raised.exception.reason, "refused")
        self.server.fault = "not-json"
        with self.assertRaises(ControllerError) as raised:
            self.client.get_nodes()
        self.assertEqual(raised.exception.reason, "malformed")
        self.assertFalse(self.client.connected)

    def test_something_that_is_not_a_matter_server_is_refused(self):
        other = zwave_server()
        try:
            with self.assertRaises(ControllerError) as raised:
                MatterClient(f"ws://127.0.0.1:{other.port}", timeout=1).connect()
            self.assertEqual(raised.exception.reason, "protocol")
        finally:
            other.close()


class MatterAdapter(unittest.TestCase):
    def setUp(self):
        self.server = matter_server()
        self.clock = [1000.0]
        self.device = self.make(7)

    def make(self, node):
        return MatterDevice({"id": "m1", "profile": LIGHT, "settings": {"host": "127.0.0.1", "port": self.server.port, "node": node}}, clock=lambda: self.clock[0])

    def tearDown(self):
        self.device.stop()
        self.server.close()

    def values(self):
        return {key: value["value"] for key, value in self.device.readings().items()}

    def test_reads_what_the_server_holds_and_follows_its_updates(self):
        self.device.start()
        self.assertEqual(self.device.connection()["state"], "online")
        self.assertEqual(self.values(), {"power": False, "level": 127, "temperature": 21.5, "setpoint": 20.0})
        self.server.set_attribute(7, "2/1026/0", 2210)
        self.server.set_attribute(8, "1/6/0", False)  # another node: not this device
        self.assertTrue(wait(lambda: (self.device.poll(), self.values()["temperature"] == 22.1)[1], 2))
        self.assertEqual(self.values()["power"], False)

    def test_commands_and_attribute_writes(self):
        self.device.start()
        self.device.write("power", True)
        self.device.write("level", 200)
        self.device.write("setpoint", 22.5)
        self.assertEqual(self.server.commands, [
            ("device_command", 7, 1, 6, "On", {}),
            ("device_command", 7, 1, 8, "MoveToLevelWithOnOff", {"level": 200, "transitionTime": 0, "optionsMask": 0, "optionsOverride": 0}),
            ("write_attribute", 7, "3/513/18", 2250)])
        self.assertTrue(wait(lambda: (self.device.poll(), self.values() == {"power": True, "level": 200, "temperature": 21.5, "setpoint": 22.5})[1], 2))
        self.device.refresh("power")
        self.assertIs(self.values()["power"], True)

    def test_writes_outside_the_profile_never_reach_the_server(self):
        self.device.start()
        for point, value, reason in (("temperature", 5, "not-writable"), ("level", 255, "out-of-range"), ("setpoint", 22.3, "bad-step"), ("power", "on", "bad-value"), ("identify", 1, "unknown-point")):
            with self.assertRaises(AdapterError) as raised:
                self.device.write(point, value)
            self.assertEqual(raised.exception.reason, reason)
        self.assertEqual(self.server.commands, [])

    def test_an_unavailable_node_and_an_unknown_node(self):
        self.server.nodes[7]["available"] = False
        self.device.start()
        self.assertEqual(self.device.connection()["state"], "offline")
        with self.assertRaises(AdapterError) as raised:
            self.device.write("power", True)
        self.assertEqual(raised.exception.reason, "refused")
        missing = self.make(42)
        missing.start()
        self.assertEqual((missing.connection()["state"], missing.connection()["reason"]), ("error", "unknown-node"))
        self.assertIn("Commission the device in the Matter server", missing.connection()["message"])
        missing.stop()

    def test_a_lost_server_is_retried_with_a_pause(self):
        self.device.start()
        self.server.close()
        self.assertTrue(wait(lambda: (self.device.poll(), self.device.connection()["state"] == "error")[1], 2))
        self.server = matter_server()
        self.device.settings["port"] = self.server.port
        self.device.poll()
        self.assertEqual(self.device.connection()["state"], "error")  # still pausing
        self.clock[0] += 3
        self.device.poll()
        self.assertEqual(self.device.connection()["state"], "online")


class ZWaveAdapter(unittest.TestCase):
    def setUp(self):
        self.server = zwave_server()
        self.clock = [1000.0]
        self.device = ZWaveDevice({"id": "z1", "profile": SWITCH, "settings": {"host": "127.0.0.1", "port": self.server.port, "node": 5}}, clock=lambda: self.clock[0])

    def tearDown(self):
        self.device.stop()
        self.server.close()

    def values(self):
        return {key: value["value"] for key, value in self.device.readings().items()}

    def test_schema_is_agreed_and_values_read_from_the_node_list(self):
        self.device.start()
        self.assertEqual(self.server.schema, 35)
        self.assertEqual([item["command"] for item in self.server.received], ["set_api_schema", "start_listening"])
        self.assertEqual(self.device.connection()["state"], "online")
        self.assertEqual(self.values(), {"power": False, "level": 20, "watts": 12.5})

    def test_set_value_and_the_value_updated_event(self):
        self.device.start()
        self.device.write("power", True)
        self.device.write("level", 60)
        self.assertEqual([item[2]["property"] for item in self.server.commands], ["targetValue", "targetValue"])
        self.assertEqual(self.server.commands[1], ("set_value", 5, {"commandClass": 38, "endpoint": 1, "property": "targetValue"}, 60))
        self.assertTrue(wait(lambda: (self.device.poll(), self.values() == {"power": True, "level": 60, "watts": 12.5})[1], 2))
        self.server.nodes[5]["values"][4]["value"] = 80.0
        self.device.refresh("watts")
        self.assertEqual(self.values()["watts"], 80.0)

    def test_a_failed_set_and_a_dead_node(self):
        self.server.set_status = 2
        self.device.start()
        with self.assertRaises(AdapterError) as raised:
            self.device.write("power", True)
        self.assertEqual(raised.exception.reason, "refused")
        self.server.broadcast({"type": "event", "event": {"source": "node", "event": "dead", "nodeId": 5, "args": {}}})
        self.assertTrue(wait(lambda: (self.device.poll(), self.device.connection()["state"] == "offline")[1], 2))

    def test_an_older_schema_and_one_too_new(self):
        old = zwave_server(max_schema=20)
        device = ZWaveDevice({"id": "z2", "profile": SWITCH, "settings": {"host": "127.0.0.1", "port": old.port, "node": 5}})
        try:
            device.start()
            self.assertEqual(old.schema, 20)
            device.write("power", True)  # {"success": true} answers, from before schema 29
            self.assertEqual(old.commands[0][3], True)
        finally:
            device.stop()
            old.close()
        new = zwave_server(min_schema=50, max_schema=60)
        try:
            with self.assertRaises(ControllerError) as raised:
                ZWaveClient(f"ws://127.0.0.1:{new.port}", timeout=1).connect()
            self.assertEqual(raised.exception.reason, "unsupported")
        finally:
            new.close()

    def test_runs_in_its_own_worker_process(self):
        worker = adapters.create({"id": "z3", "profile": SWITCH, "settings": {"host": "127.0.0.1", "port": self.server.port, "node": 5}}, isolated=True)
        try:
            worker.start()
            self.assertEqual(worker.connection()["state"], "online")
            worker.write("power", True)
            self.assertTrue(wait(lambda: (worker.poll(), (worker.reading("power") or {}).get("value") is True)[1], 3))
        finally:
            worker.stop()


if __name__ == "__main__":
    unittest.main()
