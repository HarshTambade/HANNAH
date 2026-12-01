"""A skill can't confirm its own changes unless the person allowed that skill, per user and per skill."""
import json
import os
import tempfile
import unittest

from brokerkit import FakeAuthorizer, Harness
from fakes import Env

from hannah_os import rpc
from hannah_os.actions import REGISTRY
from hannah_os.skills import assign, package, skills_root
from hannah_os.skills.proxy import SkillProxy

WEATHER, INVOICE = "com.example.weather", "com.example.invoice"
DECLARED = ["files.mkdir", "service.restart", "robot.move", "skills.allow_unattended"]


def install_stub(home, skill_id):
    os.makedirs(os.path.join(skills_root(home), skill_id), exist_ok=True)


class ProxyConfirmationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.alice = os.path.join(self.tmp.name, "alice")
        self.bob = os.path.join(self.tmp.name, "bob")
        for home in (self.alice, self.bob):
            for skill_id in (WEATHER, INVOICE):
                install_stub(home, skill_id)
        self.authorizer = FakeAuthorizer(grant=True)
        self.h = Harness(authorizer=self.authorizer).__enter__()
        os.makedirs(os.path.join(self.h.home, "Projects"), exist_ok=True)   # so files.mkdir verifies
        self.proxies = []

    def tearDown(self):
        for proxy in self.proxies:
            proxy.stop()
        self.h.__exit__(None, None, None)
        self.tmp.cleanup()

    def proxy(self, skill_id=WEATHER, home=None):
        p = SkillProxy(os.path.join(self.tmp.name, f"p{len(self.proxies)}.sock"), DECLARED, skill_id,
                       upstream=self.h.socket, home=home or self.alice).start()
        self.proxies.append(p)
        return p

    def run_via(self, proxy, action, params, confirmed=True):
        return rpc.call(proxy.path, "broker.run", {"action": action, "params": params, "confirmed": confirmed})

    def mkdir(self, proxy):
        return self.run_via(proxy, "files.mkdir", {"path": os.path.join(self.h.home, "Projects")})

    def test_refused_by_default_with_how_to_allow(self):
        proxy = self.proxy()
        with self.assertRaises(rpc.RpcError) as caught:
            self.mkdir(proxy)
        error = caught.exception
        self.assertEqual(error.code, "needs-confirmation")
        self.assertIn("skills can't confirm their own changes", error.message)
        self.assertIn("skills.allow_unattended", error.message)
        self.assertEqual(error.data["allowWith"], {"action": "skills.allow_unattended", "params": {"id": WEATHER, "allowed": True}})
        self.assertEqual(proxy.stripped, ["files.mkdir"])
        self.assertEqual(self.h.executor.calls, [])
        self.assertEqual(self.h.audit.tail(1)[0]["status"], "needs-confirmation")

    def test_allowed_after_the_setting_and_stopped_again(self):
        proxy = self.proxy()
        assign.allow_unattended(WEATHER, True, home=self.alice)
        self.assertEqual(self.mkdir(proxy)["status"], "done")
        self.assertEqual(len(self.h.executor.calls), 1)
        assign.allow_unattended(WEATHER, False, home=self.alice)               # read again on every call
        with self.assertRaises(rpc.RpcError) as caught:
            self.mkdir(proxy)
        self.assertEqual(caught.exception.code, "needs-confirmation")

    def test_setting_is_per_user_and_per_skill(self):
        assign.allow_unattended(WEATHER, True, home=self.alice)
        self.assertEqual(self.mkdir(self.proxy(WEATHER, self.alice))["status"], "done")
        for skill_id, home in ((INVOICE, self.alice), (WEATHER, self.bob)):
            with self.assertRaises(rpc.RpcError) as caught:
                self.mkdir(self.proxy(skill_id, home))
            self.assertEqual(caught.exception.code, "needs-confirmation")
        self.assertEqual(assign.load_unattended(self.alice), [WEATHER])
        self.assertEqual(assign.load_unattended(self.bob), [])

    def test_privileged_still_needs_polkit_and_safety_critical_is_refused(self):
        proxy = self.proxy()
        with self.assertRaises(rpc.RpcError) as caught:
            self.run_via(proxy, "service.restart", {"unit": "cups.service"})
        self.assertEqual(caught.exception.code, "needs-confirmation")
        self.assertEqual(self.authorizer.calls, [])
        assign.allow_unattended(WEATHER, True, home=self.alice)
        try:
            self.run_via(proxy, "service.restart", {"unit": "cups.service"})
        except rpc.RpcError as error:
            self.assertEqual(error.code, "not-verified")    # it ran; the fake systemd just can't show it running
        self.assertEqual([c[0] for c in self.authorizer.calls], ["org.hannah.os.privileged"])
        self.assertTrue(self.h.executor.calls)
        self.authorizer.grant = False
        with self.assertRaises(rpc.RpcError) as caught:
            self.run_via(proxy, "service.restart", {"unit": "cups.service"})
        self.assertEqual(caught.exception.code, "not-authorized")
        with self.assertRaises(rpc.RpcError) as caught:
            self.run_via(proxy, "robot.move", {})
        self.assertIn(caught.exception.code, ("refused", "invalid-params"))

    def test_a_skill_can_never_grant_the_setting(self):
        assign.allow_unattended(WEATHER, True, home=self.alice)
        proxy = self.proxy()
        with self.assertRaises(rpc.RpcError) as caught:
            self.run_via(proxy, "skills.allow_unattended", {"id": INVOICE, "allowed": True})
        self.assertEqual(caught.exception.code, "needs-confirmation")
        self.assertIn("only you can", caught.exception.message)
        self.assertNotIn("allowWith", caught.exception.data)
        self.assertEqual(assign.load_unattended(self.alice), [WEATHER])


class SettingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        install_stub(self.home, WEATHER)

    def tearDown(self):
        self.tmp.cleanup()

    def test_store_list_and_forget(self):
        with self.assertRaises(assign.AssignError) as caught:
            assign.allow_unattended(INVOICE, True, home=self.home)
        self.assertEqual(caught.exception.reason, "not-installed")
        assign.assign(WEATHER, agent="coder", home=self.home)
        assign.allow_unattended(WEATHER, True, home=self.home)
        self.assertTrue(assign.unattended(WEATHER, self.home))
        self.assertEqual(assign.assigned(WEATHER, self.home)["agents"], ["coder"])     # assignments kept alongside
        assign.unassign(WEATHER, agent="coder", home=self.home)
        self.assertTrue(assign.unattended(WEATHER, self.home))                        # and the setting survives them
        self.assertEqual(os.stat(assign.path(self.home)).st_mode & 0o777, 0o600)
        os.makedirs(os.path.join(skills_root(self.home), WEATHER, "1.0.0"))
        rows = package.installed(self.home)                                             # skills.list shows the setting
        self.assertEqual([(r["id"], r["unattended"]) for r in rows], [(WEATHER, True)])
        assign.forget_skill(WEATHER, home=self.home)
        self.assertFalse(assign.unattended(WEATHER, self.home))
        with open(assign.path(self.home), "w") as handle:                               # malformed means not allowed
            json.dump({"unattended": "com.example.weather"}, handle)
        self.assertFalse(assign.unattended(WEATHER, self.home))

    def test_action_is_user_risk_and_builds_the_cli_call(self):
        act = REGISTRY.get("skills.allow_unattended")
        self.assertEqual(act.risk.value, "user")
        self.assertEqual(act.build({"id": WEATHER, "allowed": True})[0][-3:], ["allow-unattended", WEATHER, "yes"])
        self.assertEqual(act.build({"id": WEATHER, "allowed": False})[0][-1], "no")
        self.assertTrue(act.check_params({"id": WEATHER}))


class PlannerTest(unittest.TestCase):
    def setUp(self):
        self.env = Env({"skills.list": {"skills": [{"id": WEATHER, "name": "Weather"}, {"id": INVOICE, "name": "Invoice"}]}})

    def tearDown(self):
        self.env.close()

    def test_requests_map_to_the_setting(self):
        for text, allowed in (("let the weather skill change my files without asking", True),
                              ("allow skill com.example.invoice to make changes on its own", True),
                              ("stop letting the Weather skill change things without asking", False),
                              ("make the invoice skill ask me first", False)):
            plan = self.env.intelligence.ask(text)
            self.assertEqual(len(plan["steps"]), 1, (text, plan))
            step = plan["steps"][0]
            self.assertEqual((step["action"], step["risk"]), ("skills.allow_unattended", "user"), text)
            expected = WEATHER if "weather" in text.lower() else INVOICE
            self.assertEqual(step["params"], {"id": expected, "allowed": allowed}, text)
        self.assertIn("name the skill", " ".join(self.env.intelligence.ask("let my skill run without asking")["notes"]))


if __name__ == "__main__":
    unittest.main()
