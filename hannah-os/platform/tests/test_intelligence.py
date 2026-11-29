"""The Intelligence pipeline and service, against a fake broker over a real socket."""
import json
import os
import shutil
import tempfile
import unittest

from fakes import Env
from hannah_os import api, rpc
from hannah_os.intelligence.link import BrokerLink
from hannah_os.intelligence.pipeline import Intelligence
from hannah_os.intelligence.server import IntelligenceService, handlers


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.env = Env({"service.status": {"active": "active", "sub": "running"}, "process.top": {"processes": [{"pid": 1, "name": "init", "rss": 1}]}})
        self.ai = self.env.intelligence
        self.broker = self.env.broker

    def tearDown(self):
        self.env.close()

    def test_approve_runs_confirmed_steps_with_the_plan_hash_and_verifies(self):
        plan = self.ai.ask("restart nginx")
        self.assertEqual(plan["status"], "proposed")
        self.assertEqual(self.broker.ran(), ["service.status"])  # inspected only
        final = self.ai.approve(plan["id"], plan["hash"])
        run = self.broker.runs[1]
        self.assertEqual(run["action"], "service.restart")
        self.assertTrue(run["confirmed"])
        self.assertEqual(run["plan_hash"], plan["hash"])
        self.assertEqual(run["request_id"], f"{plan['id']}:0")
        self.assertEqual(run["uid"], os.getuid())
        self.assertEqual(self.broker.ran()[-1], "service.status")  # step 9: read back
        step = final["steps"][0]
        self.assertEqual(step["status"], "done")
        self.assertTrue(step["verification"]["verified"])
        self.assertEqual(step["verification"]["followUp"]["action"], "service.status")
        self.assertEqual(final["status"], "done")
        self.assertIn("Restart a system service — done and checked: service.restart checked", final["report"])
        self.assertIn("Read back: Service state: active (running).", final["report"])

    def test_wrong_hash_is_refused_and_nothing_runs(self):
        plan = self.ai.ask("install a python development environment")
        with self.assertRaises(rpc.RpcError) as caught:
            self.ai.approve(plan["id"], "0" * 64)
        self.assertEqual(caught.exception.code, "not-authorized")
        self.assertEqual(self.broker.runs, [])
        # Tampering with a step changes the hash, so the original approval no longer matches.
        live = self.ai._live[plan["id"]]["plan"]
        live.steps[0].params["kind"] = "rust"
        with self.assertRaises(rpc.RpcError):
            self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(self.broker.runs, [])

    def test_approving_twice_is_refused(self):
        plan = self.ai.ask("install a python development environment")
        self.ai.approve(plan["id"], plan["hash"])
        with self.assertRaises(rpc.RpcError):
            self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(self.broker.ran(), ["devenv.prepare"])

    def test_subset_approval_skips_the_rest(self):
        plan = self.ai.ask("create a project folder and organize these files", cwd=self.env.home)
        final = self.ai.approve(plan["id"], plan["hash"], steps=[0])
        self.assertEqual(self.broker.ran(), ["files.mkdir"])
        self.assertEqual([s["status"] for s in final["steps"]], ["done", "skipped"])
        self.assertIn("skipped: You didn't approve this step.", final["report"])
        with self.assertRaises(rpc.RpcError):
            other = self.ai.ask("create a project folder and organize these files", cwd=self.env.home)
            self.ai.approve(other["id"], other["hash"], steps=[7])

    def test_a_failed_step_stops_the_later_ones_and_is_reported(self):
        self.broker.failures["files.mkdir"] = rpc.RpcError("failed", "mkdir: Permission denied")
        plan = self.ai.ask("create a project folder and organize these files", cwd=self.env.home)
        final = self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual([s["status"] for s in final["steps"]], ["failed", "skipped"])
        self.assertEqual(final["status"], "failed")
        self.assertIn("failed: mkdir: Permission denied", final["report"])
        self.assertIn("Not run because step 1 (files.mkdir) didn't succeed.", final["report"])
        self.assertEqual(self.broker.ran(), ["files.mkdir"])

    def test_polkit_refusal_and_not_verified(self):
        self.broker.failures["power.reboot"] = rpc.RpcError("not-authorized", "The password prompt was dismissed.")
        plan = self.ai.ask("reboot")
        final = self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(final["steps"][0]["status"], "refused")
        self.assertIn("The password prompt was dismissed.", final["report"])
        self.broker.verification["audio.set_volume"] = {"verified": False, "detail": "The volume reads 35%."}
        plan = self.ai.ask("set the volume to 40")
        final = self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(final["steps"][0]["status"], "not-verified")
        self.assertIn("couldn't be confirmed: The volume reads 35%.", final["report"])

    def test_safety_critical_is_never_sent_even_if_approve_is_forced(self):
        plan = self.ai.ask("start my approved robot mission")
        with self.assertRaises(rpc.RpcError):
            self.ai.approve(plan["id"], plan["hash"])
        # Even a plan edited to look proposed doesn't reach the broker.
        live = self.ai._live[plan["id"]]["plan"]
        live.status, live.steps[0].status = "proposed", "proposed"
        self.ai.approve(plan["id"], live.hash)
        self.assertEqual(self.broker.runs, [])

    def test_completed_plans_become_activity_memories_without_secrets(self):
        plan = self.ai.ask("connect to the wifi network HomeNet password hunter22")
        self.ai.approve(plan["id"], plan["hash"])
        memories = self.env.memory.list(kind="activity")
        self.assertEqual(len(memories), 1)
        self.assertIn("HomeNet", memories[0]["text"])
        self.assertNotIn("hunter22", memories[0]["text"])
        with open(self.ai.history_path) as handle:
            saved = handle.read()
        self.assertNotIn("hunter22", saved)
        self.assertEqual(os.stat(self.ai.history_path).st_mode & 0o777, 0o600)
        history = self.ai.plans()
        self.assertEqual(history[0]["id"], plan["id"])

    def test_cancel(self):
        plan = self.ai.ask("reboot")
        self.assertEqual(self.ai.cancel(plan["id"])["status"], "cancelled")
        with self.assertRaises(rpc.RpcError):
            self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(self.broker.runs, [])

    def test_invalid_step_from_a_planner_is_dropped(self):
        catalog = self.ai.broker.catalog()
        from hannah_os.plan import Plan, Step
        plan = Plan(request="x", understood="x", capabilities=[], inspected=[], steps=[], source="rules")
        self.ai._admit(plan, Step("system.format_disk", {}, "invented"), catalog)
        self.ai._admit(plan, Step("audio.set_volume", {"percent": 400}, "bad"), catalog)
        self.assertEqual(plan.steps, [])
        self.assertEqual(len(plan.notes), 2)

    def test_broker_down_gives_a_preview(self):
        tmp = tempfile.mkdtemp(dir="/tmp")
        try:
            ai = Intelligence(BrokerLink(os.path.join(tmp, "none.sock")), self.env.config, None, self.env.redactor,
                              history_path=os.path.join(tmp, "p.json"), home=self.env.home)
            plan = ai.ask("which app uses the most memory")
            self.assertIn("broker isn't reachable", " ".join(plan["notes"]))
            self.assertIn("couldn't read the process list", plan["answer"])
            self.assertFalse(ai.hello()["broker"]["reachable"])
        finally:
            shutil.rmtree(tmp)


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.env = Env({"system.summary": {"cpu": {"percent": 3}}, "devices.list": {"devices": [{"kind": "usb", "name": "Arduino"}]},
                        "apps.list": {"apps": []}, "skills.list": {"skills": []},
                        "thermal.status": {"sensors": [{"label": "cpu", "celsius": 40}]}})
        self.sock_dir = tempfile.mkdtemp(dir="/tmp")
        self.path = os.path.join(self.sock_dir, "hannah", "intelligence.sock")
        self.svc = IntelligenceService(self.path, self.env.intelligence, self.env.memory)
        self.svc.start()

    def tearDown(self):
        self.svc.server.shutdown()
        self.svc.server.server_close()
        self.env.close()
        shutil.rmtree(self.sock_dir, ignore_errors=True)

    def test_socket_is_private_and_methods_are_exact(self):
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(self.path)).st_mode & 0o777, 0o700)
        self.assertEqual(set(self.svc.server.handlers), set(api.INTELLIGENCE_METHODS))
        hello = rpc.call(self.path, "intelligence.hello")
        self.assertEqual(hello["privacy"], "local")
        self.assertEqual(hello["planner"], "rules")
        self.assertTrue(hello["broker"]["reachable"])

    def test_ask_over_the_socket_completes_a_read_only_plan(self):
        with rpc.Client(self.path) as client:
            plan = client.call("intelligence.ask", {"text": "is my computer overheating"})
            self.assertEqual(plan["status"], "done")
            self.assertIn("isn't overheating", plan["report"])
            self.assertEqual(client.call("intelligence.plans")["plans"][0]["id"], plan["id"])

    def test_proxied_reads_and_memory(self):
        with rpc.Client(self.path) as client:
            self.assertEqual(client.call("system.summary"), {"cpu": {"percent": 3}})
            self.assertEqual(client.call("devices.list")["devices"][0]["name"], "Arduino")
            self.assertEqual(client.call("apps.list"), {"apps": {"apps": []}, "skills": {"skills": []}})
            saved = client.call("memory.remember", {"text": "I work on the rover project", "kind": "project"})
            self.assertEqual(client.call("memory.list")["memories"][0]["id"], saved["id"])
            with self.assertRaises(rpc.RpcError) as caught:
                client.call("memory.remember", {"text": "my password=hunter2", "kind": "preference"})
            self.assertEqual(caught.exception.code, "invalid-params")
            self.assertEqual(len(client.call("memory.export")["memories"]), 1)
            self.assertTrue(client.call("memory.forget", {"id": saved["id"]})["forgotten"])

    def test_another_uid_is_refused(self):
        table = handlers(self.env.intelligence, self.env.memory)
        ctx = rpc.Context(peer=rpc.PeerCredentials(os.getuid() + 1, 0, 1), server=None)
        with self.assertRaises(rpc.RpcError) as caught:
            table["memory.export"](ctx, {})
        self.assertEqual(caught.exception.code, "not-authorized")


if __name__ == "__main__":
    unittest.main()
