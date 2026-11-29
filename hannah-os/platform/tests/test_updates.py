import json
import os
import tempfile
import unittest
from unittest import mock

from _util import fixture, get, recording, result

from hannah_os import updates

HERE = os.path.dirname(os.path.abspath(__file__))
APT = ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get"]
CONF = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]
SIM = ["apt-get", "-s", "-o", "Debug::NoLocking=1", *CONF, "full-upgrade"]


class EditionMixin:
    def edition(self, **data):
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, "edition.json")
        with open(path, "w") as handle:
            json.dump(data, handle)
        patcher = mock.patch.dict(os.environ, {"HANNAH_OS_EDITION_FILE": path})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)


class EditionTest(EditionMixin, unittest.TestCase):
    def test_example_file_is_valid(self):
        data = updates.read_edition(os.path.join(HERE, "..", "data", "edition.example.json"))
        self.assertEqual((data["edition"], data["image_based"], data["version"]), ("desktop", True, "26.04.1"))

    def test_missing_or_bad_file_means_apt(self):
        self.assertEqual(updates.method(updates.read_edition("/nonexistent/edition.json")), "apt")
        self.edition(edition="spaceship", image_based=True)
        self.assertEqual(updates.method(), "apt")
        self.assertIn("problem", updates.read_edition())

    def test_versions(self):
        self.assertTrue(updates.newer("26.04.10", "26.04.9"))
        self.assertTrue(updates.newer("26.10.0", "26.04.12"))
        self.assertFalse(updates.newer("26.04.1", "26.04.1"))
        self.assertTrue(updates.newer("26.04.1", None))
        self.assertFalse(updates.newer(None, "1"))


class ParsersTest(unittest.TestCase):
    def test_sysupdate(self):
        self.assertEqual(updates.parse_sysupdate_check_new(fixture("sysupdate-check-new.json")), "26.04.2")
        self.assertIsNone(updates.parse_sysupdate_check_new(fixture("sysupdate-check-new-none.json")))
        listing = updates.parse_sysupdate_list(fixture("sysupdate-list.json"))
        self.assertEqual(listing, {"current": "26.04.1", "versions": ["26.04.2", "26.04.1", "26.04.0"]})

    def test_apt_upgradable(self):
        rows = updates.parse_apt_upgradable(fixture("apt-list-upgradable.txt"))
        self.assertEqual([r["id"] for r in rows], ["firefox", "libssl3t64", "openssl", "systemd"])
        self.assertEqual(rows[1]["suites"], ["resolute-updates", "resolute-security"])
        self.assertTrue(rows[1]["security"])
        self.assertFalse(rows[0]["security"])
        self.assertEqual(rows[0]["from"], "1:1snap1-0ubuntu7")

    def test_snap_and_flatpak(self):
        self.assertEqual([r["id"] for r in updates.parse_snap_refresh_list(fixture("snap-refresh-list.txt"))], ["firefox", "snapd"])
        self.assertEqual(updates.parse_snap_refresh_list("All snaps up to date.\n"), [])
        rows = updates.parse_flatpak_updates(fixture("flatpak-updates.txt"))
        self.assertEqual(rows[1], {"id": "org.gnome.Platform", "to": None, "branch": "49", "origin": "flathub"})

    def test_reboot_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            flag, pkgs = os.path.join(tmp, "reboot-required"), os.path.join(tmp, "reboot-required.pkgs")
            self.assertEqual(updates.reboot_required_apt(flag, pkgs), {"required": False, "packages": []})
            open(flag, "w").write("*** System restart required ***\n")
            open(pkgs, "w").write("linux-image-7.0.0-18-generic\nlinux-base\nlinux-base\n")
            self.assertEqual(updates.reboot_required_apt(flag, pkgs), {"required": True, "packages": ["linux-base", "linux-image-7.0.0-18-generic"]})


class ImageActionsTest(EditionMixin, unittest.TestCase):
    def setUp(self):
        self.edition(edition="desktop", image_based=True, version="26.04.1")

    def test_check_argv_and_parse(self):
        check = get("updates.check")
        with recording(tools={"snap"}):
            argvs = check.build({})
        self.assertEqual(argvs, [["systemd-sysupdate", "--json=short", "check-new"], ["systemd-sysupdate", "--json=short", "list"],
                                 ["snap", "refresh", "--list"]])
        with mock.patch.object(updates, "os_release", lambda path="/etc/os-release": {"IMAGE_VERSION": "26.04.1"}):
            parsed = check.parse({}, [result(argvs[0], fixture("sysupdate-check-new.json")), result(argvs[1], fixture("sysupdate-list.json")),
                                      result(argvs[2], fixture("snap-refresh-list.txt"))])
        self.assertEqual(parsed["method"], "image")
        self.assertEqual(parsed["os"]["available"], "26.04.2")
        self.assertEqual(parsed["os"]["running"], "26.04.1")
        self.assertTrue(parsed["updateAvailable"])
        self.assertEqual(len(parsed["snaps"]), 2)

    def test_apply_and_verify_reboot_flag(self):
        apply = get("updates.apply")
        with recording(tools=set()):
            self.assertEqual(apply.build({}), [["systemd-sysupdate", "update"]])
        with recording(tools={"flatpak"}):
            self.assertEqual(apply.build({"apps": True})[-1], ["flatpak", "update", "-y", "--noninteractive", "--system"])
        responses = {("systemd-sysupdate", "--json=short", "check-new"): (0, fixture("sysupdate-check-new-none.json")),
                     ("systemd-sysupdate", "--offline", "--json=short", "list"): (0, '{"current":"26.04.2","all":["26.04.2","26.04.1"]}')}
        with recording(responses) as rec, mock.patch.object(updates, "os_release", lambda path="/etc/os-release": {"IMAGE_VERSION": "26.04.1"}):
            verification = apply.verify({}, {"method": "image"})
        self.assertTrue(verification.verified)
        self.assertTrue(verification.observed["rebootRequired"])
        self.assertEqual(len(rec.calls), 2)
        responses[("systemd-sysupdate", "--json=short", "check-new")] = (0, fixture("sysupdate-check-new.json"))
        with recording(responses):
            self.assertFalse(apply.verify({}, {"method": "image"}).verified)

    def test_status_reports_pending_reboot(self):
        status = get("updates.status")
        self.assertEqual(status.build({}), [["systemd-sysupdate", "--offline", "--json=short", "list"]])
        with mock.patch.object(updates, "os_release", lambda path="/etc/os-release": {"IMAGE_VERSION": "26.04.1"}):
            parsed = status.parse({}, [result(status.build({})[0], '{"current":"26.04.2","all":["26.04.2","26.04.1"]}')])
        self.assertTrue(parsed["rebootRequired"])
        self.assertEqual(parsed["installed"], "26.04.2")


class AptActionsTest(EditionMixin, unittest.TestCase):
    def setUp(self):
        self.edition(edition="server", image_based=False, version="26.04.1")

    def test_check_argv_and_parse(self):
        check = get("updates.check")
        with recording(tools={"flatpak"}):
            argvs = check.build({})
        self.assertEqual(argvs, [["apt", "list", "--upgradable"], SIM,
                                 ["flatpak", "remote-ls", "--updates", "--columns=application,version,branch,origin"]])
        parsed = check.parse({}, [result(argvs[0], fixture("apt-list-upgradable.txt")), result(argvs[1], fixture("apt-sim-full-upgrade.txt")),
                                  result(argvs[2], fixture("flatpak-updates.txt"))])
        self.assertEqual(parsed["method"], "apt")
        self.assertEqual(parsed["os"]["security"], 2)
        self.assertEqual(sorted(parsed["os"]["newPackages"]), ["linux-image-7.0.0-18-generic", "linux-modules-7.0.0-18-generic"])
        self.assertEqual(len(parsed["flatpaks"]), 2)

    def test_apply_argv_and_verify(self):
        apply = get("updates.apply")
        with recording(tools=set()):
            self.assertEqual(apply.build({"apps": False}), [APT + ["-q", "update"], APT + ["-y", *CONF, "full-upgrade"]])
        with recording({tuple(SIM): (0, fixture("apt-sim-remove-vlc.txt").replace("Remv vlc [3.0.21-10build1]", ""))}):
            self.assertTrue(apply.verify({}, {"method": "apt"}).verified)
        with recording({tuple(SIM): (0, fixture("apt-sim-full-upgrade.txt"))}):
            verification = apply.verify({}, {"method": "apt"})
        self.assertFalse(verification.verified)
        self.assertEqual(len(verification.observed["pending"]), 5)
        self.assertEqual(get("updates.apply").risk.value, "privileged")
        self.assertEqual(get("updates.check").risk.value, "read")


if __name__ == "__main__":
    unittest.main()
