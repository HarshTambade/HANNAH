"""Malformed or slow input from the network must be refused cleanly, never crash or hold the hub."""
from __future__ import annotations

import json
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from hannah_edge import wire_mqtt as wire
from hannah_edge.adapters.base import decode
from hannah_edge.hub import Hub
from hannah_edge.link import LinkError, _post
from hannah_edge.modbus import ModbusClient, ModbusError
from hannah_edge.mqtt import MAX_INCOMING, MqttClient
from hannah_edge.sim.broker import Broker
from tests.support import HUB, SECRET, wait


class OneShotModbus:
    """Accepts one connection and answers the first request with `answer(transaction)`, `gap` seconds per byte."""

    def __init__(self, answer, gap: float = 0.0):
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(1)
        self.port = self._server.getsockname()[1]
        self._answer, self._gap = answer, gap
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        connection, _ = self._server.accept()
        try:
            request = connection.recv(64)
            data = self._answer(request[:2])
            if self._gap:
                for byte in data:
                    connection.sendall(bytes((byte,)))
                    time.sleep(self._gap)
            else:
                connection.sendall(data)
            time.sleep(1.0)
        except OSError:
            pass
        finally:
            connection.close()

    def close(self):
        self._server.close()


class ModbusAnswers(unittest.TestCase):
    def test_an_answer_with_no_data_is_a_protocol_error_not_an_index_error(self):
        server = OneShotModbus(lambda transaction: transaction + b"\x00\x00\x00\x02\x01\x03")
        self.addCleanup(server.close)
        client = ModbusClient("127.0.0.1", server.port, timeout=1.0)
        client.connect()
        self.addCleanup(client.close)
        with self.assertRaises(ModbusError) as caught:
            client.read("holding", 0, 2)
        self.assertEqual(caught.exception.reason, "protocol")

    def test_the_timeout_bounds_the_whole_answer_not_each_byte(self):
        # Every byte arrives inside the per-read timeout; the whole answer would take ~3.3 s.
        server = OneShotModbus(lambda transaction: transaction + b"\x00\x00\x00\x07\x01\x03\x04\x00\x01\x00\x02", gap=0.3)
        self.addCleanup(server.close)
        client = ModbusClient("127.0.0.1", server.port, timeout=0.8)
        client.connect()
        self.addCleanup(client.close)
        started = time.monotonic()
        with self.assertRaises(ModbusError) as caught:
            client.read("holding", 0, 2)
        self.assertEqual(caught.exception.reason, "timeout")
        self.assertLess(time.monotonic() - started, 1.6)
        self.assertFalse(client.connected)


class MqttPackets(unittest.TestCase):
    def test_truncated_packets_raise_wire_errors_not_struct_errors(self):
        for parse, body in (
            (wire.parse_subscribe, b""),
            (wire.parse_subscribe, b"\x00"),
            (wire.parse_unsubscribe, b"\x00"),
            # CONNECT with the will flag, a will topic and no will length
            (wire.parse_connect, b"\x00\x04MQTT\x04\x04\x00\x3c\x00\x00\x00\x01t"),
            # ... and with a will length longer than the packet
            (wire.parse_connect, b"\x00\x04MQTT\x04\x04\x00\x3c\x00\x00\x00\x01t\x00\x09ab"),
        ):
            with self.subTest(parse=parse.__name__, body=body):
                with self.assertRaises(wire.WireError):
                    parse(body)

    def test_the_client_refuses_an_oversized_packet_from_its_announced_length(self):
        reader = wire.Reader(MAX_INCOMING)
        header = bytes((wire.PUBLISH << 4,)) + wire._length(MAX_INCOMING + 1)
        with self.assertRaises(wire.WireError):
            reader.feed(header)  # refused before any of the body is buffered
        self.assertEqual(wire.Reader(MAX_INCOMING).feed(wire.publish("a", b"x" * 1000)), [(wire.PUBLISH, 0, wire._text("a") + b"x" * 1000)])

    def test_a_fault_in_on_message_does_not_leave_a_connection_no_one_reads(self):
        broker = Broker()
        self.addCleanup(broker.close)
        heard = []

        def on_message(_topic, payload, _retained):
            if payload == b"boom":
                raise RuntimeError("a fault in the adapter")
            heard.append(payload)

        client = MqttClient(broker.host, broker.port, client_id="robust", on_message=on_message)
        client.connect()
        self.addCleanup(client.close)
        client.subscribe(["t"])
        broker.route("t", b"boom")
        broker.route("t", b"after")
        self.assertTrue(wait(lambda: heard == [b"after"], 3.0))
        self.assertTrue(client.connected)

    def test_a_huge_json_integer_is_rejected_not_an_overflow(self):
        self.assertEqual(decode({"type": "number"}, 10 ** 400, {"scale": 0.1}), (False, None))
        self.assertEqual(decode({"type": "number"}, 10 ** 400, {"offset": 0.5}), (False, None))
        self.assertEqual(decode({"type": "number"}, 215, {"scale": 0.1}), (True, 21.5))


class Answer(BaseHTTPRequestHandler):
    status, body = 200, b"[]"

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(type(self).body)))
        self.end_headers()
        self.wfile.write(type(self).body)

    def log_message(self, *_args):
        pass


class ServerAnswers(unittest.TestCase):
    def serve(self, status, body):
        handler = type("Handler", (Answer,), {"status": status, "body": body})
        server = HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/x"

    def test_an_answer_that_is_not_an_object_is_a_link_error(self):
        for status, body in ((200, b"[]"), (200, b"5"), (500, b"[1, 2]"), (403, b'"no"')):
            with self.subTest(status=status, body=body):
                with self.assertRaises(LinkError):
                    _post(self.serve(status, body), "{}", {}, 3.0)

    def test_a_redirect_is_never_followed(self):
        # urllib would repeat the request, signed headers included, wherever a 302 points (http:// too).
        seen = []

        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.command, self.path))
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with self.assertRaises(LinkError) as raised:
            _post(f"http://127.0.0.1:{server.server_address[1]}/x", "{}", {"X-Hannah-Signature": "s"}, 3.0)
        self.assertEqual(raised.exception.status, 302)
        self.assertEqual(seen, [("POST", "/x")])

    def test_the_hub_survives_odd_fields_in_a_server_answer(self):
        class OddLink:
            def __init__(self, answer):
                self.answer = answer

            def sync(self, _body):
                return self.answer

        with tempfile.TemporaryDirectory() as state:
            hub = Hub(HUB, SECRET, state)
            try:
                for answer in ({"received": [{"key": 1}, ["x"]]}, {"received": "abc", "commands": 5}, {"commands": {"a": 1}}):
                    with self.subTest(answer=json.dumps(answer)):
                        hub.link = OddLink(answer)
                        self.assertTrue(hub.exchange())
            finally:
                hub.close()


if __name__ == "__main__":
    unittest.main()
