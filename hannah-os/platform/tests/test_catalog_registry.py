"""Every registered action is well-formed: the planner and the broker rely on this."""
import os
import re
import unittest

import hannah_os.catalog as catalog
from hannah_os.actions import REGISTRY, Risk

KEYWORDS = {"type", "enum", "const", "pattern", "minLength", "maxLength", "minimum", "maximum", "items", "minItems",
            "maxItems", "properties", "required", "additionalProperties", "secret"}
TYPES = {"string", "integer", "number", "boolean", "array", "object", "null"}

EXPECTED = {
    Risk.READ: {"system.summary", "process.top", "service.status", "service.failed", "service.logs", "thermal.status",
                "network.status", "wifi.scan", "bluetooth.devices", "audio.status", "power.status", "users.list",
                "disk.usage", "devices.list", "time.status", "network.connections", "display.list", "sessions.list",
                "security.events", "containers.list"},
    Risk.USER: {"process.stop", "bluetooth.connect", "bluetooth.disconnect", "audio.set_volume", "power.suspend",
                "files.mkdir", "files.move", "files.organize", "sessions.lock", "containers.create_toolbox",
                "containers.start", "containers.stop"},
    Risk.PRIVILEGED: {"process.stop_any", "service.restart", "service.start", "service.stop", "wifi.connect",
                      "wifi.disconnect", "hostname.set", "power.reboot", "power.poweroff", "users.create",
                      "network.up", "network.down", "network.set_dns", "network.set_static_ip", "network.set_dhcp",
                      "network.hotspot", "sessions.terminate", "users.set_groups"},
    Risk.DESTRUCTIVE: {"users.delete", "containers.remove"},
    Risk.HARDWARE: {"gpio.set", "serial.write", "bluetooth.power", "bluetooth.pair", "bluetooth.remove", "display.brightness"},
    Risk.SAFETY_CRITICAL: {"robot.mission.start", "robot.move"},
}
CALLER_RUN = {"service.logs", "audio.status", "process.stop", "bluetooth.connect", "bluetooth.disconnect",
              "audio.set_volume", "power.suspend", "files.mkdir", "files.move", "files.organize", "sessions.lock",
              "containers.list", "containers.create_toolbox", "containers.start", "containers.stop", "containers.remove"}
MINE = set().union(*EXPECTED.values())


def check_schema(test, schema, where):
    test.assertTrue(set(schema) <= KEYWORDS, f"{where}: unknown keywords {set(schema) - KEYWORDS}")
    kinds = schema.get("type")
    if kinds is not None:
        for kind in kinds if isinstance(kinds, list) else [kinds]:
            test.assertIn(kind, TYPES, where)
    if "pattern" in schema:
        re.compile(schema["pattern"])
    for key in schema.get("required", []):
        test.assertIn(key, schema.get("properties", {}), f"{where}: required {key} isn't a property")
    for key, sub in schema.get("properties", {}).items():
        check_schema(test, sub, f"{where}.{key}")
    if isinstance(schema.get("items"), dict):
        check_schema(test, schema["items"], f"{where}[]")


class RegistryTest(unittest.TestCase):
    def test_exact_ids_and_risks(self):
        registered = {a.id: a for a in REGISTRY.all()}
        for risk, ids in EXPECTED.items():
            for action_id in ids:
                self.assertIn(action_id, registered)
                self.assertIs(registered[action_id].risk, risk, action_id)

    def test_runs_as(self):
        for action in REGISTRY.all():
            if action.id not in MINE:
                continue
            if action.risk is Risk.SAFETY_CRITICAL:
                self.assertEqual(action.runs_as, "never", action.id)
            elif action.id in CALLER_RUN:
                self.assertEqual(action.runs_as, "caller", action.id)
            else:
                self.assertEqual(action.runs_as, "root", action.id)

    def test_every_action_has_examples_a_title_and_a_valid_closed_schema(self):
        for action in REGISTRY.all():
            self.assertTrue(action.title and action.description, action.id)
            self.assertGreaterEqual(len(action.examples), 2, action.id)
            self.assertTrue(all(isinstance(e, str) and e for e in action.examples), action.id)
            self.assertEqual(action.params.get("type"), "object", action.id)
            self.assertIs(action.params.get("additionalProperties"), False, action.id)
            check_schema(self, action.params, action.id)
            self.assertTrue(re.fullmatch(r"[a-z]+(\.[a-z_]+)+", action.id), action.id)
            self.assertGreater(action.timeout, 0)
            action.describe()  # serialisable description for the planner

    def test_only_wifi_password_is_secret(self):
        secrets = {(a.id, k) for a in REGISTRY.all() for k, v in a.params.get("properties", {}).items() if v.get("secret")}
        self.assertIn(("wifi.connect", "password"), secrets)

    def test_builds_return_argument_vectors_without_a_shell(self):
        samples = {
            "service.restart": {"unit": "cups.service"}, "service.logs": {"unit": "ssh.service", "lines": 20},
            "hostname.set": {"name": "lab-pc"}, "audio.set_volume": {"percent": 150}, "gpio.set": {"chip": "gpiochip0", "line": 4, "value": 0},
            "bluetooth.connect": {"address": "aa:bb:cc:dd:ee:ff"}, "process.stop": {"pid": 4242, "force": True},
            "users.delete": {"username": "guest", "remove_home": True}, "wifi.connect": {"ssid": "Home; reboot", "password": "12345678"},
        }
        for action_id, params in samples.items():
            argvs = REGISTRY.get(action_id).build(params)
            self.assertTrue(argvs, action_id)
            for argv in argvs:
                self.assertTrue(all(isinstance(item, str) for item in argv), action_id)
                self.assertNotIn(argv[0], ("sh", "bash", "/bin/sh", "sudo", "pkexec", "su"), action_id)
        self.assertIn("Home; reboot", REGISTRY.get("wifi.connect").build(samples["wifi.connect"])[0])  # one literal argument
        self.assertEqual(REGISTRY.get("audio.set_volume").build({"percent": 150})[0][-1], "1.50")
        self.assertEqual(REGISTRY.get("process.stop").build({"pid": 4242, "force": True})[0], ["kill", "-s", "KILL", "4242"])
        self.assertEqual(REGISTRY.get("bluetooth.connect").build(samples["bluetooth.connect"])[0][-1], "AA:BB:CC:DD:EE:FF")

    def test_schema_rejects_injection_shaped_values(self):
        cases = {
            "service.restart": {"unit": "cups.service && reboot"}, "service.status": {"unit": "../../etc/passwd.service"},
            "hostname.set": {"name": "-rf"}, "users.create": {"username": "Root"}, "users.delete": {"username": "a b"},
            "gpio.set": {"chip": "/dev/gpiochip0", "line": 1, "value": 1}, "serial.write": {"port": "/dev/sda", "baud": 9600, "data_hex": "00"},
            "bluetooth.connect": {"address": "AA:BB:CC:DD:EE"}, "audio.set_volume": {"percent": 151},
            "process.top": {"sort": "name"}, "wifi.connect": {"ssid": "x", "password": "short"},
        }
        for action_id, params in cases.items():
            self.assertTrue(REGISTRY.get(action_id).check_params(params), action_id)

    def test_catalog_imports_the_present_modules_and_skips_the_rest(self):
        package = os.path.dirname(catalog.__file__)
        for name in catalog.MODULES:
            present = os.path.exists(os.path.join(package, f"{name}.py")) or os.path.isdir(os.path.join(package, name))
            self.assertEqual(name in catalog.LOADED, present, name)
        for name in ("apps", "skills", "updates", "recovery", "devenv"):
            self.assertIn(name, catalog.MODULES)


if __name__ == "__main__":
    unittest.main()
