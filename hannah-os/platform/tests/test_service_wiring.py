"""The Intelligence Service methods that tie the Desktop Alpha parts together.

The global pause stops planning and running; "continue my X" is answered from
memory; the first run is recorded for the desktop session; local latency,
voice language and speed, memory search, and the assistant/context methods
reach the code that implements them.
"""
import os
import stat
import tempfile
import unittest
from unittest import mock

import _util  # noqa: F401  (puts hannah_os on the path)
from fakes import Env
from hannah_os import rpc
from hannah_os.intelligence import server
from hannah_os.intelligence.server import handlers


class ServiceWiringTest(unittest.TestCase):
    def setUp(self):
        self.env = Env({})
        self.state = tempfile.mkdtemp(prefix="hos-state")
        self.pause_file = os.path.join(self.state, "hannah", "assistant-paused.json")
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.state, "HANNAH_OS_PAUSE_FILE": self.pause_file})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.table = handlers(self.env.intelligence, self.env.memory)
        self.ctx = rpc.Context(peer=rpc.PeerCredentials(os.getuid(), os.getgid(), os.getpid()), server=None)

    def tearDown(self):
        self.env.close()

    def call(self, method, params=None):
        return self.table[method](self.ctx, params or {})

    def refused(self, method, params):
        with self.assertRaises(rpc.RpcError) as caught:
            self.call(method, params)
        self.assertEqual(caught.exception.code, "refused", method)
        return caught.exception

    def test_the_pause_stops_planning_and_running_until_resumed(self):
        self.assertFalse(self.call("assistant.status")["paused"])
        state = self.call("assistant.pause", {"paused": True, "reason": "presenting"})
        self.assertTrue(state["paused"])
        self.assertTrue(os.path.exists(self.pause_file))
        error = self.refused("intelligence.ask", {"text": "open the files app"})
        self.assertIn("presenting", error.message)
        self.refused("intelligence.approve", {"plan_id": "p1", "plan_hash": "h"})
        self.refused("intelligence.run_scheduled", {"name": "morning"})
        self.refused("apps.plan", {"op": "launch", "desktop_id": "vlc.desktop"})
        self.assertEqual(self.env.broker.runs, [], "nothing reached the broker while paused")
        self.assertFalse(self.call("assistant.pause", {"paused": False})["paused"])
        plan = self.call("apps.plan", {"op": "launch", "desktop_id": "vlc.desktop"})
        self.assertEqual(plan["status"], "proposed")

    def test_an_unreadable_pause_file_still_counts_as_paused(self):
        os.makedirs(self.pause_file)   # a directory where the file should be: fail closed
        self.refused("intelligence.ask", {"text": "open the files app"})

    def test_continue_my_x_is_answered_from_memory_and_plans_nothing(self):
        self.env.memory.remember("Rover project: next step is wiring the lidar driver", "project", "default", source="user")
        answer = self.call("intelligence.ask", {"text": "continue my rover project"})
        self.assertIn("continuation", answer)
        self.assertEqual((answer["steps"], answer["status"], answer["needsApproval"]), ([], "answered", False))
        self.assertRegex(answer["hash"], r"^[0-9a-f]{64}$")
        self.assertEqual(answer["report"], answer["answer"])
        self.assertIn("lidar", answer["answer"])
        nothing = self.call("intelligence.ask", {"text": "continue my thesis"})
        self.assertFalse(nothing["continuation"]["found"])
        self.assertIn("don't have anything stored", nothing["answer"])

    def test_first_run_is_recorded_for_the_desktop_session(self):
        self.assertEqual(self.call("firstrun.complete"), {"done": True})
        marker = os.path.join(self.state, "hannah", "firstrun.done")
        self.assertTrue(os.path.isfile(marker))
        self.assertEqual(stat.S_IMODE(os.stat(marker).st_mode), 0o600)
        self.assertEqual(self.call("firstrun.complete"), {"done": True}, "running it again is harmless")

    def test_latency_is_measured_only_on_this_computer(self):
        for endpoint in ("http://10.0.0.5:11434/v1", "https://example.com/v1", "http://127.0.0.1.evil.com/v1", "file:///etc/passwd"):
            with self.assertRaises(rpc.RpcError) as caught:
                self.call("models.measure_latency", {"endpoint": endpoint, "model": "qwen3:8b"})
            self.assertEqual(caught.exception.code, "invalid-params", endpoint)
        with mock.patch.object(server.local_models, "measure_latency", return_value={"status": "measured", "latencyMs": 812}) as measured:
            self.assertEqual(self.call("models.measure_latency", {"endpoint": "http://127.0.0.1:11434/v1", "model": "qwen3:8b"})["latencyMs"], 812)
        measured.assert_called_once_with("http://127.0.0.1:11434/v1", "qwen3:8b")

    def test_speak_passes_language_and_speed_to_the_voice(self):
        with mock.patch.object(self.env.intelligence.voice, "speak", return_value={"audio": ""}) as speak:
            self.call("intelligence.speak", {"text": "Namaste, kaise ho?", "language": "hinglish", "speed": 1.1})
        speak.assert_called_once_with("Namaste, kaise ho?", None, "hinglish", 1.1)
        with self.assertRaises(rpc.RpcError) as caught:
            self.call("intelligence.speak", {"text": "hi", "speed": "fast"})
        self.assertEqual(caught.exception.code, "bad-request")

    def test_memory_list_searches(self):
        self.env.memory.remember("Prefers dark mode", "preference", "default", source="user")
        self.env.memory.remember("Rover uses a lidar", "project", "default", source="user")
        found = self.call("memory.list", {"search": "lidar"})["memories"]
        self.assertEqual([item["text"] for item in found], ["Rover uses a lidar"])
        self.assertEqual(len(self.call("memory.list")["memories"]), 2)

    def test_context_sharing_is_off_by_default_and_switchable(self):
        self.assertFalse(self.call("context.status")["enabled"])
        self.assertTrue(self.call("context.set", {"enabled": True})["enabled"])
        self.assertTrue(self.call("context.status")["enabled"])
        with self.assertRaises(rpc.RpcError) as caught:
            self.call("context.set", {"enabled": True, "sources": ["microphone"]})
        self.assertEqual(caught.exception.code, "invalid-params")
        self.assertFalse(self.call("context.set", {"enabled": False})["enabled"])

    def test_every_new_method_is_in_the_published_api(self):
        from hannah_os import api
        for method in ("models.measure_latency", "firstrun.complete", "assistant.pause", "context.set"):
            self.assertIn(method, api.INTELLIGENCE_METHODS)


if __name__ == "__main__":
    unittest.main()
