import json
import os
import tempfile
import unittest

from hannah_os import rpc
from hannah_os.actions import Action, Registry, Risk
from hannah_os.audit import AuditLog
from hannah_os.plan import Plan, Step
from hannah_os.policy import decide
from hannah_os.schema import obj, validate


class FoundationTest(unittest.TestCase):
    def test_rpc_round_trip_identifies_caller_by_kernel(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            path = os.path.join(tmp, "s.sock")
            server = rpc.RpcServer(path, {"who": lambda ctx, p: {"uid": ctx.peer.uid, "pid": ctx.peer.pid, "echo": p.get("x")},
                                          "boom": lambda ctx, p: 1 / 0})
            server.serve_in_thread()
            try:
                with rpc.Client(path) as client:
                    answer = client.call("who", {"x": 1, "uid": 0})
                    self.assertEqual(answer["uid"], os.getuid())
                    self.assertEqual(answer["pid"], os.getpid())
                    with self.assertRaises(rpc.RpcError) as caught:
                        client.call("nope")
                    self.assertEqual(caught.exception.code, "unknown-method")
                    with self.assertRaises(rpc.RpcError) as caught:
                        client.call("boom")
                    self.assertEqual(caught.exception.code, "internal")
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            finally:
                server.shutdown()
                server.server_close()

    def test_client_drops_a_connection_whose_answer_timed_out(self):
        # The late answer to a timed-out call must never be read as the answer to the next call.
        import threading
        release = threading.Event()

        def slow(ctx, p):
            release.wait(5)
            return "slow"

        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            path = os.path.join(tmp, "s.sock")
            server = rpc.RpcServer(path, {"slow": slow, "fast": lambda ctx, p: "fast"})
            server.serve_in_thread()
            try:
                with rpc.Client(path, timeout=0.3) as client:
                    with self.assertRaises(OSError):
                        client.call("slow")
                    release.set()
                    self.assertEqual(client.call("fast"), "fast")
            finally:
                release.set()
                server.shutdown()
                server.server_close()

    def test_schema_is_strict(self):
        schema = obj({"name": {"type": "string", "pattern": "[a-z0-9-]+"}, "n": {"type": "integer", "minimum": 1}}, ("name",))
        self.assertEqual(validate(schema, {"name": "ok-1", "n": 2}), [])
        self.assertTrue(validate(schema, {"name": "ok; rm -rf /"}))
        self.assertTrue(validate(schema, {"name": "a", "extra": 1}))
        self.assertTrue(validate(schema, {"name": "a", "n": True}))
        self.assertTrue(validate(schema, {}))

    def test_policy_per_risk(self):
        def make(risk, runs_as="root"):
            return Action(id="x", title="x", description="", risk=risk, params=obj({}), build=lambda p: [], runs_as=runs_as)
        self.assertFalse(decide(make(Risk.READ)).needs_confirmation)
        self.assertTrue(decide(make(Risk.USER)).needs_confirmation)
        self.assertEqual(decide(make(Risk.DESTRUCTIVE)).polkit_action, "org.hannah.os.destructive")
        self.assertFalse(decide(make(Risk.SAFETY_CRITICAL, "never")).allowed)
        with self.assertRaises(ValueError):
            Registry().register(make(Risk.SAFETY_CRITICAL))

    def test_audit_chain_detects_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = AuditLog(os.path.join(tmp, "audit.jsonl"))
            for n in range(3):
                log.append("run", uid=1000, n=n)
            self.assertEqual(log.verify(), {"ok": True, "checked": 3})
            self.assertEqual(AuditLog(log.path).append("run")["seq"], 4)
            lines = open(log.path).read().splitlines()
            record = json.loads(lines[1]); record["n"] = 99
            lines[1] = json.dumps(record, sort_keys=True)
            open(log.path, "w").write("\n".join(lines) + "\n")
            self.assertEqual(AuditLog(log.path).verify()["brokenAt"], 2)

    def test_plan_hash_binds_steps(self):
        plan = Plan(request="r", understood="r", capabilities=[], inspected=[], steps=[Step("a", {"x": 1}, "why")], source="rules")
        before = plan.hash
        plan.steps[0].params["x"] = 2
        self.assertNotEqual(before, plan.hash)


if __name__ == "__main__":
    unittest.main()
