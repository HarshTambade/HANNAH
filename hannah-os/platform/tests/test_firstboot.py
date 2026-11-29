import json
import os
import tempfile
import unittest

from hannah_os import firstboot, syscmd
from hannah_os.firstboot import FirstBoot, SetupError


class FirstBootTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.zoneinfo = os.path.join(root, "zoneinfo")
        os.makedirs(os.path.join(self.zoneinfo, "Asia"))
        for name in ("UTC", "Asia/Kolkata"):
            open(os.path.join(self.zoneinfo, name), "w").close()
        self.posts = []
        self.rec = syscmd.Recorder({("getent", "passwd"): (2, ""), ("nmcli", "-t"): (0, "connected\n")})
        self.config = os.path.join(root, "os.json")
        with open(self.config, "w") as handle:
            json.dump({"intelligence": {"model": "local-small"}, "other": 1}, handle)

        def post(url, body):
            self.posts.append((url, body))
            return {"hubId": "hub_0123456789abcdef01", "name": "Lab PC", "secret": "c2VjcmV0", "fingerprint": "ab:cd"}

        self.setup = FirstBoot(self.rec, etc_dir=os.path.join(root, "etc"), state_dir=os.path.join(root, "state"),
                               nm_dir=os.path.join(root, "nm"), zoneinfo=self.zoneinfo, config_path=self.config, post=post)

    def tearDown(self):
        self.tmp.cleanup()

    def test_locale(self):
        self.setup.set_locale("en_IN.UTF-8", "us", "Asia/Kolkata")
        self.assertEqual(self.rec.calls, [["localectl", "set-locale", "LANG=en_IN.UTF-8"], ["localectl", "set-keymap", "us"],
                                          ["timedatectl", "set-timezone", "Asia/Kolkata"]])
        for lang, keymap, tz in (("en_IN", "us", "UTC"), ("en_IN.UTF-8", "us; reboot", "UTC"), ("en_IN.UTF-8", "us", "../../etc/passwd"),
                                 ("en_IN.UTF-8", "us", "Mars/Olympus")):
            with self.assertRaises(SetupError):
                self.setup.set_locale(lang, keymap, tz)
        self.assertEqual(len(self.rec.calls), 3)

    def test_user_password_goes_on_stdin(self):
        self.setup.create_user("asha", "correct horse battery", "Asha Rao")
        self.assertEqual(self.rec.calls, [
            ["getent", "passwd", "asha"],
            ["groupadd", "--force", "--system", "hannah-admin"],
            ["useradd", "--create-home", "--shell", "/bin/bash", "--groups", "sudo,hannah-admin", "--comment", "Asha Rao", "--", "asha"],
            ["chpasswd"]])
        self.assertEqual(self.rec.inputs[-1], "asha:correct horse battery\n")
        self.assertFalse(any("correct horse battery" in part for call in self.rec.calls for part in call))

    def test_user_refusals(self):
        for username, password, name in (("root", "longenough", ""), ("Asha", "longenough", ""), ("-o", "longenough", ""),
                                         ("asha", "short", ""), ("asha", "longenough", "Evil:0:0"), ("asha", "with\nnewline", "")):
            with self.assertRaises(SetupError, msg=username):
                self.setup.create_user(username, password, name)
        self.rec.responses[("getent", "passwd")] = (0, "asha:x:1000:1000::/home/asha:/bin/bash\n")
        with self.assertRaises(SetupError):
            self.setup.create_user("asha", "longenough")
        self.assertFalse(any(call[0] == "useradd" for call in self.rec.calls))

    def test_hostname(self):
        self.setup.set_hostname("lab-pc-01")
        self.assertEqual(self.rec.calls, [["hostnamectl", "set-hostname", "lab-pc-01"]])
        for bad in ("-lab", "lab_pc", "Lab", "a" * 64, "lab pc"):
            with self.assertRaises(SetupError):
                self.setup.set_hostname(bad)

    def test_wifi_keyfile_keeps_the_passphrase_off_the_command_line(self):
        done = self.setup.set_network("wifi", "Home Net", "hunter2hunter2")
        path = os.path.join(self.tmp.name, "nm", "hannah-Home_Net.nmconnection")
        content, mode = self.rec.files[path]
        self.assertEqual(mode, 0o600)
        text = content.decode()
        self.assertIn("ssid=Home Net\n", text)
        self.assertIn("psk=hunter2hunter2\n", text)
        self.assertIn("key-mgmt=wpa-psk", text)
        self.assertEqual(self.rec.calls, [["nmcli", "connection", "reload"], ["nmcli", "--wait", "45", "connection", "up", "id", "hannah-Home_Net"]])
        self.assertFalse(any("hunter2hunter2" in part for call in self.rec.calls for part in call))
        self.assertEqual(done["connection"], "hannah-Home_Net")
        for ssid, password in (("x" * 33, "longenough"), ("a\nb", "longenough"), ("ok", "short"), ("ok", "back\\slash1")):
            with self.assertRaises(SetupError):
                self.setup.set_network("wifi", ssid, password)
        self.assertTrue(self.setup.set_network("ethernet")["connected"])
        self.assertEqual(self.setup.set_network("skip"), {"kind": "skip"})
        with self.assertRaises(SetupError):
            self.setup.set_network("bluetooth")

    def test_enrollment(self):
        done = self.setup.enroll("https://hannah.example.org/", "abcd-efgh")
        url, body = self.posts[0]
        self.assertEqual(url, "https://hannah.example.org/api/hubs/enroll")
        self.assertEqual(body["code"], "ABCD-EFGH")
        self.assertEqual(body["descriptor"]["protocol"], "hannah-hub/1")
        content, mode = self.rec.files[os.path.join(self.tmp.name, "etc", "enrollment.json")]
        self.assertEqual(mode, 0o600)
        saved = json.loads(content)
        self.assertEqual((saved["hubId"], saved["secret"], saved["server"]), ("hub_0123456789abcdef01", "c2VjcmV0", "https://hannah.example.org"))
        self.assertNotIn("secret", done)
        for server, code in (("http://hannah.example.org", "ABCD-EFGH"), ("https://x.org", "ABCD-EFG1"), ("https://x.org", "IOIO-0000"),
                             ("https://x.org;rm", "ABCD-EFGH")):
            with self.assertRaises(SetupError):
                self.setup.enroll(server, code)
        self.assertEqual(len(self.posts), 1)
        self.setup.post = lambda url, body: {"error": "bad code"}
        with self.assertRaises(SetupError):
            self.setup.enroll("https://x.org", "ABCDEFGH")

    def test_privacy_merges_os_json(self):
        self.setup.set_privacy("hybrid")
        content, mode = self.rec.files[self.config]
        self.assertEqual(json.loads(content), {"intelligence": {"model": "local-small", "privacy": "hybrid"}, "other": 1})
        with self.assertRaises(SetupError):
            self.setup.set_privacy("everything")

    def test_finish_writes_marker_and_disables_itself(self):
        self.setup.set_hostname("lab")
        done = self.setup.finish()
        self.assertIn(self.setup.marker, self.rec.files)
        self.assertEqual(self.rec.calls[-1], ["systemctl", "disable", "hannah-firstboot.service"])
        self.assertEqual(done["steps"], ["hostname"])

    def test_terminal_wizard_reprompts_until_valid(self):
        answers = iter(["", "", "Mars/Base", "", "", "UTC",          # locale: bad time zone, then defaults
                        "Root", "Asha", "asha", "Asha Rao",          # bad user name first
                        "", "wifi", "Cafe", "y", "https://hannah.example.org", "ABCD-EFGH", "cloudy", "local"])
        secrets = iter(["password1", "password1", "password1", "password1", "cafepass1"])
        said = []
        results = firstboot.wizard(self.setup, ask=lambda prompt: next(answers), secret=lambda prompt: next(secrets), say=said.append)
        self.assertEqual(results["locale"], {"lang": "en_US.UTF-8", "keymap": "us", "timezone": "UTC"})
        self.assertEqual(results["user"]["username"], "asha")
        self.assertEqual(results["hostname"], {"hostname": "hannah"})
        self.assertEqual(results["network"]["ssid"], "Cafe")
        self.assertEqual(results["enroll"]["hubId"], "hub_0123456789abcdef01")
        self.assertEqual(results["privacy"]["privacy"], "local")
        self.assertTrue(results["finish"]["done"])
        self.assertTrue(any("time zone" in line for line in said))
        self.assertTrue(any("form that isn't allowed" in line for line in said))

    def test_unit_file(self):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "data", "systemd", "hannah-firstboot.service")) as handle:
            text = handle.read()
        self.assertIn("ConditionPathExists=!/var/lib/hannah/firstboot.done", text)
        self.assertIn("TTYPath=/dev/tty1", text)
        self.assertIn("ExecStart=/usr/bin/python3 -m hannah_os.firstboot", text)


if __name__ == "__main__":
    unittest.main()
