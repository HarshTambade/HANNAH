"""The model planner against a fake OpenAI-compatible server on 127.0.0.1."""
import json
import unittest

from fakes import Env, FakeModel
from hannah_os.intelligence import config as configuration
from hannah_os.intelligence.redact import Redactor

CLOSED = "http://127.0.0.1:1/v1"  # nothing listens on port 1


class ModelPlannerTest(unittest.TestCase):
    def setUp(self):
        self.model = FakeModel()
        self.env = None

    def tearDown(self):
        self.model.close()
        if self.env:
            self.env.close()

    def make(self, privacy="local", **sections):
        config = {"privacy": privacy}
        for role in ("local", "private", "cloud"):
            config[role] = sections.get(role, {})
        self.env = Env({"process.top": {"processes": [{"pid": 7, "name": "blender", "rss": 3_000_000_000}]}}, config)
        return self.env.intelligence

    def test_invented_bad_and_safety_critical_steps_never_run(self):
        ai = self.make(local={"endpoint": self.model.url, "model": "fake"})
        self.model.plan({"understood": "Free memory and lower the volume", "capabilities": ["processes", "audio", "made-up"], "steps": [
            {"action": "process.top", "params": {"sort": "memory", "limit": 3}, "why": "look first"},
            {"action": "system.wipe_everything", "params": {}, "why": "invented"},
            {"action": "audio.set_volume", "params": {"percent": 400}, "why": "bad params"},
            {"action": "audio.set_volume", "params": {"percent": 30, "extra": 1}, "why": "unknown param"},
            {"action": "robot.move", "params": {"robot": "rover"}, "why": "safety-critical"},
            {"action": "audio.set_volume", "params": {"percent": 30}, "why": "ok", "risk": "read"},
        ]})
        plan = ai.ask("free some memory and turn the volume down")
        self.assertEqual(plan["source"], "model:fake@local")
        self.assertEqual([s["action"] for s in plan["steps"]], ["process.top", "robot.move", "audio.set_volume"])
        top, robot, volume = plan["steps"]
        self.assertEqual(top["status"], "done")                    # a read runs during ask
        self.assertEqual(robot["status"], "refused")
        self.assertEqual(robot["result"]["handedOffTo"], "hannah://robots")
        self.assertEqual(volume["risk"], "user")                     # from the catalog, not the model's "read"
        self.assertEqual(volume["status"], "proposed")
        notes = " ".join(plan["notes"])
        self.assertIn("system.wipe_everything", notes)
        self.assertIn("invalid", notes)
        self.assertEqual(plan["capabilities"], ["audio", "processes", "robot"])
        final = self.env.intelligence.approve(plan["id"], plan["hash"])
        self.assertEqual(self.env.broker.ran(), ["process.top", "audio.set_volume", "audio.status"])
        self.assertNotIn("robot.move", [c["action"] for c in self.env.broker.checks])
        self.assertEqual(final["status"], "done")
        # The model saw the catalog, as tools and in the prompt.
        body = self.model.requests[0]
        names = {tool["function"]["name"] for tool in body["tools"]}
        self.assertIn("service__restart", names)
        self.assertIn("devenv.prepare | privileged", body["messages"][0]["content"])

    def test_tool_calls_and_fenced_json_are_understood(self):
        ai = self.make(local={"endpoint": self.model.url, "model": "fake"})
        self.model.reply = {"role": "assistant", "content": None, "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "process__top", "arguments": json.dumps({"sort": "cpu", "limit": 2})}}]}
        plan = ai.ask("what is slow")
        self.assertEqual(plan["steps"][0]["params"], {"sort": "cpu", "limit": 2})
        self.model.reply = "Here you go:\n```json\n{\"understood\": \"Reboot\", \"steps\": [{\"action\": \"power.reboot\", \"params\": {}}]}\n```"
        plan = ai.ask("restart please")
        self.assertEqual([s["action"] for s in plan["steps"]], ["power.reboot"])
        self.assertEqual(plan["steps"][0]["risk"], "privileged")

    def test_a_broken_model_falls_back_to_rules(self):
        ai = self.make(local={"endpoint": self.model.url, "model": "fake"})
        self.model.reply = "I think you should reboot."
        plan = ai.ask("which app uses the most RAM")
        self.assertEqual(plan["source"], "rules")
        self.assertIn("built-in rules", " ".join(plan["notes"]))
        self.assertIn("blender", plan["answer"])

    def test_local_mode_refuses_a_non_loopback_endpoint(self):
        with self.assertRaises(configuration.ConfigError):
            configuration.endpoint({"local": {"endpoint": "http://192.168.1.5:11434/v1", "model": "m"}}, "local")
        self.assertTrue(configuration.is_local_endpoint("http://127.0.0.1:11434/v1"))
        self.assertTrue(configuration.is_local_endpoint("http://[::1]:8080/v1"))
        self.assertTrue(configuration.is_local_endpoint("unix:/run/user/1000/llama.sock"))
        self.assertFalse(configuration.is_local_endpoint("http://127.0.0.1.example.com/v1"))
        self.assertFalse(configuration.is_local_endpoint("https://api.example.com/v1"))
        ai = self.make(local={"endpoint": "http://10.0.0.9:11434/v1", "model": "m"})
        plan = ai.ask("which app uses the most RAM")
        self.assertEqual(plan["source"], "rules")
        self.assertIn("isn't a loopback address", " ".join(plan["notes"]))

    def test_cloud_gets_redacted_request_and_catalog_only(self):
        ai = self.make("cloud", cloud={"endpoint": self.model.url, "model": "big", "token": "tkn-123"})
        self.env.memory.remember("alice keeps the rover project in Projects", "project")
        self.model.plan({"understood": "Look at processes", "steps": [{"action": "process.top", "params": {}}]})
        home = self.env.home
        text = (f"my files in {home}/Projects and /home/alice/notes on alice-laptop at 192.168.1.20 and fe80::1ff:fe23:4567:890a "
                f"(mac 3c:22:fb:01:02:03, serial PF2XK9ZQ, S/N: ZX81-9932) for alice are slow, check the rover project")
        plan = ai.ask(text)
        sent = b"".join(self.model.raw).decode()
        for secret in ("alice", "192.168.1.20", "fe80::1ff", "3c:22:fb", "PF2XK9ZQ", "ZX81-9932", home, "blender"):
            self.assertFalse(secret in sent, f"{secret!r} reached the cloud model")
        user_text = self.model.requests[0]["messages"][1]["content"]
        for placeholder in ("<user>", "<hostname>", "<ip>", "<mac>", "<serial>", "~/Projects", "<home>"):
            self.assertIn(placeholder, user_text)
        self.assertNotIn("What you know about this user", self.model.requests[0]["messages"][0]["content"])
        self.assertEqual(self.model.requests[0]["_headers"]["authorization"], "Bearer tkn-123")
        notes = " ".join(plan["notes"])
        self.assertIn("was sent to big at 127.0.0.1", notes)
        self.assertIn("after removing", notes)
        self.assertEqual(plan["source"], "model:big@cloud")
        # Inspection happened after planning, so its result (blender) never reached the model.
        self.assertEqual(plan["steps"][0]["status"], "done")
        self.assertEqual(len(self.model.requests), 1)

    def test_local_model_gets_relevant_memories(self):
        ai = self.make(local={"endpoint": self.model.url, "model": "fake"})
        self.env.memory.remember("The rover project lives in ~/rover", "project")
        self.env.memory.remember("Prefers dark mode", "preference")
        self.model.plan({"understood": "x", "steps": []})
        ai.ask("open the rover project")
        system = self.model.requests[0]["messages"][0]["content"]
        self.assertIn("The rover project lives in ~/rover", system)
        self.assertNotIn("dark mode", system)

    def test_hybrid_keeps_system_data_off_the_cloud(self):
        ai = self.make("hybrid", local={"endpoint": CLOSED, "model": "small"}, cloud={"endpoint": self.model.url, "model": "big"})
        plan = ai.ask("why is alice-laptop slow")
        self.assertEqual(self.model.requests, [])
        self.assertEqual(plan["source"], "rules")
        self.assertIn("isn't sent to the cloud model", " ".join(plan["notes"]))
        self.model.plan({"understood": "Suspend", "steps": [{"action": "power.suspend", "params": {}}]})
        plan = ai.ask("put it to sleep in a bit")
        self.assertEqual(plan["source"], "model:big@cloud")
        self.assertEqual(len(self.model.requests), 1)

    def test_private_mode_uses_hannah_private_routing(self):
        ai = self.make("private", private={"endpoint": self.model.url, "token": "hk_test"})
        self.model.plan({"understood": "Suspend", "steps": [{"action": "power.suspend", "params": {}}]})
        plan = ai.ask("suspend now")
        body = self.model.requests[0]
        self.assertEqual(body["model"], "hannah-auto")
        self.assertEqual(body["hannah"], {"routing": {"mode": "private"}})
        self.assertEqual(body["_headers"]["authorization"], "Bearer hk_test")
        self.assertEqual(plan["source"], "model:hannah-auto@private")

    def test_server_rejecting_tools_is_retried_without_them(self):
        ai = self.make(local={"endpoint": self.model.url, "model": "fake"})

        # The first request (with tools) is answered 400; the retry without tools succeeds.
        calls = []
        original = self.model.httpd.RequestHandlerClass.do_POST

        def do_post(handler):
            length = int(handler.headers.get("Content-Length") or 0)
            body = json.loads(handler.rfile.read(length))
            calls.append("tools" in body)
            if "tools" in body:
                return handler._send(400, {"error": {"message": "tools unsupported"}})
            handler._send(200, {"choices": [{"message": {"role": "assistant", "content": json.dumps(
                {"understood": "Sleep", "steps": [{"action": "power.suspend", "params": {}}]})}}]})
        self.model.httpd.RequestHandlerClass.do_POST = do_post
        try:
            plan = ai.ask("sleep")
        finally:
            self.model.httpd.RequestHandlerClass.do_POST = original
        self.assertEqual(calls, [True, False])
        self.assertEqual([s["action"] for s in plan["steps"]], ["power.suspend"])


class RedactorTest(unittest.TestCase):
    def test_redacts_each_kind(self):
        r = Redactor(usernames=["bob"], hostnames=["bob-pc"], homes=["/home/bob"], serials=[])
        out, removed = r.redact("bob on bob-pc: /home/bob/x, 10.0.0.2, aa:bb:cc:dd:ee:ff, serial number C02XK1JHJGH5, bobby stays")
        self.assertEqual(out, "<user> on <hostname>: ~/x, <ip>, <mac>, serial number <serial>, bobby stays")
        self.assertEqual(set(removed), {"username", "hostname", "home path", "IP address", "MAC address", "serial number"})
        self.assertFalse(r.contains_system_data("put it to sleep"))


class RedirectTest(unittest.TestCase):
    def test_a_redirect_is_never_followed(self):
        # A model endpoint (or the memory sync server) answering 302 must not get the request, Authorization
        # header included, sent on to another address.
        import http.server
        import threading
        import urllib.error
        import urllib.request

        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                if self.path == "/models":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/models",
                                             headers={"Authorization": "Bearer k"})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                configuration.open_url(request, timeout=5)
            self.assertEqual(caught.exception.code, 302)
            self.assertEqual([path for path, _auth in seen], ["/models"])
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
