"""Each spec example request, planned by the rules against a fake broker over a real socket."""
import os
import unittest

from fakes import Env

THERMAL_OK = {"sensors": [{"label": "Package id 0", "celsius": 52.0, "high": 80.0, "critical": 100.0},
                          {"label": "nvme", "celsius": 41.0, "critical": 85.0}]}
THERMAL_HOT = {"sensors": [{"label": "Package id 0", "celsius": 93.0, "high": 80.0, "critical": 100.0}]}
THERMAL_NEAR_CRIT = {"sensors": [{"label": "acpitz", "celsius": 79.0, "critical": 85.0}]}
TOP = {"processes": [{"pid": 4242, "name": "firefox", "rss": 2_400_000_000, "cpu_percent": 12.5},
                     {"pid": 977, "name": "code", "rss": 900_000_000, "cpu_percent": 3.0}]}
BT = {"devices": [{"address": "AA:BB:CC:DD:EE:01", "name": "WH-1000XM4", "paired": True, "connected": False},
                  {"address": "AA:BB:CC:DD:EE:02", "name": "MX Keys", "paired": True, "connected": True}]}
LOGS = {"lines": ["Started nginx.", "nginx: [emerg] bind() to 0.0.0.0:80 failed (98: Address already in use)",
                  "nginx.service: Main process exited, code=exited, status=1/FAILURE", "nginx.service: Failed with result 'exit-code'."]}


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.env = Env({"thermal.status": THERMAL_OK, "system.summary": {"cpu": {"percent": 14}}, "process.top": TOP,
                        "bluetooth.devices": BT, "service.failed": {"units": [{"unit": "nginx.service"}]},
                        "service.status": {"active": "failed", "sub": "failed", "result": "exit-code", "exit_code": 1},
                        "service.logs": LOGS, "apps.search": {"results": [{"source": "snap", "id": "vlc", "name": "VLC"},
                                                                          {"source": "apt", "id": "vlc", "name": "VLC"}]},
                        "apps.list": {"apps": [{"source": "flatpak", "id": "org.gimp.GIMP", "name": "GIMP"}]},
                        "updates.check": {"available": 12}, "audio.status": {"percent": 30}})
        self.ai = self.env.intelligence

    def tearDown(self):
        self.env.close()

    def ask(self, text, **kw):
        return self.ai.ask(text, **kw)

    def actions(self, plan):
        return [s["action"] for s in plan["steps"]]

    def test_dev_environment_asks_which_kind_instead_of_guessing(self):
        plan = self.ask("install a development environment")
        self.assertEqual(plan["steps"], [])
        self.assertIn("Which kind", " ".join(plan["notes"]))
        self.assertEqual(self.env.broker.runs, [])

    def test_python_dev_environment(self):
        plan = self.ask("install a Python development environment")
        self.assertEqual(self.actions(plan), ["devenv.prepare"])
        self.assertEqual(plan["steps"][0]["params"], {"kind": "python"})
        self.assertEqual(plan["steps"][0]["risk"], "privileged")
        self.assertTrue(plan["needsApproval"])
        self.assertEqual(plan["status"], "proposed")
        self.assertEqual(plan["steps"][0]["decision"]["polkitAction"], "org.hannah.os.privileged")

    def test_prepare_for_ros_development(self):
        plan = self.ask("prepare for ROS development")
        self.assertEqual(plan["steps"][0]["params"], {"kind": "ros2"})

    def test_which_app_uses_most_ram_completes_during_ask(self):
        plan = self.ask("which app uses the most RAM?")
        self.assertEqual(plan["status"], "done")
        self.assertEqual(self.env.broker.runs[0]["params"], {"sort": "memory", "limit": 5})
        self.assertIn("firefox", plan["answer"])
        self.assertIn("firefox", plan["report"])
        self.assertEqual(plan["inspected"][0]["action"], "process.top")

    def test_which_app_uses_most_cpu(self):
        self.ask("which program is using the most CPU")
        self.assertEqual(self.env.broker.runs[0]["params"]["sort"], "cpu")

    def test_connect_bluetooth_picks_the_only_paired_unconnected_device(self):
        plan = self.ask("connect my Bluetooth device")
        self.assertEqual(self.actions(plan), ["bluetooth.connect"])
        self.assertEqual(plan["steps"][0]["params"], {"address": "AA:BB:CC:DD:EE:01"})
        self.assertEqual(plan["steps"][0]["risk"], "user")
        self.assertEqual(self.env.broker.ran(), ["bluetooth.devices"])  # inspected, not connected yet

    def test_connect_bluetooth_ambiguous_asks(self):
        self.env.broker.results["bluetooth.devices"] = {"devices": [
            {"address": "AA:BB:CC:DD:EE:01", "name": "Headphones", "paired": True, "connected": False},
            {"address": "AA:BB:CC:DD:EE:03", "name": "Speaker", "paired": True, "connected": False}]}
        plan = self.ask("connect my Bluetooth device")
        self.assertEqual(plan["steps"], [])
        self.assertIn("more than one", " ".join(plan["notes"]))
        plan = self.ask("connect my bluetooth speaker")
        self.assertEqual(plan["steps"][0]["params"], {"address": "AA:BB:CC:DD:EE:03"})

    def test_project_folder_and_organize(self):
        cwd = os.path.join(self.env.home, "Downloads")
        plan = self.ask("create a project folder and organize these files", cwd=cwd)
        self.assertEqual(self.actions(plan), ["files.mkdir", "files.organize"])
        self.assertEqual(plan["steps"][0]["params"], {"path": os.path.join(cwd, "Project")})
        self.assertEqual(plan["steps"][1]["params"], {"directory": cwd, "by": "type"})
        named = self.ask("make a new folder called Robot Arm in ~/Documents")
        self.assertEqual(named["steps"][0]["params"]["path"], os.path.join(self.env.home, "Documents", "Robot Arm"))

    def test_overheating_ok(self):
        plan = self.ask("is my computer overheating?")
        self.assertEqual(plan["status"], "done")
        self.assertEqual(sorted(i["action"] for i in plan["inspected"]), ["system.summary", "thermal.status"])
        self.assertIn("isn't overheating", plan["answer"])
        self.assertIn("14% busy", plan["answer"])

    def test_overheating_hot_above_90(self):
        self.env.broker.results["thermal.status"] = THERMAL_HOT
        self.assertIn("Yes, it's overheating", self.ask("is my computer overheating")["answer"])

    def test_overheating_within_10_of_critical(self):
        self.env.broker.results["thermal.status"] = THERMAL_NEAR_CRIT
        answer = self.ask("is it running hot")["answer"]
        self.assertIn("within 6°C of its critical limit", answer)

    def test_robot_mission_is_handed_off_never_run(self):
        plan = self.ask("start my approved robot mission")
        self.assertEqual(self.actions(plan), ["robot.mission.start"])
        step = plan["steps"][0]
        self.assertEqual(step["risk"], "safety-critical")
        self.assertEqual(step["status"], "refused")
        self.assertEqual(step["result"]["handedOffTo"], "hannah://robots")
        self.assertEqual(plan["handoff"], "hannah://robots")
        self.assertFalse(plan["approvable"])
        self.assertEqual(plan["status"], "done")
        self.assertNotIn("robot.mission.start", self.env.broker.ran())
        self.assertNotIn("robot.mission.start", [c["action"] for c in self.env.broker.checks])

    def test_why_did_this_service_fail(self):
        plan = self.ask("explain why this service failed")
        self.assertEqual([i["action"] for i in plan["inspected"]], ["service.failed", "service.status", "service.logs"])
        self.assertIn("nginx.service is failed", plan["answer"])
        self.assertIn("Address already in use", plan["answer"])
        self.assertEqual(plan["status"], "done")

    def test_why_did_named_service_fail(self):
        plan = self.ask("why did the nginx service fail?")
        self.assertEqual([i["action"] for i in plan["inspected"]], ["service.status", "service.logs"])
        self.assertEqual(plan["inspected"][1]["params"], {"unit": "nginx.service", "lines": 50})

    def test_install_app_searches_then_prefers_exact(self):
        plan = self.ask("install vlc")
        self.assertEqual(plan["steps"][0]["action"], "apps.install")
        self.assertEqual(plan["steps"][0]["params"], {"source": "snap", "id": "vlc"})
        plan = self.ask("install vlc from apt")
        self.assertEqual(plan["steps"][0]["params"], {"source": "apt", "id": "vlc"})

    def test_remove_app(self):
        plan = self.ask("uninstall gimp")
        self.assertEqual(plan["steps"][0]["action"], "apps.remove")
        self.assertEqual(plan["steps"][0]["params"], {"source": "flatpak", "id": "org.gimp.GIMP"})

    def test_update_the_system(self):
        plan = self.ask("update the system")
        self.assertEqual(self.actions(plan), ["updates.apply"])
        self.assertEqual(plan["inspected"][0]["action"], "updates.check")
        check = self.ask("check for updates")
        self.assertEqual(check["steps"], [])
        self.assertEqual(check["status"], "done")

    def test_restart_a_service(self):
        plan = self.ask("restart nginx")
        self.assertEqual(plan["steps"][0]["action"], "service.restart")
        self.assertEqual(plan["steps"][0]["params"], {"unit": "nginx.service"})

    def test_stop_app_is_not_a_service(self):
        plan = self.ask("stop firefox")
        self.assertEqual(plan["steps"][0]["action"], "process.stop")
        self.assertEqual(plan["steps"][0]["params"], {"pid": 4242, "force": False})

    def test_wifi(self):
        plan = self.ask("connect to the wifi network HomeNet password hunter22")
        self.assertEqual(plan["steps"][0]["action"], "wifi.connect")
        self.assertEqual(plan["steps"][0]["params"], {"ssid": "HomeNet", "password": "hunter22"})
        self.assertEqual(self.actions(self.ask("disconnect from wifi")), ["wifi.disconnect"])
        self.assertEqual(self.actions(self.ask("turn off wifi")), ["wifi.disconnect"])

    def test_volume(self):
        self.assertEqual(self.ask("set the volume to 40%")["steps"][0]["params"], {"percent": 40})
        self.assertEqual(self.ask("mute")["steps"][0]["params"], {"percent": 0})
        self.assertEqual(self.ask("make it louder, turn the volume up")["steps"][0]["params"], {"percent": 40})

    def test_power(self):
        self.assertEqual(self.actions(self.ask("suspend")), ["power.suspend"])
        self.assertEqual(self.actions(self.ask("restart the computer")), ["power.reboot"])
        self.assertEqual(self.actions(self.ask("shut down")), ["power.poweroff"])
        self.assertEqual(self.ask("reboot")["steps"][0]["risk"], "privileged")

    def test_unknown_request(self):
        plan = self.ask("paint my house purple")
        self.assertEqual(plan["steps"], [])
        self.assertIn("couldn't match", plan["understood"])
        self.assertEqual(self.env.broker.runs, [])


if __name__ == "__main__":
    unittest.main()
