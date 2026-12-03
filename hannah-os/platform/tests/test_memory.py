import os
import sqlite3
import shutil
import tempfile
import time
import unittest

from hannah_os.memory import KINDS, KindDisabled, Memory, SecretRejected, default_path, find_secret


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
        self.assertEqual(len(KINDS), 12)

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

    # --- categories, corrections, per-kind settings ----------------------------

    def test_the_new_categories_are_kinds(self):
        for kind in ("personal", "conversation", "task", "knowledge", "preference", "project", "application", "device",
                     "workflow", "activity", "agent", "system"):
            self.assertIn(kind, KINDS)
            self.assertEqual(self.memory.remember(f"a {kind} memory", kind)["kind"], kind)

    def test_update_corrects_keeps_uid_and_refuses_secrets(self):
        item = self.memory.remember("The thesis is due in May", "task", created=time.time() - 100)
        self.assertEqual(item["updated"], item["created"])
        fixed = self.memory.update(item["id"], "The thesis is due in June")
        self.assertEqual((fixed["id"], fixed["uid"], fixed["kind"], fixed["created"]), (item["id"], item["uid"], "task", item["created"]))
        self.assertEqual(fixed["text"], "The thesis is due in June")
        self.assertGreater(fixed["updated"], item["created"])
        again = self.memory.update(item["id"], "The thesis is due in July")
        self.assertGreater(again["updated"], fixed["updated"])
        for secret in ("password=hunter2", "use sk-proj-ABCDEFGHIJKLMNOPQRSTUV", "ghp_abcdefghijklmnopqrstuvwxyz0123"):  # secretscan:allow
            with self.assertRaises(SecretRejected):
                self.memory.update(item["id"], secret)
        self.assertEqual(self.memory.list()[0]["text"], "The thesis is due in July")
        with self.assertRaises(ValueError):
            self.memory.update(item["id"], "   ")
        self.assertIsNone(self.memory.update(99999, "nothing here"))

    def test_a_disabled_kind_is_refused_and_not_used_but_stays_visible(self):
        self.memory.remember("The rover project uses ROS 2", "project")
        self.memory.remember("Rover battery is swapped weekly", "device")
        state = self.memory.set_kind_enabled("project", False)
        self.assertFalse(state["enabled"])
        self.assertEqual(state["count"], 1)
        with self.assertRaises(KindDisabled):
            self.memory.remember("The rover project needs lidar", "project")
        self.assertEqual([m["kind"] for m in self.memory.relevant("rover project")], ["device"])
        self.assertEqual(len(self.memory.list(kind="project")), 1)   # still visible, to forget or re-enable
        # Kept in the database: still off after reopening.
        self.memory.close()
        self.memory = Memory(self.path)
        self.assertIn("project", self.memory.disabled_kinds())
        with self.assertRaises(KindDisabled):
            self.memory.remember("again", "project")
        self.memory.set_kind_enabled("project", True)
        self.memory.remember("The rover project needs lidar", "project")
        with self.assertRaises(ValueError):
            self.memory.set_kind_enabled("gossip", False)
        with self.assertRaises(ValueError):
            self.memory.set_kind_enabled("project", "no")

    def test_retention_per_kind_and_kinds_report(self):
        now = time.time()
        self.memory.remember("old task", "task", created=now - 10 * 86400)
        self.memory.remember("new task", "task", created=now - 1 * 86400)
        self.memory.remember("old activity", "activity", created=now - 40 * 86400)
        self.memory.remember("older activity", "activity", created=now - 100 * 86400)
        kinds = {k["kind"]: k for k in self.memory.kinds()}
        self.assertEqual(list(kinds), list(KINDS))
        self.assertEqual((kinds["activity"]["retentionDays"], kinds["activity"]["retentionSource"]), (30, "default"))
        self.assertEqual((kinds["task"]["retentionDays"], kinds["task"]["count"], kinds["task"]["enabled"]), (None, 2, True))
        self.assertEqual(kinds["conversation"]["label"], "Conversation summaries")
        # The person's setting wins over the configuration's.
        self.memory.set_retention("task", 7)
        self.memory.set_retention("activity", None)          # keep activity until forgotten
        self.assertEqual(self.memory.apply_retention({"activity": 30, "task": 365}, now=now), {"task": 1})
        self.assertEqual(sorted(m["text"] for m in self.memory.list(kind=None)), ["new task", "old activity", "older activity"])
        kinds = {k["kind"]: k for k in self.memory.kinds({"activity": 30})}
        self.assertEqual((kinds["task"]["retentionDays"], kinds["task"]["retentionSource"]), (7, "user"))
        self.assertEqual((kinds["activity"]["retentionDays"], kinds["activity"]["retentionSource"]), (None, "user"))
        # Back to the default: activity is purged at 30 days again, and the configuration applies.
        self.memory.set_retention("activity", None, default=True)
        self.assertEqual({k["kind"]: k for k in self.memory.kinds({"activity": 60})}["activity"]["retentionSource"], "config")
        self.assertEqual(self.memory.apply_retention({"activity": 60}, now=now), {"activity": 1})
        for bad in (0, -1, 40000, "7", True):
            with self.assertRaises(ValueError):
                self.memory.set_retention("task", bad)
        # A bad configuration value never deletes anything early.
        self.assertEqual(self.memory.retention_policy({"knowledge": -5})["knowledge"], None)

    def test_forgotten_after_update_and_search_and_workspaces(self):
        a = self.memory.remember("Draft 50% of the grant_report", "task")
        self.memory.remember("Thesis outline", "task", workspace="thesis")
        self.assertEqual(len(self.memory.list(search="50%")), 1)
        self.assertEqual(len(self.memory.list(search="grant_r")), 1)
        self.assertEqual(self.memory.list(search="100%"), [])
        self.assertEqual(self.memory.workspaces(), [{"workspace": "default", "count": 1}, {"workspace": "thesis", "count": 1}])
        self.memory.update(a["id"], "Draft all of the grant report")
        self.assertTrue(self.memory.forget(a["id"]))
        self.assertIn(a["uid"], self.memory.sync_state()["forgotten"])
        self.assertIn("kinds", self.memory.export())

    def test_an_old_database_is_migrated_in_place(self):
        old = os.path.join(self.tmp, "old", "os-memory.sqlite")
        os.makedirs(os.path.dirname(old))
        with sqlite3.connect(old) as db:   # the schema before uids, corrections and kind settings
            db.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, workspace TEXT NOT NULL, kind TEXT NOT NULL,"
                       " text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'user', created REAL NOT NULL, meta TEXT NOT NULL DEFAULT '{}')")
            db.execute("INSERT INTO memories (workspace, kind, text, created) VALUES ('default', 'project', 'rover firmware', 5)")
        db.close()
        memory = Memory(old)
        try:
            item = memory.list()[0]
            self.assertEqual((item["text"], item["created"], item["updated"]), ("rover firmware", 5, 5))
            self.assertRegex(item["uid"], r"\A[0-9a-f]{32}\Z")
            fixed = memory.update(item["id"], "rover firmware v2")
            self.assertEqual(fixed["uid"], item["uid"])
            memory.set_kind_enabled("personal", False)
        finally:
            memory.close()
        memory = Memory(old)   # opening a migrated database again changes nothing
        try:
            self.assertEqual(memory.list()[0]["text"], "rover firmware v2")
            self.assertEqual(memory.disabled_kinds(), {"personal"})
            columns = {row[1] for row in memory._db.execute("PRAGMA table_info(memories)")}
            self.assertTrue({"uid", "updated"} <= columns)
        finally:
            memory.close()


if __name__ == "__main__":
    unittest.main()
