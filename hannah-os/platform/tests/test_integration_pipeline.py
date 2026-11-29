"""The real Intelligence pipeline against the real broker and catalog.

Only the Linux machine is a recording (tests/fakeroot.py: /proc, /sys, /dev and
/etc of an Ubuntu system) and the commands are scripted (brokerkit's
FakeExecutor). Everything between the request and the report is the
production code, so a field the catalog returns under a name the planner
doesn't read shows up here as a wrong answer.
"""
import os
import tempfile
import unittest

from hannah_os.intelligence.link import BrokerLink
from hannah_os.intelligence.pipeline import Intelligence
from hannah_os.memory import Memory

from tests import fakeroot
from tests.brokerkit import Harness


class PipelineAgainstRealBroker(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        fakeroot.build(self.root.name)
        self._old = os.environ.get("HANNAH_OS_SYSROOT")
        os.environ["HANNAH_OS_SYSROOT"] = self.root.name
        self.state = tempfile.TemporaryDirectory()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("HANNAH_OS_SYSROOT", None)
        else:
            os.environ["HANNAH_OS_SYSROOT"] = self._old
        self.root.cleanup()
        self.state.cleanup()

    def intelligence(self, harness):
        return Intelligence(broker=BrokerLink(path=harness.socket), config={"privacy": "local"},
                            memory=Memory(os.path.join(self.state.name, "m.sqlite")),
                            history_path=os.path.join(self.state.name, "plans.json"), home=harness.home)

    def test_most_memory_names_the_real_top_process(self):
        with Harness() as harness:
            plan = self.intelligence(harness).ask("Find which application is using the most RAM")
        print("RAM:", plan.get("answer") or plan.get("report"))
        self.assertEqual(plan["status"], "done")
        top = plan["inspected"][0]["result"]["processes"][0]
        self.assertIn(top["name"], plan["report"])
        self.assertRegex(plan["report"], r"\d+(\.\d+)? (MB|GB|KB|kB|MiB|GiB)")

    def test_overheating_reads_the_real_sensors(self):
        with Harness() as harness:
            plan = self.intelligence(harness).ask("Check whether my computer is overheating")
        print("HEAT:", plan.get("answer") or plan.get("report"))
        self.assertEqual(plan["status"], "done")
        self.assertNotIn("No temperature sensor could be read", plan["report"])
        self.assertRegex(plan["report"], r"\d+°C")

    def test_restart_service_plan_uses_the_real_policy(self):
        with Harness() as harness:
            harness.executor.on(["systemctl", "show"], stdout="ActiveState=active\nSubState=running\nResult=success\n")
            brain = self.intelligence(harness)
            plan = brain.ask("restart the cups service")
            print("PLAN:", [(s["action"], s["params"], s["decision"]) for s in plan["steps"]])
            step = [s for s in plan["steps"] if s["action"] == "service.restart"][0]
            self.assertEqual(step["risk"], "privileged")
            self.assertEqual(step["decision"]["polkitAction"], "org.hannah.os.privileged")
            done = brain.approve(plan["id"], plan["hash"])
            print("DONE:", done["status"], done.get("report"))
            self.assertEqual(done["status"], "done")
            self.assertEqual(harness.authorizer.calls[0][0], "org.hannah.os.privileged")
            self.assertTrue(any(c["argv"][:2] == ["systemctl", "restart"] for c in harness.executor.calls))

    def test_robot_mission_is_never_sent_to_the_broker(self):
        with Harness() as harness:
            brain = self.intelligence(harness)
            plan = brain.ask("Start my approved robot mission")
            done = brain.approve(plan["id"], plan["hash"]) if plan.get("approvable") else plan
            self.assertFalse(any("robot" in str(c["argv"]) for c in harness.executor.calls))
            self.assertNotIn('"robot.mission.start"', harness.audit_text() if os.path.exists(harness.audit_path) else "")
            self.assertTrue(any(s.get("status") == "refused" for s in done["steps"] if s["action"].startswith("robot.")))


if __name__ == "__main__":
    unittest.main()
