"""Desktop notifications: the exact commands (no shell), the fallbacks, clean text, and the pipeline's use of them."""
import subprocess
import unittest

from fakes import Env
from hannah_os import rpc
from hannah_os.intelligence.redact import Redactor
from hannah_os.notify import Notifier


class Recorder:
    def __init__(self, returncode=0, stderr="", raises=None):
        self.calls = []
        self.returncode, self.stderr, self.raises = returncode, stderr, raises

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.returncode, "", self.stderr)


def which(*present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


class NotifierTest(unittest.TestCase):
    def test_gdbus_is_called_with_an_argument_vector_and_quoted_strings(self):
        run = Recorder()
        notifier = Notifier(which=which("gdbus", "notify-send"), run=run)
        outcome = notifier.send("Done: it's 'fine'", "line one\nline two; rm -rf /", "critical")
        self.assertEqual(outcome, {"sent": True, "via": "gdbus", "reason": None})
        argv, kwargs = run.calls[0]
        self.assertFalse(kwargs["shell"])
        self.assertEqual(argv[:9], ["/usr/bin/gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                                    "--object-path", "/org/freedesktop/Notifications", "--method",
                                    "org.freedesktop.Notifications.Notify"])
        self.assertEqual(argv[9], "'HANNAH'")
        self.assertEqual(argv[12], "'Done: it\\'s \\'fine\\''")          # a GVariant string, never another value
        self.assertEqual(argv[13], "'line one\\nline two; rm -rf /'")
        self.assertEqual(argv[15], "{'urgency': <byte 2>}")

    def test_falls_back_to_notify_send_then_to_nothing(self):
        run = Recorder()
        outcome = Notifier(which=which("notify-send"), run=run).send("Hello", "world")
        self.assertEqual(outcome["via"], "notify-send")
        argv = run.calls[0][0]
        self.assertEqual(argv[0], "/usr/bin/notify-send")
        self.assertEqual(argv[-3:], ["--", "Hello", "world"])               # "--": a summary starting with - isn't an option
        run = Recorder()
        with self.assertLogs("hannah_os.notify", "INFO") as logged:
            outcome = Notifier(which=which(), run=run).send("Hello", "world")
        self.assertFalse(outcome["sent"])
        self.assertIn("Neither gdbus nor notify-send is installed", outcome["reason"])
        self.assertIn("notification not shown", logged.output[0])
        self.assertEqual(run.calls, [])

    def test_a_failing_or_missing_tool_is_reported_not_raised(self):
        outcome = Notifier(which=which("gdbus"), run=Recorder(returncode=1, stderr="no session bus")).send("x", "y")
        self.assertEqual((outcome["sent"], outcome["via"]), (False, "gdbus"))
        self.assertIn("no session bus", outcome["reason"])
        outcome = Notifier(which=which("gdbus"), run=Recorder(raises=FileNotFoundError("gone"))).send("x", "y")
        self.assertFalse(outcome["sent"])
        self.assertFalse(Notifier(which=which("gdbus"), run=Recorder(), enabled=False).send("x")["sent"])

    def test_secrets_and_system_data_never_reach_the_screen(self):
        run = Recorder()
        redactor = Redactor(usernames=["alice"], hostnames=["alice-laptop"], homes=["/home/alice"])
        notifier = Notifier(redactor, which=which("notify-send"), run=run)
        notifier.send("Wi-Fi for alice", "password=hunter22 token: ghp_" + "a" * 30 + " on alice-laptop at 192.168.1.4 in /home/alice/x\x07")
        body = run.calls[0][0][-1]
        for leaked in ("hunter22", "ghp_", "alice", "192.168", "\x07"):
            self.assertNotIn(leaked, body)
        self.assertIn("•••", body)
        self.assertEqual(run.calls[0][0][-2], "Wi-Fi for <user>")
        long = Notifier(which=which("notify-send"), run=Recorder())
        long.send("s" * 500, "b" * 5000)
        self.assertLessEqual(len(long.sent[0]["summary"]), 120)
        self.assertLessEqual(len(long.sent[0]["body"]), 600)


class PipelineNotificationsTest(unittest.TestCase):
    def setUp(self):
        self.env = Env({"service.status": {"active": "active", "sub": "running"}})
        self.ai, self.shown = self.env.intelligence, self.env.notifier.shown

    def tearDown(self):
        self.env.close()

    def test_needs_approval_then_done(self):
        plan = self.ai.ask("restart nginx")
        self.assertEqual(self.shown[-1]["summary"], "HANNAH needs your approval")
        self.assertIn("Restart a service", self.shown[-1]["body"])
        self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(self.shown[-1]["summary"], "HANNAH: done")
        self.assertIn("Restart a service — done", self.shown[-1]["body"])

    def test_failed_and_not_verified(self):
        self.env.broker.failures["power.reboot"] = rpc.RpcError("failed", "it broke")
        plan = self.ai.ask("reboot")
        self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(self.shown[-1]["summary"], "HANNAH: it didn't work")
        self.env.broker.verification["audio.set_volume"] = {"verified": False, "detail": "The volume reads 35%."}
        plan = self.ai.ask("set the volume to 40%")
        self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(self.shown[-1]["summary"], "HANNAH: done, but not confirmed")

    def test_a_question_answered_straight_away_is_quiet_unless_asked(self):
        self.ai.ask("is my computer overheating")
        self.assertEqual(self.shown, [])
        self.ai.ask("is my computer overheating", notify=True)
        self.assertEqual(len(self.shown), 1)
        self.assertTrue(self.shown[0]["summary"].startswith("HANNAH:"))


if __name__ == "__main__":
    unittest.main()
