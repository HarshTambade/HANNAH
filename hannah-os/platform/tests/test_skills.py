import contextlib
import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
from unittest import mock

from _util import get

from hannah_os.crypto import ed25519, public_key_pem
from hannah_os.skills import package, skills_root
from hannah_os.skills.__main__ import main as skills_cli

SECRET = bytes(range(32))
OTHER = bytes(range(1, 33))
PUBLIC = ed25519.public_key(SECRET)
KEY_ID = ed25519.key_id(PUBLIC)


def manifest(**changes):
    base = {"schema": "hannah-skill/1", "id": "com.example.weather", "name": "Weather", "version": "1.2.0",
            "publisher": "Example Ltd", "publisherKeyId": KEY_ID, "description": "Tells the weather.",
            "entry": "main.py", "permissions": ["network", "write-workspace", "actions:system.summary,apps.list"]}
    base.update(changes)
    return base


FILES = {"main.py": b"print('sunny')\n", "lib/util.py": b"X = 1\n"}


def raw_tar(members, gzip=False):
    """A tar from (TarInfo, bytes|None) pairs, for archives build_package wouldn't make."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz" if gzip else "w") as archive:
        for info, data in members:
            if data is not None:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            else:
                archive.addfile(info)
    return buffer.getvalue()


def member(name, data=None, kind=tarfile.REGTYPE, linkname=""):
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = linkname
    info.mode = 0o644
    return info, (data if kind == tarfile.REGTYPE else None)


def signed_members(man=None, files=None):
    man = dict(man or manifest())
    files = files or FILES
    man["files"] = {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}
    sig = package.sign(man, SECRET)
    return man, [member("skill.json", json.dumps(man).encode()), member("signature.json", json.dumps(sig).encode())] + \
        [member("payload/" + path, data) for path, data in files.items()]


class SkillsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.system = os.path.join(self.tmp.name, "etc-trust")
        os.makedirs(os.path.join(self.home, ".config", "hannah"))
        os.makedirs(self.system)
        self.trust([{"name": "Example Ltd", "publicKey": public_key_pem(PUBLIC)}])

    def tearDown(self):
        self.tmp.cleanup()

    def trust(self, entries, system=False):
        path = os.path.join(self.system, "10-site.json") if system else os.path.join(self.home, ".config/hannah/trusted-publishers.json")
        with open(path, "w") as handle:
            json.dump(entries, handle)

    def write(self, data, name="w.hskill"):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as handle:
            handle.write(data)
        return path

    def install(self, data):
        return package.install(self.write(data), home=self.home, system_trust_dir=self.system)

    def refused(self, data, reason):
        with self.assertRaises(package.SkillError) as caught:
            self.install(data)
        self.assertEqual(caught.exception.reason, reason, str(caught.exception))
        root = skills_root(self.home)
        leftovers = [] if not os.path.isdir(root) else [os.path.join(d, f) for d, _s, fs in os.walk(root) for f in fs]
        self.assertEqual(leftovers, [], "a refused install left files behind")
        return caught.exception

    # ------------------------------------------------------------ good packages
    def test_install_list_remove(self):
        done = self.install(package.build_package(manifest(), FILES, SECRET))
        self.assertEqual((done["id"], done["version"], done["keyId"]), ("com.example.weather", "1.2.0", KEY_ID))
        folder = os.path.join(skills_root(self.home), "com.example.weather", "1.2.0")
        self.assertEqual(done["path"], folder)
        with open(os.path.join(folder, "payload", "lib", "util.py"), "rb") as handle:
            self.assertEqual(handle.read(), b"X = 1\n")
        self.assertTrue(os.path.isdir(os.path.join(self.home, ".local/share/hannah/skill-workspaces/com.example.weather")))
        rows = package.installed(self.home, self.system)
        self.assertEqual([(r["id"], r["version"], r["ok"]) for r in rows], [("com.example.weather", "1.2.0", True)])
        with self.assertRaises(package.SkillError) as caught:
            self.install(package.build_package(manifest(), FILES, SECRET))
        self.assertEqual(caught.exception.reason, "exists")
        self.install(package.build_package(manifest(version="1.10.0"), FILES, SECRET, gzip=True))
        _man, latest = package.load_installed("com.example.weather", home=self.home, system_trust_dir=self.system)
        self.assertTrue(latest.endswith("1.10.0"))                     # semver order, not string order
        removed = package.remove("com.example.weather", "1.2.0", home=self.home)
        self.assertEqual((removed["removed"], removed["remaining"]), (["1.2.0"], ["1.10.0"]))
        package.remove("com.example.weather", home=self.home, purge=True)
        self.assertEqual(package.installed(self.home, self.system), [])
        self.assertFalse(os.path.exists(os.path.join(self.home, ".local/share/hannah/skill-workspaces/com.example.weather")))

    def test_tampering_after_install_is_noticed(self):
        done = self.install(package.build_package(manifest(), FILES, SECRET))
        with open(os.path.join(done["path"], "payload", "main.py"), "ab") as handle:
            handle.write(b"import os; os.system('evil')\n")
        row = package.installed(self.home, self.system)[0]
        self.assertFalse(row["ok"])
        self.assertIn("changed", row["problem"])

    def test_revocation_after_install_stops_it(self):
        self.install(package.build_package(manifest(), FILES, SECRET))
        self.trust([{"name": "Example Ltd", "publicKey": public_key_pem(PUBLIC), "revoked": True}], system=True)
        with self.assertRaises(package.SkillError) as caught:
            package.load_installed("com.example.weather", home=self.home, system_trust_dir=self.system)
        self.assertEqual(caught.exception.reason, "revoked")

    def test_system_trust_dir_is_enough(self):
        os.unlink(os.path.join(self.home, ".config/hannah/trusted-publishers.json"))
        self.trust({"publishers": [{"name": "Example Ltd", "publicKey": public_key_pem(PUBLIC)}]}, system=True)
        self.assertEqual(self.install(package.build_package(manifest(), FILES, SECRET))["publisher"], "Example Ltd")

    # ------------------------------------------------------------ signatures and trust
    def test_untrusted_key(self):
        other_id = ed25519.key_id(ed25519.public_key(OTHER))
        self.refused(package.build_package(manifest(publisherKeyId=other_id), FILES, OTHER), "untrusted")

    def test_revoked_in_system_wins_over_user_trust(self):
        self.trust([{"name": "Example Ltd", "publicKey": public_key_pem(PUBLIC), "revoked": True}], system=True)
        self.refused(package.build_package(manifest(), FILES, SECRET), "revoked")

    def test_publisher_must_own_the_key(self):
        self.refused(package.build_package(manifest(publisher="Someone Else"), FILES, SECRET), "bad-signature")

    def test_signature_by_another_key_claiming_a_trusted_id(self):
        man = manifest()
        man["files"] = {p: hashlib.sha256(d).hexdigest() for p, d in FILES.items()}
        forged = package.sign(man, OTHER)
        forged["keyId"] = KEY_ID
        self.refused(package.build_package(manifest(), FILES, SECRET, signature=forged), "bad-signature")

    def test_unsigned(self):
        _man, members = signed_members()
        members[1] = member("signature.json", b'{"algorithm": "none"}')
        self.refused(raw_tar(members), "unsigned")

    def test_changed_file_after_signing(self):
        man, members = signed_members()
        members[2] = member("payload/main.py", b"print('stolen')\n")
        self.refused(raw_tar(members), "tampered")

    def test_changed_manifest_after_signing(self):
        man, members = signed_members()
        man["permissions"] = ["network", "read-home", "actions:apps.remove"]
        members[0] = member("skill.json", json.dumps(man).encode())
        self.refused(raw_tar(members), "bad-signature")

    def test_extra_or_missing_files(self):
        _man, members = signed_members()
        self.refused(raw_tar(members + [member("payload/extra.py", b"x")]), "tampered")
        self.refused(raw_tar(members[:-1]), "tampered")

    # ------------------------------------------------------------ hostile archives
    def test_path_traversal(self):
        _man, members = signed_members()
        for name in ("payload/../../../.bashrc", "../evil", "/etc/cron.d/evil", "payload/./x/../../y", "payload\\..\\evil"):
            self.refused(raw_tar(members + [member(name, b"x")]), "unsafe-archive")

    def test_links_devices_and_fifos(self):
        _man, members = signed_members()
        for kind, linkname in ((tarfile.SYMTYPE, "/home/user/.ssh/id_ed25519"), (tarfile.LNKTYPE, "skill.json"),
                               (tarfile.CHRTYPE, ""), (tarfile.BLKTYPE, ""), (tarfile.FIFOTYPE, "")):
            self.refused(raw_tar(members + [member("payload/node", kind=kind, linkname=linkname)]), "unsafe-archive")
        # a symlink in place of a listed file is refused too
        self.refused(raw_tar(members[:2] + [member("payload/main.py", kind=tarfile.SYMTYPE, linkname="/etc/shadow"), members[3]]),
                     "unsafe-archive")

    def test_duplicates_and_unexpected_members(self):
        _man, members = signed_members()
        self.refused(raw_tar(members + [members[2]]), "unsafe-archive")
        self.refused(raw_tar(members + [member("README", b"hi")]), "unsafe-archive")

    def test_oversize(self):
        with mock.patch.object(package, "MAX_PACKAGE_BYTES", 4096):
            self.refused(package.build_package(manifest(), {"main.py": b"#" * 10000}, SECRET), "too-large")
            big = package.build_package(manifest(), {"main.py": b"\0" * 200000}, SECRET, gzip=True)
            self.assertLess(len(big), 4096)                        # small on disk, large unpacked
            self.refused(big, "too-large")

    def test_archive_swapped_after_scan_must_still_hold_every_file(self):
        # scan() checks one archive; the payload is written from a second read of the same path. If the file
        # was replaced in between by one that lost a payload file, the install is refused and leaves nothing.
        data = package.build_package(manifest(), FILES, SECRET)
        path = self.write(data)
        scanned = package.scan(path)
        man, members = signed_members(files={"main.py": FILES["main.py"]})
        with open(path, "wb") as handle:
            handle.write(raw_tar(members))
        staging = os.path.join(self.tmp.name, "staging")
        os.mkdir(staging)
        with self.assertRaises(package.SkillError) as caught:
            package._write_payload(path, scanned[2], scanned[0], staging)
        self.assertEqual(caught.exception.reason, "tampered")

    def test_not_a_tar(self):
        self.refused(b"this is not a tar archive at all" * 20, "unreadable")

    def test_manifest_rules(self):
        for bad in (manifest(id="Weather"), manifest(id="weather"), manifest(version="1.2"), manifest(entry="missing.py"),
                    manifest(permissions=["root"]), manifest(permissions=["devices:pci"]), manifest(permissions=["actions:rm -rf"]),
                    manifest(schema="hannah-skill/0")):
            self.refused(package.build_package(bad, FILES, SECRET), "invalid")
        self.refused(package.build_package(manifest(), {"main.py": b"x", "a/../b": b"y"}, SECRET), "unsafe-archive")

    def test_permissions_vocabulary(self):
        granted = package.parse_permissions(["network", "devices:usb", "devices:serial", "actions:system.summary,apps.list", "actions:apps.list"])
        self.assertEqual(granted, {"network": True, "read_home": False, "write_workspace": False, "devices": ["usb", "serial"],
                                   "actions": ["system.summary", "apps.list"]})

    # ------------------------------------------------------------ CLI and actions
    def test_cli_prints_json(self):
        path = self.write(package.build_package(manifest(), FILES, SECRET))
        env = {"HOME": self.home, "XDG_DATA_HOME": os.path.join(self.home, ".local/share"), "XDG_CONFIG_HOME": os.path.join(self.home, ".config")}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            self.assertEqual(skills_cli(["install", path]), 0)
            self.assertEqual(skills_cli(["install", path]), 1)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertTrue(lines[0]["ok"])
        self.assertEqual((lines[1]["ok"], lines[1]["reason"]), (False, "exists"))

    def test_actions(self):
        install = get("skills.install")
        self.assertEqual(install.runs_as, "caller")
        self.assertEqual(install.risk.value, "user")
        self.assertEqual(install.build({"path": "/home/a/w.hskill"})[0][-2:], ["install", "/home/a/w.hskill"])
        for bad in ("relative.hskill", "/home/a/../../etc/x.hskill", "/home/a/w.tar", "/home/a/w\n.hskill"):
            self.assertTrue(install.check_params({"path": bad}), bad)
        run = get("skills.run")
        self.assertEqual(run.needs, ("bwrap",))
        self.assertEqual(run.build({"id": "com.example.weather", "args": ["--city", "Pune"]})[0][-5:],
                         ["run", "com.example.weather", "--", "--city", "Pune"])
        self.assertTrue(run.check_params({"id": "../../x"}))
        remove = get("skills.remove")
        self.assertEqual(remove.build({"id": "com.example.weather", "version": "1.2.0", "purge": True})[0][-5:],
                         ["remove", "com.example.weather", "--version", "1.2.0", "--purge"])


if __name__ == "__main__":
    unittest.main()
