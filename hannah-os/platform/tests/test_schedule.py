"""Scheduled requests: the schedule subset, the unit files, the timers.* actions and the pipeline around them."""
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from brokerkit import Harness
from fakes import Env
from hannah_os import cli
from hannah_os.actions import REGISTRY
from hannah_os.intelligence import schedule as sched
from hannah_os.intelligence.link import BrokerLink


class ScheduleSyntaxTest(unittest.TestCase):
    def test_only_the_strict_subset_is_accepted(self):
        for good in ("hourly", "daily", "weekly", "monthly", "*-*-* 07:30:00", "*-*-* 23:59:00", "Mon *-*-* 09:00:00",
                     "Mon,Wed,Fri *-*-* 18:15:00"):
            self.assertTrue(sched.valid_schedule(good), good)
        for bad in ("minutely", "*-*-* 24:00:00", "*-*-* 7:30:00", "*-*-* 07:30:15", "*:0/1", "daily\nExecStart=/bin/sh",
                    "Mon,Mon *-*-* 09:00:00", "2024-*-* 07:00:00", "daily; reboot", "", None, 5, "Funday *-*-* 01:00:00"):
            self.assertFalse(sched.valid_schedule(bad), bad)

    def test_plain_words_become_a_schedule(self):
        cases = {
            "check disk space every morning": ("check disk space", "*-*-* 08:00:00"),
            "Check disk space every morning at 6:45": ("Check disk space", "*-*-* 06:45:00"),
            "every day at 9pm check for updates": ("check for updates", "*-*-* 21:00:00"),
            "organize my downloads weekly": ("organize my downloads", "weekly"),
            "show memory use hourly": ("show memory use", "hourly"),
            "check the temperature every Friday at 5pm": ("check the temperature", "Fri *-*-* 17:00:00"),
            "list failed services daily": ("list failed services", "daily"),
            "schedule check disk space every weekday": ("check disk space", "Mon,Tue,Wed,Thu,Fri *-*-* 09:00:00"),
        }
        for text, expected in cases.items():
            self.assertEqual(sched.parse_recurrence(text), expected, text)
        for text in ("check disk space", "every morning", "what is everyday carry"):
            self.assertIsNone(sched.parse_recurrence(text), text)
        self.assertEqual(sched.describe("*-*-* 08:00:00"), "every day at 08:00")
        self.assertEqual(sched.describe("Mon,Fri *-*-* 09:00:00"), "every Monday and Friday at 09:00")

    def test_job_names_are_safe_and_distinct(self):
        name = sched.job_name("Check disk space; rm -rf ~ $(reboot)", "daily")
        self.assertRegex(name, r"\A" + sched.NAME + r"\Z")
        self.assertNotEqual(sched.job_name("check disk", "daily"), sched.job_name("check disk", "hourly"))


class UnitFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.calls = []
        self.fail_on = None

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, argv):
        self.calls.append(argv)
        if self.fail_on and argv[:len(self.fail_on)] == self.fail_on:
            return 1, "Failed to connect to bus"
        return 0, ""

    def test_create_list_remove(self):
        done = sched.create("disk-check", "*-*-* 08:00:00", "check disk space $HOME %h", ["disk.usage"], home=self.home,
                            runner=self.runner)
        units = os.path.join(self.home, ".config", "systemd", "user")
        self.assertEqual(done["unitPath"], os.path.join(units, "hannah-schedule-disk-check.timer"))
        with open(os.path.join(units, "hannah-schedule-disk-check.service")) as handle:
            service = handle.read()
        with open(os.path.join(units, "hannah-schedule-disk-check.timer")) as handle:
            timer = handle.read()
        self.assertIn("-m hannah_os.cli ask --scheduled disk-check\n", service)
        self.assertNotIn("check disk space", service + timer)              # no request text in a unit file
        self.assertNotIn("$HOME", service + timer)
        self.assertIn("OnCalendar=*-*-* 08:00:00\n", timer)
        self.assertIn("WantedBy=timers.target", timer)
        job_path = os.path.join(self.home, ".config", "hannah", "schedules", "disk-check.json")
        self.assertEqual(os.stat(job_path).st_mode & 0o777, 0o600)
        self.assertEqual(sched.load_job("disk-check", self.home)["request"], "check disk space $HOME %h")
        self.assertEqual(self.calls, [["systemctl", "--user", "daemon-reload"],
                                      ["systemctl", "--user", "enable", "--now", "hannah-schedule-disk-check.timer"]])
        listed = sched.list_jobs(self.home)
        self.assertEqual([(j["name"], j["when"], j["installed"]) for j in listed], [("disk-check", "every day at 08:00", True)])
        with self.assertRaises(sched.ScheduleError) as caught:
            sched.create("disk-check", "daily", "again", [], home=self.home, runner=self.runner)
        self.assertEqual(caught.exception.reason, "exists")
        removed = sched.remove("disk-check", home=self.home, runner=self.runner)
        self.assertEqual(len(removed["removed"]), 3)
        self.assertEqual(self.calls[-2], ["systemctl", "--user", "disable", "--now", "hannah-schedule-disk-check.timer"])
        self.assertEqual(sched.list_jobs(self.home), [])
        with self.assertRaises(sched.ScheduleError):
            sched.remove("disk-check", home=self.home, runner=self.runner)

    def test_a_failed_enable_leaves_nothing_behind(self):
        self.fail_on = ["systemctl", "--user", "enable"]
        with self.assertRaises(sched.ScheduleError) as caught:
            sched.create("disk-check", "daily", "check disk space", [], home=self.home, runner=self.runner)
        self.assertIn("Failed to connect to bus", str(caught.exception))
        leftovers = [f for d, _s, fs in os.walk(self.home) for f in fs]
        self.assertEqual(leftovers, [])

    def test_bad_input_and_root_are_refused(self):
        for name, schedule in (("../evil", "daily"), ("ok", "*:*:*"), ("Upper", "daily")):
            with self.assertRaises(sched.ScheduleError):
                sched.create(name, schedule, "x", [], home=self.home, runner=self.runner)
        with mock.patch("os.geteuid", return_value=0):
            with self.assertRaises(sched.ScheduleError) as caught:
                sched.create("ok", "daily", "x", [], home=self.home, runner=self.runner)
        self.assertEqual(caught.exception.reason, "refused")
        self.assertEqual(self.calls, [])

    def test_helper_cli_prints_json(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.home, ".config")}), \
                mock.patch("sys.stdout", out), mock.patch.object(sched, "systemctl_runner", self.runner):
            code = sched.main(["create", "--name", "n1", "--schedule", "hourly", "--actions", "disk.usage", "--", "check", "disk"])
            self.assertEqual(code, 0, out.getvalue())
            sched.main(["list"])
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(lines[0]["request"], "check disk")
        self.assertEqual(lines[1]["timers"][0]["actions"], ["disk.usage"])


class TimerActionsTest(unittest.TestCase):
    def test_only_reads_and_user_changes_may_be_scheduled(self):
        create = REGISTRY.get("timers.create")
        good = {"name": "disk-check", "schedule": "daily", "request": "check disk space", "actions": ["disk.usage", "files.organize"]}
        self.assertEqual(create.check_params(good), [])
        for actions in (["service.restart"], ["users.delete"], ["gpio.set"], ["robot.move"], ["timers.create"], ["no.such"]):
            self.assertTrue(create.check_params(dict(good, actions=actions)), actions)
        self.assertTrue(create.check_params(dict(good, schedule="*:0/5")))
        self.assertTrue(create.check_params(dict(good, request="line\nExecStart=/bin/sh")))
        self.assertTrue(create.check_params(dict(good, _caller={"uid": 0, "home": "/root"})))
        argv = create.build(good)[0]
        self.assertEqual(argv[-2:], ["--", "check disk space"])
        self.assertEqual({a.runs_as for a in REGISTRY.all() if a.id.startswith("timers.")}, {"caller"})

    def test_through_the_broker_it_runs_as_the_caller(self):
        with Harness() as h:
            for tool in ("systemctl",):
                path = os.path.join(h.bin, tool)
                if not os.path.exists(path):
                    with open(path, "w") as handle:
                        handle.write("#!/bin/sh\nexit 99\n")
                    os.chmod(path, 0o755)
            unit = os.path.join(h.home, ".config/systemd/user/hannah-schedule-disk-check.timer")
            h.executor.on([sched.sys.executable, "-m", "hannah_os.intelligence.schedule", "create"],
                          stdout=json.dumps({"ok": True, "request": "check disk space", "when": "every day at midnight", "unitPath": unit}))
            os.makedirs(os.path.dirname(unit))
            open(unit, "w").close()
            answer = h.run("timers.create", {"name": "disk-check", "schedule": "daily", "request": "check disk space",
                                             "actions": ["disk.usage"]}, confirmed=True)
            self.assertEqual(answer["status"], "done")
            call = h.executor.calls[-1]
            self.assertIsNotNone(call["identity"])                       # dropped to the caller, not root
            self.assertEqual(call["argv"][-2:], ["--", "check disk space"])
            with self.assertRaises(Exception):
                h.run("timers.create", {"name": "x", "schedule": "daily", "request": "reboot", "actions": ["power.reboot"]},
                      confirmed=True)


class PipelineScheduleTest(unittest.TestCase):
    def setUp(self):
        self.env = Env({"disk.usage": {"filesystems": [{"mount": "/", "percent": 40}]}})
        self.ai, self.broker = self.env.intelligence, self.env.broker

    def tearDown(self):
        self.env.close()

    def test_a_recurring_read_becomes_one_timer_step_to_approve(self):
        plan = self.ai.ask("check disk space every morning")
        self.assertEqual(plan["status"], "proposed")
        self.assertEqual([s["action"] for s in plan["steps"]], ["timers.create"])
        step = plan["steps"][0]
        self.assertEqual(step["params"]["schedule"], "*-*-* 08:00:00")
        self.assertEqual(step["params"]["request"], "check disk space")
        self.assertEqual(step["params"]["actions"], ["disk.usage"])
        self.assertTrue(step["needsApproval"])
        self.assertNotIn("timers.create", self.broker.ran())                # nothing scheduled before approval
        self.ai.approve(plan["id"], plan["hash"])
        self.assertEqual(self.broker.runs[-2]["action"], "timers.create")
        self.assertEqual(self.broker.ran()[-1], "timers.list")              # read back

    def test_privileged_or_destructive_requests_are_never_scheduled(self):
        for text in ("restart nginx every day at 7:30", "reboot every night", "delete the user guest every week"):
            plan = self.ai.ask(text)
            self.assertEqual(plan["status"], "failed", text)
            self.assertEqual(plan["steps"], [], text)
            self.assertIn("Nothing was scheduled.", " ".join(plan["notes"]), text)
        self.assertFalse([r for r in self.broker.runs if r["action"] not in ("service.status", "users.list", "disk.usage")])

    def write_job(self, name, request, actions):
        folder = os.path.join(self.env.home, ".config", "hannah", "schedules")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, f"{name}.json"), "w") as handle:
            json.dump({"request": request, "schedule": "daily", "actions": actions, "workspace": "default"}, handle)

    def test_a_scheduled_run_only_does_what_was_approved(self):
        self.write_job("tidy", f"organize the files in {self.env.home}", ["files.organize"])
        final = self.ai.run_scheduled("tidy")
        self.assertEqual(final["status"], "done")
        self.assertEqual(self.broker.ran(), ["files.organize"])
        self.assertTrue(self.broker.runs[0]["confirmed"])
        self.assertEqual(self.env.notifier.shown[-1]["summary"], "HANNAH: done")
        # The same request, approved only for reading: the change isn't made, and the person is told.
        self.write_job("tidy-read", f"organize the files in {self.env.home}", ["disk.usage"])
        final = self.ai.run_scheduled("tidy-read")
        self.assertEqual(final["status"], "failed")
        self.assertIn("wasn't approved", final["report"])
        self.assertEqual(self.broker.ran(), ["files.organize"])
        self.assertEqual(self.env.notifier.shown[-1]["summary"], "HANNAH: a scheduled request didn't run")

    def test_a_scheduled_job_that_turned_privileged_is_not_run_even_if_listed(self):
        self.write_job("restart", "restart nginx", ["service.restart"])
        final = self.ai.run_scheduled("restart")
        self.assertEqual(final["status"], "failed")
        self.assertNotIn("service.restart", self.broker.ran())

    def test_reads_only_job_and_the_cli_entry_point(self):
        self.write_job("disk", "check disk space", ["disk.usage"])
        out = io.StringIO()
        code = cli.main(["ask", "--scheduled", "disk"], out=out, backend=cli.Backend(os.path.join(self.env.tmp, "none.sock"),
                                                                                       in_process=lambda: self.ai),
                        broker=BrokerLink(self.broker.path))
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("disk", out.getvalue().lower())
        self.assertEqual(self.env.notifier.shown[-1]["summary"], "HANNAH: done")
        with self.assertRaises(Exception):
            self.ai.run_scheduled("missing")


if __name__ == "__main__":
    unittest.main()
