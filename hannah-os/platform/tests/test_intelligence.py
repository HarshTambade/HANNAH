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
        self.assertIn("Restart a service — done and checked: service.restart checked", final["report"])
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

    def test_apps_methods_over_the_socket(self):
        with rpc.Client(self.path) as client:
            with self.assertRaises(rpc.RpcError) as caught:
                client.call("apps.info", {"source": "apt", "id": "vlc; reboot"})
            self.assertEqual(caught.exception.code, "invalid-params")
            with self.assertRaises(rpc.RpcError) as caught:
                client.call("apps.search", {"query": "-o APT::x"})
            self.assertEqual(caught.exception.code, "invalid-params")
            with self.assertRaises(rpc.RpcError) as caught:
                client.call("apps.plan", {"op": "launch", "desktop_id": "vlc.desktop", "exec": "/bin/sh"})
            self.assertEqual(caught.exception.code, "invalid-params")
            self.assertEqual(client.call("apps.info", {"source": "deb", "id": "vlc"}), {"ok": True})   # the fake broker's answer
            self.assertEqual(self.env.broker.runs[-1]["params"], {"source": "apt", "id": "vlc"})
            plan = client.call("apps.plan", {"op": "launch", "desktop_id": "vlc.desktop"})
            self.assertEqual(plan["status"], "proposed")
            self.assertEqual(self.env.launcher.spawned, [])


def _info(source, package_id, responses, tools):
    from _util import recording
    from hannah_os.apps.info import package_info
    with recording(responses, tools=tools):
        return package_info(source, package_id, desktop_dirs=[], home="/nonexistent", dpkg_info="/nonexistent")


def _fixture(name):
    with open(os.path.join(os.path.dirname(__file__), "fixtures", name), encoding="utf-8") as handle:
        return handle.read()


class AppsPlanTest(unittest.TestCase):
    """Install, remove and open: the plan shows the source and permissions, and nothing runs before approval."""

    def setUp(self):
        from hannah_os.apps import sources
        gimp = _info("flatpak", "org.gimp.GIMP", {tuple(sources.FLATPAK_REMOTES): (0, _fixture("flatpak-info-remotes.txt")),
                                                  ("flatpak", "info", "org.gimp.GIMP"): (0, _fixture("flatpak-info-gimp.txt")),
                                                  ("flatpak", "info", "--show-permissions"): (0, _fixture("flatpak-info-permissions-gimp.txt"))},
                     {"flatpak"})
        obs = _info("apt", "obs-studio", {("apt-cache", "policy"): (0, _fixture("apt-cache-show-policy-ppa.txt")),
                                          ("apt-cache", "show"): (100, "", "E: none")}, {"apt-cache"})
        self.infos = {"org.gimp.GIMP": gimp, "obs-studio": obs}
        self.env = Env({"apps.info": lambda p: self.infos.get(p["id"], {"error": "unknown"}),
                        "apps.list": {"deb": [], "snap": [], "flatpak": [{"source": "flatpak", "id": "org.gimp.GIMP", "name": "GIMP"}],
                                      "desktop": [{"id": "org.gimp.GIMP.desktop", "name": "GNU Image Manipulation Program",
                                                   "source": "flatpak", "package": "org.gimp.GIMP"},
                                                  {"id": "vlc.desktop", "name": "VLC media player", "source": "deb", "package": "vlc"}]}})
        self.ai = self.env.intelligence

    def tearDown(self):
        self.env.close()

    def test_install_step_carries_source_and_flatpak_permissions(self):
        plan = self.ai.ask("install org.gimp.GIMP from flatpak")
        step = plan["steps"][0]
        self.assertEqual((step["action"], step["params"]), ("apps.install", {"source": "flatpak", "id": "org.gimp.GIMP"}))
        self.assertEqual(step["status"], "proposed")
        self.assertTrue(step["needsApproval"])
        package = step["package"]
        self.assertEqual((package["source"], package["origin"], package["verified"]), ("flatpak", "flathub", True))
        self.assertTrue(package["broadPermissions"])
        self.assertIn("Can read and change all your files and most of the system.", package["permissions"])
        self.assertIn("Source: flatpak, flathub (verified).", step["why"])
        self.assertIn("Permissions: Can read and change all your files", step["why"])
        self.assertEqual(self.env.broker.ran(), ["apps.info"])            # looked, changed nothing
        self.assertEqual([i["action"] for i in plan["inspected"]], ["apps.info"])

    def test_install_from_an_unverified_source_is_refused_before_approval(self):
        plan = self.ai.plan_app("install", {"source": "apt", "id": "obs-studio"})
        step = plan["steps"][0]
        self.assertEqual(step["status"], "refused")
        self.assertIn("PPA", step["error"]["message"])
        self.assertFalse(step["package"]["verified"])
        self.assertFalse(plan["approvable"])
        self.assertNotIn("apps.install", self.env.broker.ran())

    def test_remove_from_the_apps_screen_and_from_words(self):
        plan = self.ai.plan_app("remove", {"source": "flatpak", "id": "org.gimp.GIMP"})
        self.assertEqual(plan["steps"][0]["package"]["origin"], "flathub")
        self.assertEqual(plan["source"], "app")
        final = self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(final["steps"][0]["status"], "done")
        self.assertIn("apps.remove", self.env.broker.ran())
        worded = self.ai.ask("uninstall the GNU Image Manipulation Program")
        self.assertEqual(worded["steps"][0]["params"], {"source": "flatpak", "id": "org.gimp.GIMP"})

    def test_plan_app_rejects_injected_parameters(self):
        for op, params in (("install", {"source": "apt", "id": "vlc; reboot"}), ("install", {"source": "pip", "id": "x"}),
                           ("install", {"source": "apt", "id": "vlc", "remote": "ppa"}), ("launch", {"desktop_id": "../x.desktop"}),
                           ("launch", {"desktop_id": "vlc.desktop", "exec": "sh"}), ("update", {"source": "pip"}), ("shell", {})):
            with self.assertRaises(rpc.RpcError, msg=(op, params)):
                self.ai.plan_app(op, params)
        self.assertEqual(self.env.broker.runs, [])

    def test_launch_is_approved_then_run_in_the_session_not_by_the_broker(self):
        plan = self.ai.plan_app("launch", {"desktop_id": "org.gimp.GIMP.desktop"})
        step = plan["steps"][0]
        self.assertEqual((step["risk"], step["status"]), ("user", "proposed"))
        self.assertTrue(step["decision"]["needsConfirmation"])
        self.assertIn("not the broker", step["decision"]["reason"])
        self.assertEqual(self.env.launcher.spawned, [])                   # nothing before approval
        final = self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(final["steps"][0]["status"], "done")
        self.assertEqual([s["argv"] for s in self.env.launcher.spawned], [["flatpak", "run", "org.gimp.GIMP"]])
        self.assertNotIn("apps.launch", self.env.broker.ran())
        from hannah_os.audit import AuditLog
        records = AuditLog(self.env.launcher.audit_path, recover=False).tail()
        self.assertEqual(records[-1]["plan_hash"], plan["hash"])
        self.assertEqual(records[-1]["request_id"], f"{plan['id']}:0")

    def test_launch_refuses_an_unknown_id(self):
        plan = self.ai.plan_app("launch", {"desktop_id": "not-installed.desktop"})
        self.assertEqual(plan["steps"][0]["status"], "refused")
        self.assertIn("No installed application", plan["steps"][0]["error"]["message"])
        self.assertFalse(plan["approvable"])
        with self.assertRaises(rpc.RpcError):
            self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(self.env.launcher.spawned, [])

    def test_open_app_in_words(self):
        plan = self.ai.ask("open vlc")
        self.assertEqual((plan["steps"][0]["action"], plan["steps"][0]["params"]), ("apps.launch", {"desktop_id": "vlc.desktop"}))
        nothing = self.ai.ask("open photoshop")
        self.assertEqual(nothing["steps"], [])
        self.assertIn("No app you can open", " ".join(nothing["notes"]))

    def test_permissions_question_is_answered_from_apps_info(self):
        plan = self.ai.ask("what permissions does gimp have?")
        self.assertEqual(plan["status"], "done")
        self.assertEqual([i["action"] for i in plan["inspected"]], ["apps.list", "apps.info"])
        self.assertIn("all your files", plan["answer"])
        self.assertIn("flathub (verified)", plan["answer"])
        self.assertEqual(plan["steps"], [])


class ReservedMethodsTest(unittest.TestCase):
    def setUp(self):
        self.env = Env({})
        self.ctx = rpc.Context(peer=rpc.PeerCredentials(os.getuid(), os.getgid(), os.getpid()), server=None)

    def tearDown(self):
        self.env.close()

    def test_absent_modules_answer_not_available(self):
        from hannah_os.intelligence import server
        missing = lambda name: (_ for _ in ()).throw(ModuleNotFoundError(f"No module named {name!r}", name=name))
        for method in server.RESERVED:
            params = {"search.query": {"text": "notes"}, "assistant.pause": {"paused": True},
                      "context.set": {"enabled": False}}.get(method, {})
            with self.assertRaises(rpc.RpcError) as caught:
                server.reserved_call(method, params, os.getuid(), importer=missing)
            self.assertEqual(caught.exception.code, "not-available", method)
        self.assertIn("not-available", api.ERROR_CODES)

    def test_thin_calls_check_params_and_pass_the_uid(self):
        import types
        from hannah_os.intelligence import server
        seen = []
        module = types.SimpleNamespace(query=lambda text, kinds, limit, uid: seen.append((text, kinds, limit, uid)) or {"results": []},
                                       set=lambda **kw: seen.append(kw) or kw)
        self.assertEqual(server.reserved_call("search.query", {"text": "rover", "kinds": ["files"]}, 1000, importer=lambda n: module),
                         {"results": []})
        self.assertEqual(seen[0], ("rover", ["files"], 20, 1000))
        server.reserved_call("context.set", {"enabled": True}, 1000, importer=lambda n: module)
        self.assertEqual(seen[1], {"enabled": True, "uid": 1000})
        for method, params in (("search.query", {"text": ""}), ("search.query", {"text": "x", "uid": 0}),
                               ("context.set", {"enabled": "yes"}), ("search.query", {"text": "x", "kinds": ["../etc"]})):
            with self.assertRaises(rpc.RpcError) as caught:
                server.reserved_call(method, params, 1000, importer=lambda n: module)
            self.assertEqual(caught.exception.code, "invalid-params", (method, params))

    def test_a_part_with_another_signature_is_not_available_not_internal(self):
        import types
        from hannah_os.intelligence import server
        module = types.SimpleNamespace(query=lambda text: {"results": []},                 # no kinds/limit/uid
                                       pause=lambda when, why: None,                       # other names
                                       status=lambda: (_ for _ in ()).throw(TypeError("bug inside status")))
        for method, params in (("search.query", {"text": "rover"}), ("assistant.pause", {"paused": True})):
            with self.assertRaises(rpc.RpcError) as caught:
                server.reserved_call(method, params, 1000, importer=lambda n: module)
            self.assertEqual(caught.exception.code, "not-available", method)
            self.assertIn("doesn't take the arguments", caught.exception.message)
        with self.assertRaises(TypeError):                                                # the function's own failure stays its own
            server.reserved_call("assistant.status", {}, 1000, importer=lambda n: module)

        class OldMemory:
            def kinds(self, uid):
                return []
        with self.assertRaises(rpc.RpcError) as caught:
            handlers(self.env.intelligence, OldMemory())["memory.kinds"](self.ctx, {})
        self.assertEqual(caught.exception.code, "not-available")

    def test_memory_methods_need_the_memory_to_have_them(self):
        class Plain:   # a memory store without the P07 methods
            pass
        table = handlers(self.env.intelligence, Plain())
        for method, params in (("memory.kinds", {}), ("memory.update", {"id": 3, "text": "x"}),
                               ("memory.set_kind_enabled", {"kind": "activity", "enabled": False})):
            with self.assertRaises(rpc.RpcError) as caught:
                table[method](self.ctx, params)
            self.assertEqual(caught.exception.code, "not-available", method)
        calls = []

        class WithKinds:
            def set_kind_enabled(self, kind, enabled):
                calls.append((kind, enabled))
                return {"kind": kind, "enabled": enabled}
        table = handlers(self.env.intelligence, WithKinds())
        self.assertEqual(table["memory.set_kind_enabled"](self.ctx, {"kind": "activity", "enabled": False}), {"kind": "activity", "enabled": False})
        with self.assertRaises(rpc.RpcError):
            table["memory.set_kind_enabled"](self.ctx, {"kind": "activity"})
        self.assertEqual(calls, [("activity", False)])


if __name__ == "__main__":
    unittest.main()
