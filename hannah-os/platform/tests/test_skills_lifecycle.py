"""Skills: requirements at install, signed updates, and assignment to agents and workflows."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from fakes import Env, FakeModel
from test_skills import FILES, KEY_ID, OTHER, PUBLIC, SECRET, manifest

from hannah_os.actions import REGISTRY
from hannah_os.crypto import ed25519, public_key_pem
from hannah_os.skills import assign, package, skills_root
from hannah_os.skills.__main__ import main as skills_cli

GEO = dict(id="com.example.geo", name="Geo")


class SkillsLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.system = os.path.join(self.tmp.name, "etc-trust")
        os.makedirs(os.path.join(self.home, ".config", "hannah"))
        os.makedirs(self.system)
        self.trust([{"name": "Example Ltd", "publicKey": public_key_pem(PUBLIC)},
                    {"name": "Other Ltd", "publicKey": public_key_pem(ed25519.public_key(OTHER))}])

    def tearDown(self):
        self.tmp.cleanup()

    def trust(self, entries):
        with open(os.path.join(self.home, ".config/hannah/trusted-publishers.json"), "w") as handle:
            json.dump(entries, handle)

    def write(self, data, name="w.hskill"):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as handle:
            handle.write(data)
        return path

    def install(self, man, secret=SECRET):
        return package.install(self.write(package.build_package(man, FILES, secret)), home=self.home, system_trust_dir=self.system)

    def update(self, man, secret=SECRET):
        return package.update(self.write(package.build_package(man, FILES, secret)), home=self.home, system_trust_dir=self.system)

    def versions(self, skill_id="com.example.weather"):
        return [(r["id"], r["version"]) for r in package.installed(self.home, self.system) if r["id"] == skill_id]

    # ------------------------------------------------------------ requires
    def test_version_constraints(self):
        self.assertTrue(package.satisfies("1.2.0", ">=1.2.0"))
        self.assertTrue(package.satisfies("1.10.0", "1.2.0"))
        self.assertFalse(package.satisfies("1.2.0-rc1", ">=1.2.0"))
        self.assertTrue(package.satisfies("1.2.0", "=1.2.0"))
        self.assertFalse(package.satisfies("1.2.1", "=1.2.0"))
        self.assertTrue(package.satisfies("1.9.0", "^1.2.0"))
        self.assertFalse(package.satisfies("2.0.0", "^1.2.0"))
        self.assertFalse(package.satisfies("0.3.0", "^0.2.0"))
        with self.assertRaises(package.SkillError):
            package.check_manifest(dict(manifest(requires={"skills": [{"id": "com.example.weather"}]}), files={"main.py": "0" * 64}))
        with self.assertRaises(package.SkillError):
            package.check_manifest(dict(manifest(requires={"hannah-os": "<2.0.0"}), files={"main.py": "0" * 64}))

    def test_requirements_are_checked_at_install_with_a_clear_error(self):
        needs_geo = manifest(requires={"hannah-os": ">=0.1.0", "skills": [{"id": "com.example.geo", "version": "^2.0.0"}]})
        with self.assertRaises(package.SkillError) as caught:
            self.install(needs_geo)
        self.assertEqual(caught.exception.reason, "requirement")
        self.assertIn("needs the skill com.example.geo (2.0.0 or a newer 2.x), which isn't installed", str(caught.exception))
        self.assertEqual(self.versions(), [])
        self.install(manifest(version="1.4.0", **GEO))
        with self.assertRaises(package.SkillError) as caught:
            self.install(needs_geo)
        self.assertIn("but you have 1.4.0", str(caught.exception))
        self.install(manifest(version="2.1.0", **GEO))
        self.assertEqual(self.install(needs_geo)["version"], "1.2.0")
        with self.assertRaises(package.SkillError) as caught:
            self.install(manifest(version="1.3.0", requires={"hannah-os": ">=99.0.0"}))
        self.assertIn("needs HANNAH OS 99.0.0 or newer, but this computer has HANNAH OS", str(caught.exception))

    # ------------------------------------------------------------ update
    def test_update_installs_the_newer_version_and_removes_the_old(self):
        self.install(manifest())
        done = self.update(manifest(version="1.3.0"))
        self.assertEqual((done["version"], done["previous"], done["removed"]), ("1.3.0", "1.2.0", ["1.2.0"]))
        self.assertEqual(self.versions(), [("com.example.weather", "1.3.0")])

    def test_update_refuses_downgrades_repeats_strangers_and_unknown_skills(self):
        with self.assertRaises(package.SkillError) as caught:
            self.update(manifest())
        self.assertEqual(caught.exception.reason, "not-installed")
        self.install(manifest(version="1.5.0"))
        for man, secret, reason in ((manifest(version="1.4.9"), SECRET, "downgrade"), (manifest(version="1.5.0"), SECRET, "exists"),
                                    (manifest(version="2.0.0", publisher="Other Ltd", publisherKeyId=ed25519.key_id(ed25519.public_key(OTHER))),
                                     OTHER, "publisher-changed")):
            with self.assertRaises(package.SkillError) as caught:
                self.update(man, secret)
            self.assertEqual(caught.exception.reason, reason)
        self.assertEqual(self.versions(), [("com.example.weather", "1.5.0")])

    def test_a_failed_update_keeps_the_installed_version(self):
        self.install(manifest())
        with mock.patch.object(package, "_write_payload", side_effect=package.SkillError("disk full", "failed")):
            with self.assertRaises(package.SkillError):
                self.update(manifest(version="1.3.0"))
        self.assertEqual(self.versions(), [("com.example.weather", "1.2.0")])
        real_load = package.load_installed

        def broken(skill_id, version=None, *args, **kwargs):
            if version == "1.3.0":
                raise package.SkillError("main.py was changed after it was installed.", "tampered")
            return real_load(skill_id, version, *args, **kwargs)
        with mock.patch.object(package, "load_installed", side_effect=broken):
            with self.assertRaises(package.SkillError) as caught:
                self.update(manifest(version="1.3.0"))
        self.assertIn("1.2.0 was kept", str(caught.exception))
        self.assertEqual(self.versions(), [("com.example.weather", "1.2.0")])
        self.assertFalse(os.path.exists(os.path.join(skills_root(self.home), "com.example.weather", "1.3.0")))

    # ------------------------------------------------------------ assignments
    def test_assign_unassign_and_list(self):
        with self.assertRaises(assign.AssignError) as caught:
            assign.assign("com.example.weather", agent="coder", home=self.home)
        self.assertEqual(caught.exception.reason, "not-installed")
        self.install(manifest())
        assign.assign("com.example.weather", agent="coder", home=self.home)
        assign.assign("com.example.weather", workflow="morning-brief", home=self.home)
        assign.assign("com.example.weather", agent="coder", home=self.home)   # twice is once
        row = package.installed(self.home, self.system)[0]
        self.assertEqual(row["assignments"], {"agents": ["coder"], "workflows": ["morning-brief"]})
        self.assertEqual(os.stat(assign.path(self.home)).st_mode & 0o777, 0o600)
        self.assertTrue(assign.allowed("com.example.weather", agent="coder", home=self.home))
        self.assertFalse(assign.allowed("com.example.weather", agent="writer", home=self.home))
        self.assertTrue(assign.allowed("com.example.weather", home=self.home))        # the person themselves
        self.assertEqual(assign.skills_for(workflow="morning-brief", home=self.home), ["com.example.weather"])
        for bad in ({"agent": "a b"}, {"agent": "x", "workflow": "y"}, {}):
            with self.assertRaises(assign.AssignError):
                assign.assign("com.example.weather", home=self.home, **bad)
        assign.unassign("com.example.weather", agent="coder", home=self.home)
        self.assertFalse(assign.allowed("com.example.weather", agent="coder", home=self.home))
        with self.assertRaises(assign.AssignError):
            assign.unassign("com.example.weather", agent="coder", home=self.home)
        package.remove("com.example.weather", home=self.home)
        self.assertEqual(assign.load(self.home), {})                                 # removed skills lose their assignments

    def test_cli_and_actions(self):
        path = self.write(package.build_package(manifest(), FILES, SECRET))
        newer = self.write(package.build_package(manifest(version="1.2.1"), FILES, SECRET), "n.hskill")
        out = io.StringIO()
        env = {"XDG_DATA_HOME": os.path.join(self.home, ".local/share"), "XDG_CONFIG_HOME": os.path.join(self.home, ".config")}
        with mock.patch.dict(os.environ, env), redirect_stdout(out), mock.patch("hannah_os.skills.trust.SYSTEM_DIR", self.system):
            self.assertEqual(skills_cli(["install", path]), 0)
            self.assertEqual(skills_cli(["update", newer]), 0)
            self.assertEqual(skills_cli(["assign", "com.example.weather", "--agent", "coder"]), 0)
            self.assertEqual(skills_cli(["unassign", "com.example.weather", "--agent", "nobody"]), 1)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(lines[1]["version"], "1.2.1")
        self.assertEqual(lines[2]["assignments"]["agents"], ["coder"])
        self.assertEqual(lines[3]["reason"], "not-assigned")
        update = REGISTRY.get("skills.update")
        self.assertEqual(update.build({"path": "/tmp/x.hskill"})[0][-2:], ["update", "/tmp/x.hskill"])
        assign_action = REGISTRY.get("skills.assign")
        self.assertEqual(assign_action.build({"id": "com.example.weather", "workflow": "daily"})[0][-3:],
                         ["com.example.weather", "--workflow", "daily"])
        self.assertTrue(assign_action.check_params({"id": "com.example.weather"}))
        self.assertTrue(assign_action.check_params({"id": "com.example.weather", "agent": "a", "workflow": "b"}))
        self.assertTrue(assign_action.check_params({"id": "com.example.weather", "agent": "--evil"}))
        self.assertEqual({REGISTRY.get(i).risk.value for i in ("skills.update", "skills.assign", "skills.unassign")}, {"user"})


class AgentsOnlyGetAssignedSkillsTest(unittest.TestCase):
    def setUp(self):
        self.model = FakeModel()
        self.env = Env(config={"local": {"endpoint": self.model.url, "model": "fake"}})
        self.model.plan({"understood": "Run the weather skill", "capabilities": ["skills"],
                         "steps": [{"action": "skills.run", "params": {"id": "com.example.weather"}, "why": "asked"}]})
        os.makedirs(os.path.join(self.env.home, ".local/share/hannah/skills/com.example.weather/1.0.0"))

    def tearDown(self):
        self.model.close()
        self.env.close()

    def test_skill_steps_follow_the_assignment(self):
        ai = self.env.intelligence
        mine = ai.ask("run my weather skill")
        self.assertEqual([s["action"] for s in mine["steps"]], ["skills.run"])        # the person may use any skill
        theirs = ai.ask("run my weather skill", agent="coder")
        self.assertEqual(theirs["steps"], [])
        self.assertIn("isn't assigned to the agent coder", " ".join(theirs["notes"]))
        assign.assign("com.example.weather", agent="coder", home=self.env.home)
        self.assertEqual([s["action"] for s in ai.ask("run my weather skill", agent="coder")["steps"]], ["skills.run"])
        self.assertEqual(ai.ask("run my weather skill", workflow="nightly")["steps"], [])
        from hannah_os import rpc
        with self.assertRaises(rpc.RpcError):
            ai.ask("run my weather skill", agent="../x")


if __name__ == "__main__":
    unittest.main()
