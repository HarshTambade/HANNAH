import os
import shutil
import tempfile
import time
import unittest

from hannah_os.memory import KINDS, Memory, SecretRejected, default_path, find_secret


class MemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "hannah", "os-memory.sqlite")
        self.memory = Memory(self.path)

    def tearDown(self):
        self.memory.close()
        shutil.rmtree(self.tmp)

    def test_file_is_private(self):
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(self.path)).st_mode & 0o777, 0o700)

    def test_default_path(self):
        old = dict(os.environ)
        try:
            os.environ.pop("HANNAH_OS_MEMORY_DB", None)
            os.environ.pop("XDG_DATA_HOME", None)
            os.environ["HOME"] = "/home/x"
            self.assertEqual(default_path(), "/home/x/.local/share/hannah/os-memory.sqlite")
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_remember_list_forget_export_scoped_by_workspace(self):
        a = self.memory.remember("Prefers the Python dev environment", "preference")
        self.memory.remember("Rover firmware lives in ~/rover", "project", workspace="robots")
        self.assertEqual([m["id"] for m in self.memory.list()], [a["id"]])
        self.assertEqual(len(self.memory.list("robots")), 1)
        self.assertEqual(len(self.memory.list(None)), 2)
        self.assertEqual(self.memory.list(kind="project"), [])
        self.assertEqual(len(self.memory.export()["memories"]), 2)
        self.assertTrue(self.memory.forget(a["id"]))
        self.assertFalse(self.memory.forget(a["id"]))
        with self.assertRaises(ValueError):
            self.memory.remember("x", "gossip")
        with self.assertRaises(ValueError):
            self.memory.remember("x", "project", workspace="../etc")
        self.assertEqual(len(KINDS), 8)

    def test_secrets_are_refused(self):
        for text in ("my password=hunter2", "wifi passphrase: correct-horse", "api_key = abcd1234efgh",
                     "token: 9f8e7d6c5b4a", "use sk-proj-ABCDEFGHIJKLMNOPQRSTUV", "AKIAABCDEFGHIJKLMNOP",
                     "ghp_abcdefghijklmnopqrstuvwxyz0123", "-----BEGIN OPENSSH PRIVATE KEY-----\nabc",  # secretscan:allow (fake key shapes the memory must refuse)
                     "Authorization: Bearer abcdefghijklmnopqrstuvwxyz", "https://bob:s3cret@example.com/repo"):
            with self.assertRaises(SecretRejected, msg=text):
                self.memory.remember(text, "preference")
        self.assertEqual(self.memory.export()["memories"], [])
        self.assertIsNone(find_secret("I forgot my password again"))
        self.assertIsNone(find_secret("connect to the token ring network"))
        with self.assertRaises(SecretRejected):
            self.memory.remember("ok text", "system", meta={"password": "x", "note": "password=abc"})

    def test_retention_purges_old_activity_only_by_default(self):
        now = time.time()
        self.memory.remember("old activity", "activity", created=now - 31 * 86400)
        self.memory.remember("new activity", "activity", created=now - 5 * 86400)
        self.memory.remember("old preference", "preference", created=now - 400 * 86400)
        self.assertEqual(self.memory.apply_retention(now=now), {"activity": 1})
        self.assertEqual(sorted(m["text"] for m in self.memory.list()), ["new activity", "old preference"])
        self.assertEqual(self.memory.apply_retention({"preference": 365, "activity": None}, now=now), {"preference": 1})
        self.assertEqual([m["text"] for m in self.memory.list()], ["new activity"])

    def test_relevant_ranks_by_keyword_overlap(self):
        self.memory.remember("The rover project uses ROS 2 humble", "project")
        self.memory.remember("Prefers dark mode", "preference")
        self.memory.remember("Rover battery is swapped weekly", "device")
        found = self.memory.relevant("set up ROS for the rover project")
        self.assertEqual(found[0]["text"], "The rover project uses ROS 2 humble")
        self.assertEqual(len(found), 2)
        self.assertEqual(self.memory.relevant("the and of"), [])

    def test_reopening_keeps_data(self):
        self.memory.remember("kept", "system")
        self.memory.close()
        self.memory = Memory(self.path)
        self.assertEqual(self.memory.list()[0]["text"], "kept")


if __name__ == "__main__":
    unittest.main()
