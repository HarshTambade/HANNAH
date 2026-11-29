"""The whole broker over a real Unix socket: every error path, confirmation, polkit, caller vs root, secrets, audit."""
import json
import logging
import os
import re
import stat
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from brokerkit import FakeAuthorizer, FakeExecutor, Harness  # noqa: E402

from hannah_os import api, broker as broker_module  # noqa: E402
from hannah_os.rpc import RpcError  # noqa: E402

ACTIVE = "Id=cups.service\nLoadState=loaded\nActiveState=active\nSubState=running\nMainPID=812\n"
FAILED = "Id=cups.service\nLoadState=loaded\nActiveState=failed\nSubState=failed\nMainPID=0\n"


class BrokerProtocolTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness().__enter__()

    def tearDown(self):
        self.h.__exit__(None, None, None)

    def error(self, method, params=None):
        with self.assertRaises(RpcError) as caught:
            self.h.call(method, params)
        return caught.exception

    def last_record(self):
        return [json.loads(line) for line in self.h.audit_text().splitlines()][-1]

    def test_methods_are_exactly_the_documented_ones(self):
        self.assertEqual(set(self.h.broker.handlers()), set(api.BROKER_METHODS))
        self.assertEqual(self.error("broker.nope").code, "unknown-method")

    def test_socket_mode_and_hello_identify_the_caller_by_the_kernel(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.h.socket).st_mode), 0o660)
        hello = self.h.call("broker.hello", {"uid": 0})
        self.assertEqual(hello["caller"]["uid"], os.getuid())
        self.assertEqual(hello["caller"]["pid"], os.getpid())
        self.assertEqual(hello["protocol"], api.PROTOCOL_VERSION)
        self.assertFalse(hello["caller"]["admin"])

    def test_catalog_and_check(self):
        catalog = self.h.call("broker.catalog")["actions"]
        self.assertIn("service.restart", [a["id"] for a in catalog])
        check = self.h.call("broker.check", {"action": "service.restart", "params": {"unit": "cups.service"}})
        self.assertEqual((check["valid"], check["risk"], check["decision"]["polkitAction"]),
                         (True, "privileged", "org.hannah.os.privileged"))
        bad = self.h.call("broker.check", {"action": "service.restart", "params": {"unit": "dbus.service"}})
        self.assertFalse(bad["valid"])
        robot = self.h.call("broker.check", {"action": "robot.move", "params": {"robot": "rover-1"}})
        self.assertFalse(robot["decision"]["allowed"])
        self.assertEqual(self.error("broker.check", {"action": "nope"}).code, "unknown-action")
        self.assertEqual(self.h.executor.calls, [])  # check never runs anything

    def test_bad_request(self):
        error = self.error("broker.run", {"action": "service.status", "params": {}, "sudo": True})
        self.assertEqual(error.code, "bad-request")
        self.assertEqual(self.error("broker.run", {"params": {}}).code, "bad-request")
        self.assertEqual(self.error("broker.run", {"action": "x", "plan_hash": 5}).code, "bad-request")

    def test_unknown_action_is_refused_and_audited(self):
        error = self.error("broker.run", {"action": "shell.exec", "params": {"cmd": "id"}})
        self.assertEqual(error.code, "unknown-action")
        record = self.last_record()
        self.assertEqual((record["action"], record["status"], record["decision"], record["uid"]),
                         ("shell.exec", "unknown-action", "denied", os.getuid()))
        self.assertEqual(error.data["auditSeq"], record["seq"])

    def test_invalid_params_carry_messages(self):
        error = self.error("broker.run", {"action": "service.restart", "params": {"unit": "cups.service; reboot"}, "confirmed": True})
        self.assertEqual(error.code, "invalid-params")
        self.assertIn("params.unit has a form that isn't allowed", error.data["errors"])
        error = self.error("broker.run", {"action": "process.top", "params": {"limit": 51, "extra": 1}})
        self.assertEqual(len(error.data["errors"]), 2)
        self.assertEqual(self.error("broker.run", {"action": "process.top", "params": [1]}).code, "invalid-params")
        # A client can't smuggle in the caller key: the schema rejects it before the broker adds the real one.
        error = self.error("broker.run", {"action": "files.mkdir", "params": {"path": "x", "_caller": {"uid": 0, "home": "/"}}, "confirmed": True})
        self.assertEqual(error.code, "invalid-params")
        self.assertEqual(self.h.executor.calls, [])

    def test_protected_unit_is_refused_as_invalid(self):
        for unit in ("hannah-broker.service", "dbus.service", "dbus.socket", "polkit.service", "systemd-journald.socket",
                     "systemd-journald-dev-log.socket", "systemd-logind.service"):
            error = self.error("broker.run", {"action": "service.stop", "params": {"unit": unit}, "confirmed": True})
            self.assertEqual(error.code, "invalid-params", unit)
        self.assertEqual(self.h.authorizer.calls, [])

    def test_unavailable_when_a_tool_is_missing(self):
        # Only the harness's stand-in tools are on PATH, and there is no timedatectl among them,
        # so this holds on a Linux machine that has the real one too.
        from unittest import mock
        with mock.patch.dict(os.environ, {"PATH": self.h.bin}):
            error = self.error("broker.run", {"action": "time.status", "params": {}})
        self.assertEqual(error.code, "unavailable")
        self.assertEqual(error.data["missing"], ["timedatectl"])

    def test_safety_critical_is_refused_even_when_confirmed(self):
        for action, params in (("robot.move", {"robot": "rover-1", "linear": 0.2}),
                               ("robot.mission.start", {"robot": "rover-1", "mission": "patrol"})):
            error = self.error("broker.run", {"action": action, "params": params, "confirmed": True})
            self.assertEqual(error.code, "refused")
        self.assertEqual((self.h.executor.calls, self.h.authorizer.calls), ([], []))

    def test_confirmation_is_required_before_polkit_or_running(self):
        error = self.error("broker.run", {"action": "service.restart", "params": {"unit": "cups.service"}})
        self.assertEqual(error.code, "needs-confirmation")
        error = self.error("broker.run", {"action": "service.restart", "params": {"unit": "cups.service"}, "confirmed": "yes"})
        self.assertEqual(error.code, "needs-confirmation")
        error = self.error("broker.run", {"action": "audio.set_volume", "params": {"percent": 30}})
        self.assertEqual(error.code, "needs-confirmation")
        self.assertEqual((self.h.executor.calls, self.h.authorizer.calls), ([], []))

    def test_polkit_refusal(self):
        self.h.authorizer.grant = False
        error = self.error("broker.run", {"action": "service.restart", "params": {"unit": "cups.service"}, "confirmed": True})
        self.assertEqual(error.code, "not-authorized")
        self.assertEqual(error.data["polkitAction"], "org.hannah.os.privileged")
        polkit_action, peer, details = self.h.authorizer.calls[0]
        self.assertEqual((polkit_action, peer.uid, peer.pid), ("org.hannah.os.privileged", os.getuid(), os.getpid()))
        self.assertEqual(details["action"], "service.restart")
        self.assertEqual(self.h.executor.calls, [])
        self.assertEqual(self.last_record()["status"], "not-authorized")

    def test_polkit_action_per_risk(self):
        self.h.authorizer.grant = False
        cases = (("users.delete", {"username": "guest"}, "org.hannah.os.destructive"),
                 ("gpio.set", {"chip": "gpiochip0", "line": 17, "value": 1}, "org.hannah.os.hardware"))
        root = os.path.join(self.h.dir, "root")
        import fakeroot
        fakeroot.build(root)
        os.environ["HANNAH_OS_SYSROOT"] = root
        try:
            for action, params, polkit_action in cases:
                error = self.error("broker.run", {"action": action, "params": params, "confirmed": True})
                self.assertEqual(error.code, "not-authorized", action)
                self.assertEqual(self.h.authorizer.calls[-1][0], polkit_action)
        finally:
            del os.environ["HANNAH_OS_SYSROOT"]

    def test_root_run_success_with_verification_and_scrubbed_environment(self):
        self.h.executor.on(["systemctl", "show"], ACTIVE)
        os.environ["HANNAH_SHOULD_NOT_LEAK"] = "1"
        try:
            answer = self.h.run("service.restart", {"unit": "cups.service"}, confirmed=True, plan_hash="a" * 64, request_id="req-1")
        finally:
            del os.environ["HANNAH_SHOULD_NOT_LEAK"]
        self.assertEqual(answer["status"], "done")
        self.assertTrue(answer["verification"]["verified"])
        self.assertEqual(answer["result"]["activeState"], "active")
        first, second = self.h.executor.calls
        self.assertEqual(first["argv"], ["systemctl", "restart", "--no-ask-password", "--", "cups.service"])
        self.assertEqual(second["argv"][:2], ["systemctl", "show"])
        self.assertIsNone(first["identity"])  # runs as the broker (root in production)
        self.assertEqual(first["env"]["LC_ALL"], "C")
        self.assertEqual(first["env"]["PATH"], "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
        self.assertNotIn("HANNAH_SHOULD_NOT_LEAK", first["env"])
        self.assertNotIn("USER", first["env"])
        self.assertLessEqual(first["timeout"], 120.0)
        record = self.last_record()
        self.assertEqual((record["status"], record["decision"], record["plan_hash"], record["request_id"]),
                         ("done", "allowed", "a" * 64, "req-1"))
        self.assertEqual(record["returncodes"], [0, 0])
        self.assertEqual(record["params"], {"unit": "cups.service"})
        self.assertTrue(record["verification"]["verified"])
        self.assertEqual(record["authorization"]["polkitAction"], "org.hannah.os.privileged")
        self.assertEqual(record["runs_as"], "root")
        self.assertIn("duration_ms", record)
        self.assertEqual(answer["auditSeq"], record["seq"])

    def test_verification_failure_is_not_verified(self):
        self.h.executor.on(["systemctl", "show"], FAILED)
        error = self.error("broker.run", {"action": "service.restart", "params": {"unit": "cups.service"}, "confirmed": True})
        self.assertEqual(error.code, "not-verified")
        self.assertFalse(error.data["verification"]["verified"])
        self.assertIn("failed", error.data["verification"]["detail"])
        self.assertEqual(self.last_record()["status"], "not-verified")

    def test_a_failing_command_stops_the_action(self):
        self.h.executor.on(["systemctl", "restart"], returncode=5, stderr="Failed to restart cups.service: Unit cups.service not found.\n")
        error = self.error("broker.run", {"action": "service.restart", "params": {"unit": "cups.service"}, "confirmed": True})
        self.assertEqual(error.code, "failed")
        self.assertIn("status 5", error.message)
        self.assertIn("not found", error.message)
        self.assertEqual(len(self.h.executor.calls), 1)  # the read-back never ran
        self.assertEqual(self.last_record()["returncodes"], [5])

    def test_caller_run_drops_to_the_caller(self):
        self.h.executor.on(["wpctl", "get-volume"], "Volume: 0.30\n")
        answer = self.h.run("audio.set_volume", {"percent": 30}, confirmed=True)
        self.assertEqual(answer["status"], "done")
        self.assertEqual(answer["result"]["percent"], 30)
        call = self.h.executor.calls[0]
        self.assertEqual(call["argv"], ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "0.30"])
        identity = call["identity"]
        self.assertEqual((identity.uid, identity.home, identity.user), (os.getuid(), self.h.home, "tester"))
        self.assertEqual(call["env"]["HOME"], self.h.home)
        self.assertEqual(call["env"]["USER"], "tester")
        self.assertEqual(call["cwd"], self.h.home)
        self.assertEqual(self.h.authorizer.calls, [])  # user risk: confirmation, no polkit
        self.assertEqual(self.last_record()["runs_as"], "caller")

    def test_read_needs_no_confirmation(self):
        self.h.executor.on(["systemctl", "show"], ACTIVE)
        answer = self.h.run("service.status", {"unit": "cups.service"})
        self.assertEqual(answer["result"]["mainPid"], 812)
        self.assertEqual(self.h.authorizer.calls, [])

    def test_secret_goes_through_a_private_file_and_is_redacted_everywhere(self):
        password = "correct horse battery"
        self.h.executor.on(["nmcli", "-t", "-f", "ACTIVE,SSID,DEVICE"], "yes:HomeNet:wlp2s0\nno:Other:wlp2s0\n")
        with self.assertLogs("hannah_os.broker.audit", level="INFO") as logs:
            answer = self.h.run("wifi.connect", {"ssid": "HomeNet", "password": password}, confirmed=True)
        self.assertEqual(answer["status"], "done")
        self.assertTrue(answer["verification"]["verified"])
        connect = self.h.executor.calls[0]
        self.assertNotIn(password, " ".join(connect["argv"]))
        index = connect["argv"].index("--passwd-file")
        path = connect["argv"][index + 1]
        self.assertEqual(connect["secrets"][path], (f"802-11-wireless-security.psk:{password}\n", 0o600))
        self.assertFalse(os.path.exists(path))  # removed as soon as the command finished
        self.assertNotIn(password, json.dumps(answer))
        self.assertNotIn(password, self.h.audit_text())
        self.assertNotIn(password, "\n".join(logs.output))  # the journal copy too
        record = self.last_record()
        self.assertEqual(record["params"], {"ssid": "HomeNet", "password": "[redacted]"})
        self.assertIn("<secret-file:wifi-psk>", record["commands"][0])
        self.assertNotIn(password, json.dumps(self.h.authorizer.calls[0][2]))  # nor in the polkit details

    def test_audit_scope_and_chain(self):
        self.h.run("service.status", {"unit": "cups.service"})
        self.h.audit.append("run", uid=os.getuid() + 4242, action="service.status", status="done")
        own = self.h.call("broker.audit", {"limit": 50})
        self.assertEqual(own["scope"], "own")
        self.assertTrue(all(r["uid"] == os.getuid() for r in own["records"]))
        self.h.admin = True
        everyone = self.h.call("broker.audit", {"limit": 50})
        self.assertEqual(everyone["scope"], "all")
        self.assertIn(os.getuid() + 4242, [r["uid"] for r in everyone["records"]])
        since = self.h.call("broker.audit", {"since_seq": everyone["records"][-1]["seq"] - 1})
        self.assertEqual(len(since["records"]), 1)
        self.assertEqual(self.h.call("broker.audit_verify")["ok"], True)
        self.assertEqual(self.error("broker.audit", {"limit": 0}).code, "invalid-params")

    def test_concurrent_callers_keep_one_chain(self):
        def worker():
            from hannah_os.rpc import Client
            with Client(self.h.socket) as client:
                for _ in range(5):
                    client.call("broker.run", {"action": "service.status", "params": {"unit": "cups.service"}})

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        result = self.h.call("broker.audit_verify")
        self.assertEqual(result, {"ok": True, "checked": 20})


class RealExecutorTest(unittest.TestCase):
    """No fakes for running: the broker's SubprocessExecutor runs real commands as this user."""

    def test_executor_no_shell_scrubbed_env_timeout_and_stdin_closed(self):
        executor = broker_module.SubprocessExecutor()
        env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
        done = executor.run(["sh", "-c", "echo $0 $1; cat; env | sort", "a;b", "$(id)"], timeout=10, env=env, identity=None, cwd="/")
        lines = done.stdout.splitlines()
        self.assertEqual(lines[0], "a;b $(id)")  # metacharacters arrive as literal arguments
        self.assertNotIn("HOME=", done.stdout)  # nothing beyond the given environment (sh may add PWD/SHLVL)
        self.assertIn("LC_ALL=C", lines)
        slow = executor.run(["sleep", "5"], timeout=0.3, env=env, identity=None, cwd="/")
        self.assertEqual(slow.returncode, 124)
        missing = executor.run(["hannah-no-such-tool"], timeout=5, env=env, identity=None, cwd="/")
        self.assertEqual(missing.returncode, 127)

    def test_real_read_action_end_to_end(self):
        with Harness(executor=broker_module.SubprocessExecutor()) as h:
            answer = h.run("system.summary")
        summary = answer["result"]
        self.assertEqual(answer["status"], "done")
        self.assertIsNotNone(summary["cpu"]["count"])
        for key, value in summary.items():
            if value is None and key != "hostname":
                self.assertTrue(any(reason.split(".")[0] == key for reason in summary["reasons"]), key)
        if not sys.platform.startswith("linux"):
            self.assertIsNone(summary["memory"])
            self.assertIn("not Linux", summary["reasons"]["memory"])

    def test_real_caller_run_file_action(self):
        with Harness(executor=broker_module.SubprocessExecutor()) as h:
            answer = h.run("files.mkdir", {"path": "Projects/robot"}, confirmed=True)
            self.assertEqual(answer["status"], "done")
            self.assertTrue(os.path.isdir(os.path.join(h.home, "Projects", "robot")))
            self.assertTrue(answer["verification"]["verified"])

    def test_real_process_stop_of_own_process(self):
        child = subprocess.Popen(["sleep", "30"])
        reaper = threading.Thread(target=child.wait, daemon=True)
        reaper.start()
        try:
            with Harness(executor=broker_module.SubprocessExecutor(), fake_tools=()) as h:
                answer = h.run("process.stop", {"pid": child.pid}, confirmed=True)
            self.assertEqual(answer["status"], "done")
            self.assertTrue(answer["verification"]["verified"])
            reaper.join(5)
            self.assertEqual(child.returncode, -15)
        finally:
            if child.poll() is None:
                child.kill()


class SourceTest(unittest.TestCase):
    def test_no_shell_true_anywhere_in_the_package(self):
        package = os.path.dirname(broker_module.__file__)
        offenders = []
        for folder, _dirs, files in os.walk(package):
            for name in files:
                if name.endswith(".py"):
                    path = os.path.join(folder, name)
                    text = open(path, encoding="utf-8").read()
                    if re.search(r"shell\s*=\s*True", text) or "os.system(" in text or "os.popen(" in text:
                        offenders.append(os.path.relpath(path, package))
        self.assertEqual(offenders, [])

    def test_broker_module_entry_point_exists(self):
        self.assertTrue(callable(broker_module.main))


if __name__ == "__main__":
    unittest.main()
