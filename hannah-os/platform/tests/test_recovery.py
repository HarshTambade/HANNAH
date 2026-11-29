import json
import os
import tempfile
import unittest
from unittest import mock

from _util import fixture, get, recording, result

from hannah_os import bootcheck, recovery, updates

LIST = ["bootctl", "--no-pager", "--json=short", "list"]
STATUS = ["bootctl", "--no-pager", "status"]


class Edition:
    def use_edition(self, image_based=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "edition.json")
        with open(path, "w") as handle:
            json.dump({"edition": "desktop", "image_based": image_based, "version": "26.04.2"}, handle)
        patcher = mock.patch.dict(os.environ, {"HANNAH_OS_EDITION_FILE": path, "HANNAH_OS_STATE_DIR": tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        return tmp.name


class BootctlTest(unittest.TestCase):
    def test_list_states(self):
        entries = {e["id"]: e for e in recovery.parse_bootctl_list(fixture("bootctl-list.json"))}
        self.assertEqual(entries["hannah-os_26.04.2.efi"]["state"], "indeterminate")
        self.assertEqual((entries["hannah-os_26.04.2.efi"]["triesLeft"], entries["hannah-os_26.04.2.efi"]["triesDone"]), (1, 2))
        self.assertEqual(entries["hannah-os_26.04.1.efi"]["state"], "good")
        self.assertEqual(entries["hannah-os_26.04.0.efi"]["state"], "bad")       # from the +0-3 file name: no triesLeft field
        self.assertTrue(entries["hannah-os_26.04.2.efi"]["isSelected"])

    def test_status_text(self):
        status = recovery.parse_bootctl_status(fixture("bootctl-status.txt"))
        self.assertEqual(status["product"], "systemd-boot 259.5-0ubuntu3.4")
        self.assertEqual(status["secureBoot"], "enabled (user)")
        self.assertTrue(status["bootCounting"])
        self.assertEqual(status["defaultEntry"], "hannah-os_26.04.2.efi")

    def test_rollback_target(self):
        entries = recovery.parse_bootctl_list(fixture("bootctl-list.json"))
        target, problem = recovery.rollback_target(entries)
        self.assertEqual((target["id"], problem), ("hannah-os_26.04.1.efi", None))
        self.assertIsNone(recovery.rollback_target(entries, "hannah-os_26.04.0.efi")[0])           # bad
        self.assertIsNone(recovery.rollback_target(entries, "hannah-os_26.04.2.efi")[0])           # running
        self.assertIsNone(recovery.rollback_target(entries, "nope.efi")[0])
        self.assertEqual(recovery.rollback_target(entries, "hannah-recovery.conf")[0]["id"], "hannah-recovery.conf")
        only_current = [e for e in entries if e["isSelected"] or e["state"] == "bad"]
        target, problem = recovery.rollback_target(only_current)
        self.assertIsNone(target)
        self.assertIn("known to work", problem)

    def test_loader_variable(self):
        with tempfile.TemporaryDirectory() as efivars:
            with open(os.path.join(efivars, f"LoaderEntryOneShot-{recovery.LOADER_GUID}"), "wb") as handle:
                handle.write(b"\x07\x00\x00\x00" + "hannah-os_26.04.1.efi\0".encode("utf-16-le"))
            self.assertEqual(recovery.read_loader_variable("LoaderEntryOneShot", efivars), "hannah-os_26.04.1.efi")
            self.assertIsNone(recovery.read_loader_variable("LoaderEntryDefault", efivars))


class LayoutTest(unittest.TestCase):
    def test_contract(self):
        self.assertEqual(recovery.layout_problems(fixture("mountinfo-image.txt"), True, "var/home"), [])
        writable = fixture("mountinfo-image.txt").replace("/usr /usr ro,relatime", "/usr /usr rw,relatime")
        self.assertIn("/usr isn't mounted read-only.", recovery.layout_problems(writable, True, "var/home"))
        no_var = "\n".join(l for l in fixture("mountinfo-image.txt").splitlines() if " /var " not in l)
        self.assertTrue(any("/var" in p for p in recovery.layout_problems(no_var, True, "var/home")))
        self.assertIn("/home isn't /var/home.", recovery.layout_problems(fixture("mountinfo-image.txt"), True, None))
        self.assertEqual(recovery.layout_problems("", False, None), [])
        self.assertEqual(set(recovery.LAYOUT), {"/usr", "/etc", "/etc/hannah", "/home", "/var/lib"})


class ActionsTest(Edition, unittest.TestCase):
    def test_status(self):
        state_dir = self.use_edition()
        with open(os.path.join(state_dir, "last-boot.json"), "w") as handle:
            json.dump({"ok": True, "version": "26.04.1"}, handle)
        status = get("recovery.status")
        self.assertEqual(status.build({}), [STATUS, LIST])
        responses = {("systemd-sysupdate",): (0, '{"current":"26.04.2","all":["26.04.2","26.04.1"]}'),
                     ("systemctl", "is-system-running"): (1, "degraded\n"),
                     (recovery.FACTORY_RESET_TOOL, "status"): (0, "off\n")}
        with recording(responses), mock.patch.object(updates, "os_release", lambda path="/etc/os-release": {"IMAGE_VERSION": "26.04.2"}):
            parsed = status.parse({}, [result(STATUS, fixture("bootctl-status.txt")), result(LIST, fixture("bootctl-list.json"))])
        self.assertEqual(parsed["current"], "hannah-os_26.04.2.efi")
        self.assertEqual(parsed["bad"], ["hannah-os_26.04.0.efi"])
        self.assertEqual(parsed["triesPending"], [{"id": "hannah-os_26.04.2.efi", "triesLeft": 1, "triesDone": 2}])
        self.assertEqual(parsed["rollbackTo"], "hannah-os_26.04.1.efi")
        self.assertEqual(parsed["system"], "degraded")
        self.assertEqual(parsed["slots"]["other"], "26.04.1")
        self.assertEqual(parsed["lastBoot"]["ok"], True)
        self.assertEqual(parsed["recoveryEntry"], "hannah-recovery.conf")
        self.assertEqual(parsed["factoryReset"], "not requested")

    def test_rollback(self):
        self.use_edition()
        rollback = get("recovery.rollback")
        with recording({tuple(LIST): (0, fixture("bootctl-list.json"))}) as rec:
            self.assertEqual(rollback.check_params({}), [])
            self.assertEqual(rollback.build({}), [["bootctl", "set-default", "hannah-os_26.04.1.efi"]])
            self.assertEqual(rollback.build({"oneshot": True}), [["bootctl", "set-oneshot", "hannah-os_26.04.1.efi"]])
            self.assertTrue(rollback.check_params({"entry": "hannah-os_26.04.0.efi"}))
            self.assertTrue(rollback.check_params({"entry": "x; reboot"}))
        self.assertTrue(all(call == LIST for call in rec.calls))
        data = json.loads(fixture("bootctl-list.json"))
        for entry in data:
            entry["isDefault"] = entry["id"] == "hannah-os_26.04.1.efi"
        moved = json.dumps(data)
        parsed = rollback.parse({}, [result(["bootctl", "set-default", "hannah-os_26.04.1.efi"])])
        with recording({tuple(LIST): (0, moved)}):
            self.assertTrue(rollback.verify({}, parsed).verified)
        with recording({tuple(LIST): (0, fixture("bootctl-list.json"))}):
            self.assertFalse(rollback.verify({}, parsed).verified)
        with tempfile.TemporaryDirectory() as efivars:
            with open(os.path.join(efivars, f"LoaderEntryOneShot-{recovery.LOADER_GUID}"), "wb") as handle:
                handle.write(b"\x07\x00\x00\x00" + "hannah-os_26.04.1.efi\0".encode("utf-16-le"))
            with mock.patch.object(recovery, "EFIVARS", efivars):
                self.assertTrue(rollback.verify({"oneshot": True}, parsed).verified)
            os.unlink(os.path.join(efivars, f"LoaderEntryOneShot-{recovery.LOADER_GUID}"))
            with mock.patch.object(recovery, "EFIVARS", efivars):
                self.assertFalse(rollback.verify({"oneshot": True}, parsed).verified)
        with recording({tuple(LIST): (0, "[]")}):
            self.assertIn("known to work", rollback.check_params({})[0])

    def test_factory_reset_needs_the_phrase(self):
        self.use_edition()
        reset = get("recovery.factory_reset")
        self.assertEqual(reset.risk.value, "destructive")
        self.assertFalse(reset.reversible)
        for bad in ({}, {"confirm_text": "yes"}, {"confirm_text": "Erase everything"}, {"confirm_text": "erase everything "}):
            self.assertTrue(reset.check_params(bad), bad)
        self.assertEqual(reset.check_params({"confirm_text": "erase everything"}), [])
        self.assertEqual(reset.build({"confirm_text": "erase everything"}), [["systemctl", "start", "factory-reset.target"]])
        self.assertEqual(reset.build({"confirm_text": "erase everything", "reboot": True})[-1], ["systemctl", "reboot"])
        with recording({(recovery.FACTORY_RESET_TOOL, "status"): (11, "pending\n")}):
            self.assertTrue(reset.verify({}, {}).verified)
        with recording({(recovery.FACTORY_RESET_TOOL, "status"): (0, "off\n")}):
            self.assertFalse(reset.verify({}, {}).verified)

    def test_factory_reset_refused_on_package_based(self):
        self.use_edition(image_based=False)
        self.assertIn("image-based", get("recovery.factory_reset").check_params({"confirm_text": "erase everything"})[0])


class BootCheckTest(Edition, unittest.TestCase):
    def test_good_boot(self):
        self.use_edition(image_based=False)
        with recording({("systemctl", "is-active"): (0, "active\n")}) as rec:
            checked = bootcheck.check(config_path="/nonexistent")
        self.assertTrue(checked["ok"])
        self.assertEqual([call[-1] for call in rec.calls], list(bootcheck.CORE_UNITS))
        self.assertEqual(rec.calls[0], ["systemctl", "is-active", "hannah-broker.service"])

    def test_failed_broker_fails_the_boot_and_is_recorded(self):
        state_dir = self.use_edition(image_based=False)

        def answer(argv, _input):
            return (3, "failed\n", "") if argv[-1] == "hannah-broker.service" else (0, "active\n", "")
        recorder_files = {}
        with recording({("systemctl", "is-active"): answer}) as rec:
            rec.write_file = lambda path, content, mode=0o644: recorder_files.update({path: (content, mode)})
            self.assertEqual(bootcheck.main([], runner=rec), 1)
        written = json.loads(recorder_files[os.path.join(state_dir, "last-boot.json")][0])
        self.assertFalse(written["ok"])
        self.assertEqual(written["failed"], ["hannah-broker.service"])

    def test_waits_for_activating_units_then_gives_up(self):
        self.use_edition(image_based=False)
        states = iter(["activating\n", "active\n", "active\n", "active\n"])
        clock = iter(range(1000))
        with recording({("systemctl", "is-active"): lambda argv, _i: (0, next(states), "")}) as rec:
            self.assertTrue(bootcheck.check(config_path="/nonexistent", sleep=lambda s: None, clock=lambda: next(clock))["ok"])
        self.assertEqual(rec.calls.count(["systemctl", "is-active", "hannah-broker.service"]), 2)
        with recording({("systemctl", "is-active"): (0, "activating\n")}):
            checked = bootcheck.check(config_path="/nonexistent", timeout=5, sleep=lambda s: None, clock=lambda: next(clock))
        self.assertFalse(checked["ok"])

    def test_extra_units_and_layout_on_images(self):
        state_dir = self.use_edition(image_based=True)
        config = os.path.join(state_dir, "boot-check.json")
        with open(config, "w") as handle:
            json.dump({"units": ["NetworkManager.service", "../../evil", "x.service; reboot"]}, handle)
        self.assertEqual(bootcheck.required_units(config), list(bootcheck.CORE_UNITS) + ["NetworkManager.service"])
        mountinfo = os.path.join(state_dir, "mountinfo")
        with open(mountinfo, "w") as handle:
            handle.write(fixture("mountinfo-image.txt").replace("/usr /usr ro,", "/usr /usr rw,"))
        with recording({("systemctl", "is-active"): (0, "active\n")}):
            checked = bootcheck.check(config_path=config, mountinfo_path=mountinfo)
        self.assertFalse(checked["ok"])
        self.assertIn("/usr isn't mounted read-only.", checked["layout"])

    def test_unit_file(self):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "data", "systemd", "hannah-boot-check.service")) as handle:
            text = handle.read()
        self.assertIn("Before=boot-complete.target", text)
        self.assertIn("RequiredBy=boot-complete.target", text)
        self.assertIn("Type=oneshot", text)
        self.assertIn("ExecStart=/usr/bin/python3 -m hannah_os.bootcheck", text)


if __name__ == "__main__":
    unittest.main()
