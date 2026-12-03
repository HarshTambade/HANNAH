"""The OS keyring vault (secret-tool, run through a recorder: nothing here touches a real keyring) and keyring tokens in the config."""
import json
import logging
import os
import shutil
import tempfile
import unittest

from _util import recording
from hannah_os import syscmd
from hannah_os.intelligence import config as configuration
from hannah_os.vault import KeyringUnavailable, Vault, VaultError

SECRET = "acct-0123456789abcdef"


class VaultTest(unittest.TestCase):
    def test_store_passes_the_secret_on_stdin_never_in_argv(self):
        recorder = syscmd.Recorder()
        Vault(recorder).store("hannah-account", SECRET)
        self.assertEqual(recorder.calls, [["secret-tool", "store", "--label", "HANNAH OS: hannah-account",
                                           "service", "hannah-os", "label", "hannah-account"]])
        self.assertEqual(recorder.inputs, [SECRET])
        for argv in recorder.calls:
            self.assertFalse(any(SECRET in item for item in argv))
        # Only what secret-tool needs to find the session keyring is passed through; never the secret.
        self.assertNotIn(SECRET, json.dumps(recorder.envs))
        self.assertTrue(set(recorder.envs[0] or {}) <= {"DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "HOME", "USER", "LOGNAME",
                                                       "DISPLAY", "WAYLAND_DISPLAY"})

    def test_lookup_and_delete(self):
        recorder = syscmd.Recorder({("secret-tool", "lookup"): (0, SECRET + "\n")})
        vault = Vault(recorder)
        self.assertEqual(vault.lookup("hannah-account"), SECRET)
        self.assertEqual(recorder.calls[0], ["secret-tool", "lookup", "service", "hannah-os", "label", "hannah-account"])
        self.assertTrue(vault.delete("hannah-account"))
        self.assertEqual(recorder.calls[-1], ["secret-tool", "clear", "service", "hannah-os", "label", "hannah-account"])
        missing = Vault(syscmd.Recorder({("secret-tool", "lookup"): (1, "", "")}))
        self.assertIsNone(missing.lookup("nothing"))
        self.assertFalse(missing.delete("nothing"))
        self.assertEqual([c[1] for c in missing.runner.calls], ["lookup", "lookup"])   # nothing to clear

    def test_bad_labels_and_secrets_are_refused_before_running_anything(self):
        recorder = syscmd.Recorder()
        vault = Vault(recorder)
        for label in ("", "a b", "../x", "x" * 65, "--label"):
            with self.assertRaises(VaultError):
                vault.store(label, SECRET)
        for secret in ("", "two\nlines", "x" * 20000):
            with self.assertRaises(VaultError):
                vault.store("ok", secret)
        self.assertEqual(recorder.calls, [])

    def test_keyring_missing_is_an_honest_error(self):
        recorder = syscmd.Recorder(tools=[])
        vault = Vault(recorder)
        self.assertFalse(vault.available())
        for call in (lambda: vault.store("a", SECRET), lambda: vault.lookup("a"), lambda: vault.delete("a")):
            with self.assertRaises(KeyringUnavailable) as caught:
                call()
            self.assertIn("secret-tool", str(caught.exception))
        self.assertEqual(recorder.calls, [])
        # Installed, but there's no Secret Service in this session.
        no_service = Vault(syscmd.Recorder({("secret-tool",): (1, "", "secret-tool: Cannot autolaunch D-Bus without X11 $DISPLAY")}))
        with self.assertRaises(KeyringUnavailable) as caught:
            no_service.lookup("a")
        self.assertIn("isn't available in this session", str(caught.exception))
        with self.assertRaises(KeyringUnavailable):
            no_service.store("a", SECRET)
        other = Vault(syscmd.Recorder({("secret-tool",): (2, "", "something odd")}))
        with self.assertRaises(VaultError) as caught:
            other.store("a", SECRET)
        self.assertNotIsInstance(caught.exception, KeyringUnavailable)
        self.assertNotIn(SECRET, str(caught.exception))

    def test_the_process_runner_is_used_by_default(self):
        with recording({("secret-tool", "lookup"): (0, "s3cret-value")}) as recorder:
            self.assertEqual(Vault().lookup("x"), "s3cret-value")
        self.assertEqual(recorder.calls[0][:2], ["secret-tool", "lookup"])


class ConfigTokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.system = os.path.join(self.tmp, "system.json")
        self.user = os.path.join(self.tmp, "user.json")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, section):
        with open(self.user, "w") as handle:
            json.dump({"intelligence": section}, handle)

    def test_keyring_tokens_are_resolved_at_load_and_never_shown(self):
        self.write({"privacy": "private",
                    "private": {"endpoint": "https://hannah.home.example/v1", "token": {"keyring": "hannah-private"}},
                    "memory": {"storage": "cloud", "server": {"endpoint": "https://hannah.example", "token": {"keyring": "acct"}}}})
        recorder = syscmd.Recorder({("secret-tool", "lookup", "service", "hannah-os", "label", "hannah-private"): (0, "model-key\n"),
                                    ("secret-tool", "lookup", "service", "hannah-os", "label", "acct"): (0, "acct-key\n")})
        config = configuration.load(self.system, self.user, vault=Vault(recorder))
        endpoint = configuration.endpoint(config, "private")
        self.assertEqual(endpoint.token, "model-key")
        self.assertEqual(config["memory"]["server"]["token"], "acct-key")
        self.assertEqual(config["private"]["tokenSource"], "keyring:hannah-private")
        view = json.dumps(configuration.public_view(config))
        self.assertNotIn("model-key", view)
        self.assertNotIn("acct-key", view)
        with open(self.user) as handle:
            self.assertNotIn("model-key", handle.read())

    def test_a_missing_keyring_secret_stops_that_endpoint_with_the_reason(self):
        self.write({"privacy": "cloud", "cloud": {"endpoint": "https://api.example/v1", "model": "m", "token": {"keyring": "cloud-model"}}})
        config = configuration.load(self.system, self.user, vault=Vault(syscmd.Recorder(tools=[])))
        self.assertIsNone(config["cloud"]["token"])
        with self.assertRaises(configuration.ConfigError) as caught:
            configuration.endpoint(config, "cloud")
        self.assertIn("isn't installed", str(caught.exception))
        config = configuration.load(self.system, self.user, vault=Vault(syscmd.Recorder({("secret-tool", "lookup"): (1, "", "")})))
        with self.assertRaises(configuration.ConfigError) as caught:
            configuration.endpoint(config, "cloud")
        self.assertIn("hannah-os secret set cloud-model", str(caught.exception))
        self.write({"cloud": {"endpoint": "https://api.example/v1", "model": "m", "token": {"keyring": "x", "extra": 1}}})
        config = configuration.load(self.system, self.user, vault=Vault(syscmd.Recorder()))
        with self.assertRaises(configuration.ConfigError):
            configuration.endpoint(config, "cloud")

    def test_plaintext_tokens_still_work_with_a_deprecation_note(self):
        self.write({"cloud": {"endpoint": "https://api.example/v1", "model": "m", "token": "plain-key"}})
        with self.assertLogs("hannah_os.intelligence.config", logging.WARNING) as logs:
            config = configuration.load(self.system, self.user, vault=Vault(syscmd.Recorder(tools=[])))
        self.assertEqual(configuration.endpoint(config, "cloud").token, "plain-key")
        self.assertIn("deprecated", "\n".join(logs.output))
        self.assertNotIn("plain-key", "\n".join(logs.output))
        self.assertEqual(config["cloud"]["tokenSource"], "plaintext (deprecated)")

    def test_no_tokens_runs_nothing(self):
        recorder = syscmd.Recorder()
        configuration.load(self.system, self.user, vault=Vault(recorder))
        self.assertEqual(recorder.calls, [])


if __name__ == "__main__":
    unittest.main()
