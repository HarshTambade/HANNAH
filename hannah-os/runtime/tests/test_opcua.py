"""UNIT and LOOPBACK tests: OPC UA binary encoding, the client and the `opcua` adapter against HANNAH's own OPC UA test server.

Not a test against any real device, PLC or vendor OPC UA server. Sign and
SignAndEncrypt are not implemented; these tests check that a server asking for
them is refused, not downgraded.
"""
import socket
import struct
import time
import unittest
import uuid

from hannah_edge import adapters
from hannah_edge import opcua as ua
from hannah_edge.adapters.base import AdapterError
from hannah_edge.adapters.opcua_device import OpcUaDevice
from hannah_edge.opcua import NodeId, OpcUaClient, OpcUaError, Reader
from hannah_edge.sim.opcua_server import OpcUaServer

PROFILE = {
    "protocol": {"adapter": "opcua"},
    "points": [
        {"id": "temperature", "name": "Temperature", "kind": "sensor", "type": "number", "unit": "°C", "range": [-40, 200], "access": "read", "binding": {"node": {"id": "ns=2;s=Boiler.Temperature"}}},
        {"id": "pressure", "name": "Pressure", "kind": "sensor", "type": "number", "unit": "bar", "range": [0, 20], "access": "read", "binding": {"node": {"id": "ns=2;i=1002", "scale": 0.01}}},
        {"id": "pump", "name": "Pump", "kind": "actuator", "type": "boolean", "access": "read-write", "binding": {"node": {"id": "ns=2;i=1001"}}},
        {"id": "setpoint", "name": "Setpoint", "kind": "actuator", "type": "number", "unit": "°C", "range": [20, 90], "step": 0.5, "access": "read-write", "binding": {"node": {"id": "ns=2;s=Boiler.Setpoint", "type": "Double"}}},
        {"id": "speed", "name": "Fan speed", "kind": "actuator", "type": "number", "range": [0, 100], "access": "read-write", "binding": {"node": {"id": "ns=2;i=1003"}}},
        {"id": "mode", "name": "Mode", "kind": "actuator", "type": "enum", "choices": ["off", "eco", "boost"], "access": "read-write", "binding": {"node": {"id": "ns=2;i=1004", "values": {"off": 0, "eco": 1, "boost": 2}}}},
        {"id": "label", "name": "Label", "kind": "sensor", "type": "text", "access": "read", "binding": {"node": {"id": "ns=2;s=Boiler.Label"}}},
    ],
}


def boiler(**options) -> OpcUaServer:
    server = OpcUaServer(**options)
    server.add("ns=2;s=Boiler.Temperature", 11, 61.25, name="Temperature")
    server.add("ns=2;i=1002", 5, 150, name="Pressure")
    server.add("ns=2;i=1001", 1, False, writable=True, name="Pump")
    server.add("ns=2;s=Boiler.Setpoint", 11, 55.0, writable=True, name="Setpoint")
    server.add("ns=2;i=1003", 7, 40, writable=True, name="Speed")
    server.add("ns=2;i=1004", 6, 1, writable=True, name="Mode")
    server.add("ns=2;s=Boiler.Label", 12, "Boiler 1", name="Label")
    return server


class Encoding(unittest.TestCase):
    def test_node_ids_parse_print_and_round_trip_in_every_encoding(self):
        guid = uuid.UUID("72962b91-fa75-4ae6-8d28-b404dc7daf63")
        cases = {"i=85": NodeId(0, 85), "ns=2;i=1001": NodeId(2, 1001), "ns=300;i=70000": NodeId(300, 70000), "ns=2;s=Boiler.Temperature": NodeId(2, "Boiler.Temperature"),
                 f"ns=1;g={guid}": NodeId(1, guid), "ns=1;b=c0ffee": NodeId(1, b"\xc0\xff\xee")}
        for text, node in cases.items():
            self.assertEqual(NodeId.parse(text), node)
            self.assertEqual(Reader(ua.nodeid(node)).nodeid(), node, text)
        self.assertEqual(str(NodeId(2, "Boiler.Temperature")), "ns=2;s=Boiler.Temperature")
        # The standard's compact forms: two-byte for ns=0 below 256, four-byte below ns 256 / id 65536.
        self.assertEqual(ua.nodeid(NodeId(0, 85)), b"\x00\x55")
        self.assertEqual(ua.nodeid(NodeId(2, 1001)), b"\x01\x02\xe9\x03")
        self.assertEqual(ua.nodeid(NodeId(0, ua.READ_REQ)), b"\x01\x00\x77\x02")
        for bad in ("", "x=1", "ns=a;i=1", "ns=70000;i=1", "i=-1", "i=99999999999", "s=", "g=not-a-guid"):
            with self.assertRaises(OpcUaError, msg=bad):
                NodeId.parse(bad)

    def test_values_of_every_writable_type_round_trip(self):
        for name, value in (("Boolean", True), ("SByte", -5), ("Byte", 200), ("Int16", -30000), ("UInt16", 65000), ("Int32", -2_000_000), ("UInt32", 4_000_000_000),
                            ("Int64", -(2 ** 40)), ("UInt64", 2 ** 50), ("Float", 21.5), ("Double", 3.141592653589793), ("String", "grüße")):
            result = Reader(ua.datavalue(ua.TYPES[name], value)).datavalue()
            self.assertEqual((result["type"], result["value"]), (ua.TYPES[name], value), name)
        with self.assertRaises(OpcUaError):
            ua.variant(ua.TYPES["Byte"], 300)

    def test_strings_arrays_and_nested_values_decode(self):
        self.assertEqual(Reader(ua.string(None)).string(), None)
        self.assertEqual(Reader(ua.localized_text("Pump", "en")).localized_text(), {"locale": "en", "text": "Pump"})
        array = bytes((0x80 | 6,)) + ua.i32(3) + struct.pack("<3i", 1, 2, 3)
        self.assertEqual(Reader(array).variant(), (6, [1, 2, 3]))
        nested = bytes((24,)) + ua.variant(11, 2.5)
        self.assertEqual(Reader(nested).variant(), (24, (11, 2.5)))
        bad = Reader(ua.u32(0x80340000))
        self.assertEqual(bad.u32(), 0x80340000)
        self.assertEqual(ua.status_name(0x80340000), "BadNodeIdUnknown")

    def test_cut_short_or_impossible_answers_raise_malformed_never_crash(self):
        samples = [("string", ua.string("hello")), ("nodeid", ua.nodeid(NodeId(2, "x"))), ("datavalue", ua.datavalue(11, 1.0)),
                   ("localized_text", ua.localized_text("t", "en")), ("endpoint", ua.endpoint_description("opc.tcp://x:1", 1, ua.NONE_POLICY, [("a", 0)]))]
        for method, sample in samples:
            for cut in range(len(sample)):
                with self.assertRaises(OpcUaError, msg=(method, cut)) as raised:
                    getattr(Reader(sample[:cut]), method)()
                self.assertEqual(raised.exception.reason, "malformed")
        for method, hostile in (("string", ua.i32(2_000_000_000) + b"x"), ("string", ua.i32(-7)), ("variant", bytes((0x80 | 6,)) + ua.i32(5_000_000)),
                                ("variant", bytes((63,))), ("nodeid", b"\x09"), ("nodeid", b"\x83\x00\x00"), ("string", ua.i32(2) + b"\xff\xfe")):
            with self.assertRaises(OpcUaError, msg=hostile) as raised:
                getattr(Reader(hostile), method)()
            self.assertEqual(raised.exception.reason, "malformed")
        deep = bytes((24,)) * 50 + ua.variant(11, 1.0)
        with self.assertRaises(OpcUaError):
            Reader(deep).variant()

    def test_only_a_none_endpoint_with_anonymous_sign_in_is_chosen(self):
        def endpoint(mode, policy, tokens):
            return Reader(ua.endpoint_description("opc.tcp://x:4840", mode, policy, tokens)).endpoint()
        secure = "http://opcfoundation.org/UA/SecurityPolicy#Basic256Sha256"
        chosen, policy_id = ua.choose_endpoint([endpoint(3, secure, [("a", 0)]), endpoint(1, ua.NONE_POLICY, [("u", 1), ("anon", 0)])])
        self.assertEqual((chosen["mode"], policy_id), (1, "anon"))
        with self.assertRaises(OpcUaError) as raised:
            ua.choose_endpoint([endpoint(2, secure, [("a", 0)]), endpoint(3, secure, [("a", 0)])])
        self.assertEqual(raised.exception.reason, "security-required")
        self.assertIn("Basic256Sha256", str(raised.exception))
        with self.assertRaises(OpcUaError) as raised:
            ua.choose_endpoint([endpoint(1, ua.NONE_POLICY, [("u", 1)])])
        self.assertEqual(raised.exception.reason, "auth-required")


class ClientAndServer(unittest.TestCase):
    def setUp(self):
        self.server = boiler()
        self.client = OpcUaClient(self.server.host, self.server.port, "/hannah", timeout=1.5)

    def tearDown(self):
        self.client.close()
        self.server.close()

    def test_the_whole_conversation_in_order(self):
        self.client.connect()
        self.assertTrue(self.client.connected)
        self.client.close()
        self.assertFalse(self.client.connected)
        time.sleep(0.2)
        self.assertEqual(self.server.requests[:5], ["Hello", "OpenSecureChannel", "GetEndpoints", "CreateSession", "ActivateSession"])
        self.assertEqual(self.server.requests[5:], ["CloseSession", "CloseSecureChannel"])

    def test_reads_numeric_and_string_node_ids_and_writes_values(self):
        self.client.connect()
        results = self.client.read(["ns=2;s=Boiler.Temperature", "ns=2;i=1001", "ns=2;s=Boiler.Label", "ns=2;i=4040"])
        self.assertEqual([(item["type"], item["value"]) for item in results[:3]], [(11, 61.25), (1, False), (12, "Boiler 1")])
        self.assertEqual(ua.status_name(results[3]["status"]), "BadNodeIdUnknown")
        self.client.write("ns=2;i=1001", "Boolean", True)
        self.client.write("ns=2;s=Boiler.Setpoint", "Double", 62.5)
        self.assertEqual([item["value"] for item in self.client.read(["ns=2;i=1001", "ns=2;s=Boiler.Setpoint"])], [True, 62.5])

    def test_a_refused_write_says_why_and_keeps_the_session(self):
        self.client.connect()
        for node, kind, value, name in (("ns=2;s=Boiler.Temperature", "Double", 1.0, "BadNotWritable"), ("ns=2;i=1001", "Int32", 1, "BadTypeMismatch"), ("ns=2;i=999", "Boolean", True, "BadNodeIdUnknown")):
            with self.assertRaises(OpcUaError) as raised:
                self.client.write(node, kind, value)
            self.assertEqual(raised.exception.reason, "refused")
            self.assertIn(name, str(raised.exception))
        self.assertTrue(self.client.connected)
        with self.assertRaises(OpcUaError):
            self.client.write("ns=2;i=1001", "DateTime", 1)

    def test_browse_lists_a_nodes_children(self):
        self.client.connect()
        children = {item["name"]: item for item in self.client.browse("i=85")}
        self.assertIn("Pump", children)
        self.assertEqual(children["Pump"]["node"], NodeId(2, 1001))
        self.assertEqual(children["Temperature"]["node"], NodeId(2, "Boiler.Temperature"))
        with self.assertRaises(OpcUaError) as raised:
            self.client.browse("ns=9;i=9")
        self.assertIn("BadNodeIdUnknown", str(raised.exception))

    def test_an_answer_split_into_many_chunks_is_put_back_together(self):
        self.server.chunk_size = 24
        self.client.connect()
        self.assertEqual(self.client.read(["ns=2;s=Boiler.Label"])[0]["value"], "Boiler 1")

    def test_too_many_chunks_or_too_large_a_message_is_refused(self):
        self.server.chunk_size = 16
        small = OpcUaClient(self.server.host, self.server.port, "/hannah", timeout=1.5, max_chunks=4)
        with self.assertRaises(OpcUaError) as raised:
            small.connect()
        self.assertEqual(raised.exception.reason, "too-large")
        self.assertFalse(small.connected)

    def test_a_server_that_wants_signing_or_encryption_is_refused_not_downgraded(self):
        self.server.fault = "secure-only"
        with self.assertRaises(OpcUaError) as raised:
            self.client.connect()
        self.assertEqual(raised.exception.reason, "security-required")
        self.assertNotIn("CreateSession", self.server.requests)
        self.server.fault = "no-anonymous"
        with self.assertRaises(OpcUaError) as raised:
            self.client.connect()
        self.assertEqual(raised.exception.reason, "auth-required")
        self.server.fault = "err"
        with self.assertRaises(OpcUaError) as raised:
            self.client.connect()
        self.assertEqual(raised.exception.reason, "security-required")
        self.assertIn("BadSecurityPolicyRejected", str(raised.exception))

    def test_broken_silent_and_slow_servers_are_named_errors(self):
        for fault, reason in (("truncate", "malformed"), ("garbage", "protocol"), ("huge-chunk", "too-large"), ("silent", "timeout"), ("trickle", "timeout"), ("service-fault", "bad-status"), ("wrong-count", "malformed")):
            self.client.connect()
            self.server.fault = fault
            started = time.monotonic()
            with self.assertRaises(OpcUaError, msg=fault) as raised:
                self.client.read(["ns=2;s=Boiler.Temperature", "ns=2;i=1001"])
            self.assertEqual(raised.exception.reason, reason, fault)
            self.assertLess(time.monotonic() - started, 3.0, fault)
            if reason != "bad-status":
                self.assertFalse(self.client.connected, fault)
            self.server.fault = None
            self.client.close()

    def test_nothing_unencrypted_leaves_the_local_network(self):
        client = OpcUaClient("8.8.8.8", 4840)
        with self.assertRaises(OpcUaError) as raised:
            client.connect()
        self.assertEqual(raised.exception.reason, "insecure")
        with self.assertRaises(OpcUaError):
            OpcUaClient("127.0.0.1", 4840, "/bad path")

    def test_an_unreachable_server_is_named(self):
        spare = socket.socket()
        spare.bind(("127.0.0.1", 0))
        port = spare.getsockname()[1]
        spare.close()
        with self.assertRaises(OpcUaError) as raised:
            OpcUaClient("127.0.0.1", port, timeout=1).connect()
        self.assertEqual(raised.exception.reason, "unreachable")


class Adapter(unittest.TestCase):
    def setUp(self):
        self.server = boiler()
        self.clock = [1000.0]
        self.device = OpcUaDevice({"id": "b1", "profile": PROFILE, "settings": {"host": self.server.host, "port": self.server.port, "path": "/hannah"}, "pollS": 1}, clock=lambda: self.clock[0])

    def tearDown(self):
        self.device.stop()
        self.server.close()

    def values(self):
        return {key: value["value"] for key, value in self.device.readings().items()}

    def test_points_are_read_in_one_request_and_scaled(self):
        self.device.start()
        self.assertEqual(self.device.connection()["state"], "online")
        self.assertEqual(self.values(), {"temperature": 61.25, "pressure": 1.5, "pump": False, "setpoint": 55.0, "speed": 40, "mode": "eco", "label": "Boiler 1"})
        self.assertEqual(sum(1 for item in self.server.requests if isinstance(item, tuple) and item[0] == "Read"), 1)

    def test_writes_use_the_nodes_type_and_read_back(self):
        self.device.start()
        self.device.write("pump", True)
        self.device.write("setpoint", 62.5)
        self.device.write("speed", 75)
        self.device.write("mode", "boost")
        for point in ("pump", "setpoint", "speed", "mode"):
            self.assertTrue(self.device.has_feedback(point))
            self.device.refresh(point)
        self.assertEqual({key: self.values()[key] for key in ("pump", "setpoint", "speed", "mode")}, {"pump": True, "setpoint": 62.5, "speed": 75, "mode": "boost"})
        writes = [item for item in self.server.requests if isinstance(item, tuple) and item[0] == "Write"]
        self.assertEqual([(item[1], item[2]) for item in writes], [("ns=2;i=1001", 1), ("ns=2;s=Boiler.Setpoint", 11), ("ns=2;i=1003", 7), ("ns=2;i=1004", 6)])

    def test_a_write_outside_the_profile_never_reaches_the_server(self):
        self.device.start()
        before = len(self.server.requests)
        for point, value, reason in (("temperature", 10, "not-writable"), ("setpoint", 95, "out-of-range"), ("setpoint", 60.2, "bad-step"), ("mode", "turbo", "bad-value"), ("valve", 1, "unknown-point")):
            with self.assertRaises(AdapterError) as raised:
                self.device.write(point, value)
            self.assertEqual(raised.exception.reason, reason, point)
        self.assertEqual(len(self.server.requests), before)

    def test_a_server_refusal_is_reported_and_the_connection_kept(self):
        self.device.start()
        self.server.nodes[NodeId(2, 1001)]["writable"] = False
        with self.assertRaises(AdapterError) as raised:
            self.device.write("pump", True)
        self.assertEqual(raised.exception.reason, "refused")
        self.assertEqual(self.device.connection()["state"], "online")

    def test_one_bad_node_is_partial_and_a_lost_server_is_retried(self):
        del self.server.nodes[NodeId(2, "Boiler.Label")]
        self.device.start()
        state = self.device.connection()
        self.assertEqual((state["state"], state["reason"]), ("online", "partial"))
        self.assertIn("BadNodeIdUnknown", state["message"])
        self.server.fault = "silent"
        self.clock[0] += 2
        self.device.poll()
        self.assertEqual((self.device.connection()["state"], self.device.connection()["reason"]), ("error", "timeout"))
        self.server.fault = None
        self.clock[0] += 3
        self.device.poll()
        self.assertEqual(self.device.connection()["state"], "online")

    def test_a_secure_only_server_leaves_the_device_in_error_with_the_reason(self):
        self.server.fault = "secure-only"
        self.device.start()
        state = self.device.connection()
        self.assertEqual((state["state"], state["reason"]), ("error", "security-required"))
        self.assertIn("SecurityPolicy None only", state["message"])

    def test_it_runs_in_its_own_worker_process(self):
        worker = adapters.create({"id": "b2", "profile": PROFILE, "settings": {"host": self.server.host, "port": self.server.port, "path": "/hannah"}, "pollS": 1}, isolated=True)
        try:
            worker.start()
            self.assertEqual(worker.connection()["state"], "online")
            self.assertEqual(worker.reading("temperature")["value"], 61.25)
            worker.write("pump", True)
            worker.refresh("pump")
            self.assertIs(worker.reading("pump")["value"], True)
        finally:
            worker.stop()


if __name__ == "__main__":
    unittest.main()
