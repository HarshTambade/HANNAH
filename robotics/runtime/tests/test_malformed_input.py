"""Malformed answers from the server and malformed (but signed) commands.

Neither may end the control loop or the link thread: a dead link thread never
reconnects, and a dead control loop drops every command after the bad one.
"""
import http.client
import json
import threading
import unittest
from unittest import mock

from hannah_robot import link as link_module
from hannah_robot.link import LinkError, _post
from hannah_robot.protocol import sign_command
from hannah_robot.runtime import run

from .helpers import ROBOT_ID, SECRET, Bench, world

PLACES = world()["places"]


def signed(body: dict) -> dict:
    payload = json.dumps(body)
    return {"payload": payload, "sig": sign_command(SECRET, payload)}


def mission(bench: Bench, capability: str, params: dict, **overrides) -> dict:
    bench.seq += 1
    issued = int(bench.now * 1000)
    body = {"v": 1, "type": "mission", "robotId": ROBOT_ID, "missionId": f"ms_bad_{bench.seq}", "seq": bench.seq, "nonce": f"bad-{bench.seq:028x}", "capability": capability, "params": params, "issuedAt": issued, "expiresAt": issued + 20_000, "timeoutS": 60, "limits": {}}
    body.update(overrides)
    return {**signed(body), "missionId": body["missionId"]}


class MalformedCommands(unittest.TestCase):
    def test_a_bad_command_does_not_stop_the_loop_or_the_commands_after_it(self):
        bench = Bench()
        goal = {"x": PLACES["shelves"]["x"], "y": PLACES["shelves"]["y"], "tolerance": 0.25}
        bad_areas = mission(bench, "navigate_to", goal, areas={"keepIn": ["not-a-zone"]})
        good = bench.command("navigate_to", goal)
        bench.exchange(bad_areas, good)
        bench.runtime.tick(0.05)  # raised AttributeError out of the loop before the fix
        self.assertIn("command-refused", bench.events())
        self.assertEqual(bench.statuses(good["missionId"]), ["accepted"])

    def test_a_time_limit_that_is_not_a_finite_number_is_refused(self):
        for value in ("soon", float("nan"), float("inf"), -5):
            bench = Bench()
            goal = {"x": PLACES["shelves"]["x"], "y": PLACES["shelves"]["y"], "tolerance": 0.25}
            command = mission(bench, "navigate_to", goal, timeoutS=value)
            bench.exchange(command)
            bench.runtime.tick(0.05)
            self.assertEqual(bench.statuses(command["missionId"]), ["rejected"], value)
            self.assertIsNone(bench.runtime._active)


class MalformedAnswers(unittest.TestCase):
    def test_link_ok_takes_an_answer_with_bad_fields(self):
        bench = Bench()
        bench.runtime.link_ok({"commands": None, "serverTime": float("nan")})
        bench.runtime.link_ok({"commands": "x", "serverTime": True})
        bench.runtime.tick(0.05)

    def test_the_link_thread_outlives_a_bad_exchange(self):
        bench = Bench()
        answers = [[], {"commands": None}, RuntimeError("boom"), {"commands": []}]
        calls = []

        class FakeLink:
            def sync(self, body):
                calls.append(body)
                answer = answers[min(len(calls), len(answers)) - 1]
                if len(calls) >= len(answers):
                    bench.runtime.stop()
                if isinstance(answer, Exception):
                    raise answer
                return answer

        thread = threading.Thread(target=run, args=(bench.runtime, FakeLink()), kwargs={"sync_interval": 0.1})
        deadline = threading.Timer(5.0, bench.runtime.stop)
        thread.start()
        deadline.start()
        thread.join(10.0)
        deadline.cancel()
        self.assertFalse(thread.is_alive())
        # A dead link thread would have stopped after the first answer.
        self.assertGreaterEqual(len(calls), len(answers))


class FakeResponse:
    def __init__(self, data=b"", error=None):
        self._data, self._error = data, error

    def read(self):
        if self._error is not None:
            raise self._error
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class LinkPost(unittest.TestCase):
    def test_an_answer_that_is_not_an_object_is_a_link_error(self):
        with mock.patch.object(link_module.urllib.request, "urlopen", return_value=FakeResponse(b"[1, 2]")):
            with self.assertRaises(LinkError):
                _post("https://example.invalid/x", "{}", {}, 1.0)

    def test_a_truncated_answer_is_a_link_error(self):
        broken = FakeResponse(error=http.client.IncompleteRead(b"{"))
        with mock.patch.object(link_module.urllib.request, "urlopen", return_value=broken):
            with self.assertRaises(LinkError):
                _post("https://example.invalid/x", "{}", {}, 1.0)


if __name__ == "__main__":
    unittest.main()
