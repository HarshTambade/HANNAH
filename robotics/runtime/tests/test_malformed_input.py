"""Malformed answers from the server and malformed (but signed) commands.

Neither may end the control loop or the link thread: a dead link thread never
reconnects, and a dead control loop drops every command after the bad one.
"""
import http.client
import json
import os
import tempfile
import threading
import unittest
from unittest import mock

from hannah_robot import link as link_module
from hannah_robot.link import LinkError, _post
from hannah_robot.blackbox.uploader import Uploader
from hannah_robot.protocol import CommandGuard, sign_command
from hannah_robot.resources import ResourceReportReader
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


class NonFiniteNumbers(unittest.TestCase):
    """Python's json reads NaN and Infinity, and both compare false with every bound."""

    def test_a_manual_command_with_a_speed_that_is_not_a_number_holds_the_robot(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            bench = Bench()
            bench.exchange(bench.mode("manual", session="to_1", max_linear=0.2))
            bench.run(0.1)
            for seq in range(1, 11):
                bench.runtime.link_ok({"commands": [bench.teleop("to_1", seq, value, value)]})
                bench.now += 0.05
                bench.runtime.tick(0.05)
            self.assertAlmostEqual(bench.sim.travelled, 0.0, places=6, msg=value)
            teleop = bench.state()["teleop"]
            self.assertTrue(teleop["holding"], value)
            self.assertEqual(teleop["reason"], "the command has no valid speeds")

    def test_a_command_that_never_expires_is_refused(self):
        guard = CommandGuard(SECRET, ROBOT_ID)
        now = 1_800_000_000_000
        base = {"v": 1, "robotId": ROBOT_ID, "missionId": "ms_forever", "nonce": "n" * 32, "issuedAt": now}
        mission_body = {**base, "type": "mission", "seq": 1, "capability": "navigate_to", "params": {}, "expiresAt": float("inf")}
        self.assertEqual(guard.check(*signed(mission_body).values(), now).reason, "malformed")
        self.assertEqual(guard.check(*signed({**mission_body, "seq": float("nan"), "expiresAt": now + 1000}).values(), now).reason, "malformed")
        teleop = {"v": 1, "type": "teleop", "robotId": ROBOT_ID, "session": "to_1", "seq": 1, "expiresAt": float("nan")}
        self.assertEqual(guard.check(*signed(teleop).values(), now).reason, "malformed")


class GuardState(unittest.TestCase):
    def test_a_state_file_that_is_not_an_object_closes_the_window(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "guard.json")
            for text in ("[]", '{"lastSeq": null}'):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(text)
                guard = CommandGuard(SECRET, ROBOT_ID, path)
                self.assertEqual(guard.saved_mode, "safety_stop", text)
                self.assertGreater(guard.last_seq, 2**60, text)

    def test_the_newest_missions_are_the_ones_kept_on_disk(self):
        now = 1_800_000_000_000
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "guard.json")
            guard = CommandGuard(SECRET, ROBOT_ID, path)
            # Ids that sort in the opposite order to their arrival: the last one sorts first.
            for seq in range(1, 206):
                body = {"v": 1, "type": "mission", "robotId": ROBOT_ID, "missionId": f"ms_{1000 - seq:04d}", "seq": seq, "nonce": f"{seq:032x}", "issuedAt": now, "expiresAt": now + 20_000}
                self.assertTrue(guard.check(*signed(body).values(), now).ok)
            restarted = CommandGuard(SECRET, ROBOT_ID, path)
            cancel = {"v": 1, "type": "cancel", "robotId": ROBOT_ID, "missionId": f"ms_{1000 - 205:04d}", "issuedAt": now}
            self.assertTrue(restarted.check(*signed(cancel).values(), now).ok, "the newest mission is still known after a restart")


class LinkThreadAfterASuccessfulSync(unittest.TestCase):
    def test_a_failing_black_box_upload_never_sends_the_reports_twice(self):
        bench = Bench()
        bench.exchange(bench.command("navigate_to", {"x": PLACES["shelves"]["x"], "y": PLACES["shelves"]["y"], "tolerance": 0.25}))
        bench.runtime.tick(0.05)
        bodies = []

        class FakeLink:
            def sync(self, body):
                bodies.append(body)
                if len(bodies) >= 3:
                    bench.runtime.stop()
                return {"commands": []}

        class BrokenUploader:
            def observe(self, *args):
                raise RuntimeError("boom")

            def maybe_upload(self, link):
                raise AssertionError("not reached")

        thread = threading.Thread(target=run, args=(bench.runtime, FakeLink()), kwargs={"sync_interval": 0.1, "uploader": BrokenUploader()})
        deadline = threading.Timer(5.0, bench.runtime.stop)
        thread.start()
        deadline.start()
        thread.join(10.0)
        deadline.cancel()
        self.assertFalse(thread.is_alive())
        accepted = [report for body in bodies for report in body["reports"] if report["status"] == "accepted"]
        self.assertEqual(len(accepted), 1, "a report the server already has is not sent again")

    def test_a_malformed_resource_report_does_not_cost_the_exchange_its_reports(self):
        bench = Bench()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "latest.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"schema": "hannah.edge-resources.v1", "report_id": "r1", "snapshot": None}, handle)
            bench.runtime.resources = ResourceReportReader(path, clock=lambda: bench.now)
            bench.exchange(bench.command("navigate_to", {"x": PLACES["shelves"]["x"], "y": PLACES["shelves"]["y"], "tolerance": 0.25}))
            bench.runtime.tick(0.05)
            body = bench.runtime.outbox()
            self.assertNotIn("resources", body)
            self.assertIn("accepted", [report["status"] for report in body["reports"]])

    def test_an_answer_without_a_segment_object_is_taken(self):
        class FakeRecorder:
            directory = tempfile.gettempdir()
            marked = []

            def mark_uploaded(self, ids):
                self.marked.extend(ids)

        uploader = Uploader.__new__(Uploader)
        uploader.recorder, uploader.policy, uploader._uploaded = FakeRecorder(), {}, set()
        uploader.log = lambda *args, **fields: None
        uploader.apply({"segment": {"id": "seg_1"}}, {"accepted": ["ev_1"], "segment": None})
        self.assertEqual(FakeRecorder.marked, ["ev_1"])
        self.assertEqual(uploader._uploaded, set())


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
