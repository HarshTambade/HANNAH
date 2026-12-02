"""The global assistant pause: its state file, and `hannah-os assistant pause|resume|status`."""
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from hannah_os import cli
from hannah_os.intelligence import pause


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
    """What the GNOME extension runs as argv; the service isn't needed (no Backend is made)."""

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


if __name__ == "__main__":
    unittest.main()
