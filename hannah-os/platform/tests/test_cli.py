"""The hannah-os command against a fake broker: in-process fallback and the running service."""
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from fakes import Env
from hannah_os import cli
from hannah_os.intelligence.link import BrokerLink
from hannah_os.intelligence.server import IntelligenceService
from hannah_os.models import GB, Resources


class CliTest(unittest.TestCase):
    def setUp(self):
        # The CLI refuses requests while the user's assistant is paused; keep a real pause on this machine out of it.
        patcher = mock.patch.dict(os.environ, {"HANNAH_OS_PAUSE_FILE": os.path.join(tempfile.gettempdir(), f"hannah-no-pause-{os.getpid()}.json")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.env = Env({"thermal.status": {"sensors": [{"label": "cpu", "celsius": 95, "critical": 100}]},
                        "system.summary": {"cpu": {"percent": 88}}})
        self.env.intelligence._resources = Resources(ram_total=8 * GB, ram_available=6 * GB, cpu_count=4, disk_free=80 * GB, network=True)
        self.env.intelligence._servers = []
        self.missing = os.path.join(self.env.tmp, "no-service.sock")

    def tearDown(self):
        self.env.close()

    def backend(self, path=None):
        return cli.Backend(path or self.missing, in_process=lambda: self.env.intelligence)

    def run_cli(self, argv, answers=(), backend=None):
        out = io.StringIO()
        replies = list(answers)
        prompts = []

        def ask(prompt):
            prompts.append(prompt)
            return replies.pop(0) if replies else ""
        code = cli.main(argv, out=out, ask=ask, backend=backend or self.backend(), broker=BrokerLink(self.env.broker.path))
        return code, out.getvalue(), prompts

    def test_in_process_fallback_read_only_question(self):
        backend = self.backend()
        self.assertEqual(backend.mode, "in-process")
        code, out, prompts = self.run_cli(["ask", "is", "my", "computer", "overheating"], backend=backend)
        self.assertEqual(code, 0)
        self.assertEqual(prompts, [])
        self.assertIn("Yes, it's overheating", out)
        self.assertIn("88% busy", out)

    def test_ask_prompts_and_approves(self):
        code, out, prompts = self.run_cli(["ask", "restart", "nginx"], answers=["y"])
        self.assertEqual(code, 0)
        self.assertEqual(len(prompts), 1)
        self.assertIn("[y/N]", prompts[0])
        self.assertIn("*1. Restart a service [service.restart] (unit=nginx.service)", out)
        self.assertIn("risk: privileged", out)
        self.assertIn("done and checked", out)
        run = [r for r in self.env.broker.runs if r["action"] == "service.restart"][0]
        self.assertTrue(run["confirmed"])

    def test_ask_declined_runs_nothing(self):
        code, out, _ = self.run_cli(["ask", "reboot"], answers=["n"])
        self.assertEqual(code, 0)
        self.assertIn("Cancelled; nothing was run.", out)
        self.assertEqual(self.env.broker.runs, [])
        self.assertEqual(self.env.intelligence.plans()[0]["status"], "cancelled")

    def test_ask_json_and_yes(self):
        code, out, prompts = self.run_cli(["ask", "--json", "--yes", "set", "the", "volume", "to", "20"])
        self.assertEqual(prompts, [])
        first, second = out.split("\n}\n", 1)
        self.assertEqual(json.loads(first + "\n}")["status"], "proposed")
        self.assertEqual(json.loads(second)["status"], "done")
        self.assertEqual(self.env.broker.runs[0]["params"], {"percent": 20})
        code, out, prompts = self.run_cli(["--json", "ask", "suspend"])
        self.assertEqual(prompts, [])
        self.assertEqual(json.loads(out)["steps"][0]["action"], "power.suspend")

    def test_wifi_password_is_not_printed(self):
        _code, out, _ = self.run_cli(["ask", "connect to wifi CafeNet password s3cretpass"], answers=["n"])
        self.assertIn("ssid=CafeNet, password=•••", out)
        self.assertNotIn("s3cretpass", out)

    def test_memory_models_catalog_audit(self):
        code, out, _ = self.run_cli(["memory", "remember", "project", "rover", "firmware", "in", "~/rover"])
        self.assertEqual(json.loads(out)["kind"], "project")
        code, out, _ = self.run_cli(["memory", "list"])
        self.assertIn("rover firmware", out)
        code, out, _ = self.run_cli(["memory", "remember", "preference", "password=abc123"])
        self.assertEqual(code, 2)
        code, out, _ = self.run_cli(["memory", "export"])
        self.assertEqual(len(json.loads(out)["memories"]), 1)
        code, out, _ = self.run_cli(["models"])
        self.assertIn("approx", out)
        self.assertIn("won't fit", out)
        code, out, _ = self.run_cli(["catalog"])
        self.assertIn("robot.mission.start", out)
        self.assertIn("safety-critical", out)
        self.run_cli(["ask", "suspend"], answers=["y"])
        code, out, _ = self.run_cli(["audit"])
        self.assertIn("power.suspend", out)
        code, out, _ = self.run_cli(["audit", "--verify"])
        self.assertTrue(json.loads(out)["ok"])
        code, out, _ = self.run_cli(["status"])
        self.assertIn("not running (used in-process)", out)
        self.assertIn("Planner: rules", out)

    def test_talks_to_a_running_service(self):
        sock_dir = tempfile.mkdtemp(dir="/tmp")
        path = os.path.join(sock_dir, "i.sock")
        svc = IntelligenceService(path, self.env.intelligence, self.env.memory)
        svc.start()
        try:
            backend = cli.Backend(path, in_process=lambda: self.fail("should use the service"))
            self.assertEqual(backend.mode, "service")
            code, out, _ = self.run_cli(["ask", "set", "volume", "to", "55"], answers=["y"], backend=backend)
            self.assertEqual(code, 0)
            self.assertEqual(self.env.broker.runs[-2]["params"], {"percent": 55})
            code, out, _ = self.run_cli(["plans"], backend=backend)
            self.assertIn("set volume to 55", out)
            code, out, _ = self.run_cli(["summary"], backend=backend)
            self.assertEqual(json.loads(out), {"cpu": {"percent": 88}})
        finally:
            svc.server.shutdown()
            svc.server.server_close()
            shutil.rmtree(sock_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()


class GuiHandOffTest(unittest.TestCase):
    """Super+Space and the file manager's scripts: `hannah-os ask --gui` opens the app's ask box, nothing runs."""

    def test_super_space_opens_the_empty_ask_box(self):
        from hannah_os.cli import main
        opened = []
        self.assertEqual(main(["ask", "--gui"], opener=lambda argv: opened.append(argv) or 0), 0)
        self.assertEqual(opened, [["xdg-open", "hannah://ask"]])

    def test_file_manager_selection_becomes_a_request(self):
        import os
        import tempfile
        from urllib.parse import parse_qs, urlparse
        from hannah_os.cli import main
        with tempfile.TemporaryDirectory() as folder:
            files = [os.path.join(folder, name) for name in ("a.pdf", "b & c.png")]
            for path in files:
                open(path, "w").close()
            opened = []
            main(["ask", "--gui", "--intent", "organize-files", "--", *files], opener=lambda argv: opened.append(argv) or 0)
            self.assertEqual(opened[0][0], "xdg-open")
            self.assertEqual(parse_qs(urlparse(opened[0][1]).query)["q"], [f"Organize the files in {os.path.abspath(folder)}"])
            opened.clear()
            main(["ask", "--gui", "--intent", "about-files", "--", *files], opener=lambda argv: opened.append(argv) or 0)
            self.assertIn("b & c.png", parse_qs(urlparse(opened[0][1]).query)["q"][0])


class SecretCliTest(unittest.TestCase):
    """hannah-os secret set|delete: the secret is read from the terminal or stdin, and goes to secret-tool's stdin."""

    SECRET = "acct-key-0123456789"

    class Pipe(io.StringIO):
        def isatty(self):
            return False

    class Tty(io.StringIO):
        def isatty(self):
            return True

    def run_cli(self, argv, stdin, recorder, prompt=None):
        from unittest import mock
        from hannah_os.vault import Vault
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "Backend", side_effect=AssertionError("no service needed")), mock.patch("sys.stderr", err):
            code = cli.main(argv, out=out, vault=Vault(recorder), stdin=stdin, secret_prompt=prompt)
        return code, out.getvalue(), err.getvalue()

    def test_set_from_stdin_never_puts_the_secret_in_argv_or_output(self):
        from hannah_os import syscmd
        recorder = syscmd.Recorder()
        code, out, err = self.run_cli(["secret", "set", "hannah-account"], self.Pipe(self.SECRET + "\n"), recorder)
        self.assertEqual(code, 0)
        self.assertEqual(recorder.calls, [["secret-tool", "store", "--label", "HANNAH OS: hannah-account", "service", "hannah-os",
                                           "label", "hannah-account"]])
        self.assertEqual(recorder.inputs, [self.SECRET])
        self.assertIn('{"keyring": "hannah-account"}', out)
        self.assertNotIn(self.SECRET, out + err + json.dumps(recorder.calls))

    def test_set_from_a_terminal_prompts_without_echo(self):
        from hannah_os import syscmd
        recorder = syscmd.Recorder()
        prompts = []
        code, out, _ = self.run_cli(["secret", "set", "cloud-model", "--json"], self.Tty(""), recorder,
                                    prompt=lambda text: prompts.append(text) or self.SECRET)
        self.assertEqual(code, 0)
        self.assertEqual(prompts, ["Secret for cloud-model (not shown): "])
        self.assertEqual(json.loads(out), {"label": "cloud-model", "stored": True, "config": {"keyring": "cloud-model"}})
        self.assertEqual(recorder.inputs, [self.SECRET])

    def test_delete_empty_input_and_keyring_missing(self):
        from hannah_os import syscmd
        recorder = syscmd.Recorder({("secret-tool", "lookup"): (0, "x")})
        code, out, _ = self.run_cli(["secret", "delete", "cloud-model"], self.Pipe(""), recorder)
        self.assertEqual((code, out), (0, "Deleted cloud-model from the OS keyring.\n"))
        code, _, err = self.run_cli(["secret", "set", "cloud-model"], self.Pipe(""), syscmd.Recorder())
        self.assertEqual(code, 1)
        self.assertIn("nothing was stored", err)
        code, _, err = self.run_cli(["secret", "set", "cloud-model"], self.Pipe(self.SECRET), syscmd.Recorder(tools=[]))
        self.assertEqual(code, 2)
        self.assertIn("keyring isn't available", err)
        self.assertNotIn(self.SECRET, err)
