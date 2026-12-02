"""The global assistant pause: its state file, and `hannah-os assistant pause|resume|status`."""
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from fakes import Env
from hannah_os import cli
from hannah_os.intelligence import pause
from hannah_os.intelligence.link import BrokerLink


class PauseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "state", "hannah", "assistant-paused.json")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_pause_resume_status_and_permissions(self):
        self.assertFalse(pause.is_paused(self.path))
        pause.check(self.path)                       # not paused: no error
        state = pause.pause("in a meeting\x07", self.path, now=1000.0)
        self.assertEqual((state["paused"], state["reason"], state["since"], state["by"]), (True, "in a meeting", 1000.0, "user"))
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(self.path)).st_mode & 0o777, 0o700)
        self.assertTrue(pause.is_paused(self.path))
        with self.assertRaises(pause.AssistantPaused) as caught:
            pause.check(self.path)
        self.assertIn("in a meeting", str(caught.exception))
        self.assertEqual(caught.exception.code, "paused")
        pause.pause(None, self.path)                 # pausing again just replaces the reason
        self.assertIsNone(pause.status(self.path)["reason"])
        self.assertFalse(pause.resume(self.path)["paused"])
        self.assertFalse(os.path.exists(self.path))
        self.assertFalse(pause.resume(self.path)["paused"])   # resuming twice is fine
        self.assertEqual([name for name in os.listdir(os.path.dirname(self.path))], [])   # no temp files left

    def test_the_check_fails_closed(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as handle:
            handle.write("{not json")
        self.assertTrue(pause.is_paused(self.path))
        self.assertIn("can't be read", pause.status(self.path)["reason"])
        os.unlink(self.path)
        os.symlink(os.path.join(self.tmp, "elsewhere"), self.path)    # a dangling link still counts, and isn't followed
        self.assertTrue(pause.is_paused(self.path))
        os.unlink(self.path)
        os.mkdir(self.path)
        self.assertTrue(pause.is_paused(self.path))

    def test_default_path_is_the_users_state_directory(self):
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "/home/x/.local/state"}, clear=False):
            os.environ.pop("HANNAH_OS_PAUSE_FILE", None)
            self.assertEqual(pause.default_path(), "/home/x/.local/state/hannah/assistant-paused.json")
        with mock.patch.dict(os.environ, {"HANNAH_OS_PAUSE_FILE": self.path}):
            self.assertEqual(pause.default_path(), self.path)

    def test_long_reasons_are_cut(self):
        self.assertEqual(len(pause.pause("x" * 1000, self.path)["reason"]), pause.MAX_REASON)


class AssistantCliTest(unittest.TestCase):
    """The pause commands; the service isn't needed (no Backend is made)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "hannah", "assistant-paused.json")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_cli(self, argv):
        out = io.StringIO()
        with mock.patch.object(cli, "Backend", side_effect=AssertionError("no service needed")):
            code = cli.main(argv, out=out, pause_path=self.path)
        return code, out.getvalue()

    def test_pause_status_resume_text_and_json(self):
        self.assertEqual(self.run_cli(["assistant", "status"]), (0, "HANNAH is running.\n"))
        code, out = self.run_cli(["assistant", "pause", "--reason", "presenting"])
        self.assertEqual(code, 0)
        self.assertIn("HANNAH is paused (presenting)", out)
        code, out = self.run_cli(["assistant", "status", "--json"])
        state = json.loads(out)
        self.assertEqual((code, state["paused"], state["reason"], state["path"]), (0, True, "presenting", self.path))
        code, out = self.run_cli(["--json", "assistant", "resume"])
        self.assertEqual((code, json.loads(out)["paused"]), (0, False))
        self.assertFalse(os.path.exists(self.path))

    def test_a_pause_that_cant_be_written_says_so(self):
        blocker = os.path.join(self.tmp, "file")
        open(blocker, "w").close()
        self.path = os.path.join(blocker, "inside", "paused.json")   # a file where the folder should be
        code, out = self.run_cli(["assistant", "pause"])
        self.assertEqual((code, out), (2, ""))

    def test_existing_directory_keeps_its_mode(self):
        # Documented: pause() creates the directory 0700 but doesn't change one that is already there.
        folder = os.path.dirname(self.path)
        os.makedirs(folder, mode=0o755)
        os.chmod(folder, 0o755)
        pause.pause("x", self.path)
        self.assertEqual(os.stat(folder).st_mode & 0o777, 0o755)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)


class CliRefusesWhilePausedTest(unittest.TestCase):
    """hannah-os itself enforces the pause: no plan is made, nothing reaches the broker, scheduled runs stop."""

    def setUp(self):
        self.env = Env({"thermal.status": {"sensors": [{"label": "cpu", "celsius": 50, "critical": 100}]},
                        "system.summary": {"cpu": {"percent": 10}}})
        self.path = os.path.join(self.env.tmp, "state", "assistant-paused.json")

    def tearDown(self):
        self.env.close()

    def run_cli(self, argv, ask=None):
        out = io.StringIO()
        backend = cli.Backend(os.path.join(self.env.tmp, "none.sock"), in_process=lambda: self.env.intelligence)
        code = cli.main(argv, out=out, ask=ask or (lambda prompt: "y"), backend=backend,
                        broker=BrokerLink(self.env.broker.path), pause_path=self.path)
        return code, out.getvalue()

    def test_a_paused_assistant_refuses_ask(self):
        pause.pause("presenting", self.path)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code, out = self.run_cli(["ask", "--yes", "restart", "nginx"])
        self.assertEqual((code, out), (3, ""))
        self.assertIn("HANNAH is paused (presenting)", err.getvalue())
        self.assertIn("don't check the pause yet", err.getvalue())   # the gap is said, not hidden
        self.assertEqual(self.env.intelligence.plans(), [])
        self.assertEqual(self.env.broker.runs, [])
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            code, out = self.run_cli(["ask", "--json", "is", "my", "computer", "overheating"])
        self.assertEqual((code, json.loads(out)["status"]), (3, "paused"))
        pause.resume(self.path)
        code, out = self.run_cli(["ask", "--yes", "restart", "nginx"])
        self.assertEqual(code, 0)
        self.assertTrue([r for r in self.env.broker.runs if r["action"] == "service.restart"])

    def test_pausing_while_the_approval_prompt_waits_cancels_the_plan(self):
        def ask(prompt):
            pause.pause("changed my mind", self.path)
            return "y"
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            code, out = self.run_cli(["ask", "restart", "nginx"], ask=ask)
        self.assertEqual(code, 3)
        self.assertIn("Cancelled because HANNAH was paused; nothing was run.", out)
        self.assertEqual([r for r in self.env.broker.runs if r["action"] == "service.restart"], [])
        self.assertEqual(self.env.intelligence.plans()[0]["status"], "cancelled")

    def test_a_paused_assistant_skips_scheduled_runs(self):
        pause.pause(None, self.path)
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code, out = self.run_cli(["ask", "--scheduled", "disk"])
        self.assertEqual(code, 3)
        self.assertIn("HANNAH is paused.", err.getvalue())


if __name__ == "__main__":
    unittest.main()
