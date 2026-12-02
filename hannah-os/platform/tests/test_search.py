"""search.py: per-user universal search over a fake home, fake XDG dirs and a temporary memory file."""
import os
import shutil
import stat
import tempfile
import time
import unittest
from unittest import mock

from hannah_os import search
from hannah_os.memory import Memory

DESKTOP = {
    # the system's entries
    "usr/share/applications/org.gnome.TextEditor.desktop":
        "[Desktop Entry]\nType=Application\nName=Text Editor\nName[de]=Texteditor\nExec=gnome-text-editor %U\n"
        "Icon=org.gnome.TextEditor\nCategories=Utility;TextEditor;\n",
    "usr/share/applications/budget-helper.desktop":
        "[Desktop Entry]\nType=Application\nName=Budget Helper (hidden from menus)\nExec=budget-helper\nNoDisplay=true\n",
    "usr/share/applications/old-budget.desktop":
        "[Desktop Entry]\nType=Application\nName=Old Budget\nExec=old-budget\n",
    "usr/share/applications/budget-link.desktop":
        "[Desktop Entry]\nType=Link\nName=Budget Website\nURL=https://example.org\n",
    "usr/share/applications/budget-planner.desktop":
        "[Desktop Entry]\nType=Application\nName=Budget Planner\nExec=budget-planner\nIcon=budget\nCategories=Office;Finance;\n",
    # the user's override hides one of the system's entries
    "home/.local/share/applications/old-budget.desktop":
        "[Desktop Entry]\nType=Application\nName=Old Budget\nExec=old-budget\nHidden=true\n",
}


def write(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


class SearchTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.home = os.path.join(self.tmp, "home")
        self.outside = os.path.join(self.tmp, "elsewhere")
        for rel, text in DESKTOP.items():
            write(os.path.join(self.tmp, rel), text)
        self.app_dirs = [os.path.join(self.home, ".local/share"), os.path.join(self.tmp, "usr/share")]
        write(os.path.join(self.home, "Documents/budget-2026.ods"), "x")
        write(os.path.join(self.home, "Documents/notes.txt"), "x")
        write(os.path.join(self.home, "Documents/Budget Archive/2019.ods"), "x")
        write(os.path.join(self.home, "Projects/webapp/package.json"), '{"name": "webapp"}')
        write(os.path.join(self.home, "Projects/webapp/src/budget.js"), "x")
        write(os.path.join(self.home, "Projects/webapp/node_modules/budget/index.js"), "x")
        write(os.path.join(self.home, ".secret/budget-hidden.txt"), "x")
        write(os.path.join(self.home, ".cache/budget-cache.bin"), "x")
        write(os.path.join(self.outside, "budget-outside.txt"), "x")
        os.symlink(self.outside, os.path.join(self.home, "linked-out"))
        os.symlink(os.path.join(self.outside, "budget-outside.txt"), os.path.join(self.home, "budget-link.txt"))
        self.locked = []

    def lock(self, path):
        os.chmod(path, 0)
        self.locked.append(path)

    def tearDown(self):
        for path in self.locked:
            os.chmod(path, 0o700)
        shutil.rmtree(self.tmp)

    def q(self, text, **kw):
        kw.setdefault("home", self.home)
        kw.setdefault("app_dirs", self.app_dirs)
        kw.setdefault("refresh", "always")
        return search.query(text, **kw)

    def paths(self, hits):
        return {hit.get("path") for hit in hits if hit.get("path")}


class FilesTest(SearchTestBase):
    def test_files_and_folders_of_the_home(self):
        hits = self.q("budget", kinds=("file", "folder"))
        found = self.paths(hits)
        self.assertIn(os.path.join(self.home, "Documents/budget-2026.ods"), found)
        self.assertIn(os.path.join(self.home, "Documents/Budget Archive"), found)
        self.assertIn(os.path.join(self.home, "Projects/webapp/src/budget.js"), found)
        kinds = {hit["path"]: hit["kind"] for hit in hits}
        self.assertEqual(kinds[os.path.join(self.home, "Documents/Budget Archive")], "folder")
        self.assertEqual(kinds[os.path.join(self.home, "Documents/budget-2026.ods")], "file")
        hit = next(item for item in hits if item["path"].endswith("budget-2026.ods"))
        self.assertEqual(hit["id"], "file:" + hit["path"])
        self.assertEqual(hit["subtitle"], "~/Documents")

    def test_hidden_cache_and_dependency_folders_are_skipped(self):
        found = " ".join(self.paths(self.q("budget", kinds=("file", "folder"))))
        self.assertNotIn("budget-hidden", found)
        self.assertNotIn("budget-cache", found)
        self.assertNotIn("node_modules", found)

    def test_symlinks_never_lead_out_of_the_home(self):
        found = " ".join(self.paths(self.q("budget", kinds=("file", "folder"))))
        self.assertNotIn("budget-outside", found)
        self.assertNotIn("budget-link", found)
        self.assertNotIn("linked-out", found)

    def test_a_file_swapped_for_a_link_after_indexing_is_refused(self):
        self.q("budget", kinds=("file",))
        target = os.path.join(self.home, "Documents/budget-2026.ods")
        os.unlink(target)
        os.symlink(os.path.join(self.outside, "budget-outside.txt"), target)
        self.assertNotIn(target, self.paths(self.q("budget", kinds=("file",), refresh="never")))

    def test_an_unreadable_folder_is_never_returned(self):
        private = os.path.join(self.home, "other-user")
        write(os.path.join(private, "budget-theirs.txt"), "x")
        self.lock(private)
        found = self.paths(self.q("budget theirs", kinds=("file",)))
        self.assertEqual(found, set())

    def test_a_folder_locked_after_indexing_is_checked_again_at_query_time(self):
        shared = os.path.join(self.home, "Shared")
        write(os.path.join(shared, "budget-shared.txt"), "x")
        self.assertEqual(len(self.q("budget-shared", kinds=("file",))), 1)
        self.lock(shared)
        self.assertEqual(self.q("budget-shared", kinds=("file",), refresh="never"), [])
        # and the next refresh drops what it can no longer list
        index = search.SearchIndex(self.home)
        try:
            index.refresh(now=time.time() + 10)
            self.assertEqual(index.candidates(["budget-shared"], 10), [])
        finally:
            index.close()

    def test_a_deleted_file_disappears_even_before_a_refresh(self):
        self.q("notes", kinds=("file",))
        os.unlink(os.path.join(self.home, "Documents/notes.txt"))
        self.assertEqual(self.q("notes", kinds=("file",), refresh="never"), [])

    def test_projects_are_folders_with_markers(self):
        hits = self.q("webapp", kinds=("project",))
        self.assertEqual([hit["path"] for hit in hits], [os.path.join(self.home, "Projects/webapp")])
        self.assertEqual(hits[0]["kind"], "project")
        self.assertEqual(hits[0]["id"], "project:" + hits[0]["path"])
        # asked only for folders, a project folder is still a folder
        self.assertEqual(self.q("webapp", kinds=("folder",))[0]["kind"], "folder")


class IndexTest(SearchTestBase):
    def test_index_file_is_private_and_in_the_users_data_dir(self):
        self.q("budget", kinds=("file",))
        path = search.index_path(self.home)
        self.assertEqual(path, os.path.join(self.home, ".local/share/hannah/search.sqlite"))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)

    def test_refresh_index_only_when_stale(self):
        self.assertEqual(self.q("budget-2026", kinds=("file",), refresh="never"), [])   # nothing indexed yet
        stats = search.refresh_index(home=self.home)
        self.assertIsNotNone(stats)
        self.assertGreater(stats["added"], 3)
        self.assertIsNone(search.refresh_index(home=self.home))   # fresh: nothing done
        self.assertEqual(len(self.q("budget-2026", kinds=("file",), refresh="never")), 1)
        self.assertIsNotNone(search.refresh_index(home=self.home, max_age=-1))

    def test_refresh_is_incremental(self):
        old = time.time() - 3600
        for folder, subdirs, _files in os.walk(self.home):
            os.utime(folder, (old, old))
        index = search.SearchIndex(self.home)
        later = time.time() + 10   # past the two-second window in which a just-changed folder is listed again
        try:
            first = index.refresh(now=later)
            self.assertGreater(first["listed"], 3)
            second = index.refresh(now=later)
            self.assertEqual(second["listed"], 0)
            self.assertGreater(second["unchanged"], 3)
            self.assertEqual(second["added"], 0)
            write(os.path.join(self.home, "Documents/budget-new.ods"), "x")
            third = index.refresh(now=time.time() + 10)
            self.assertEqual(third["listed"], 1)
            self.assertEqual(third["added"], 1)
            self.assertEqual(len(index.candidates(["budget-new"], 5)), 1)
            os.unlink(os.path.join(self.home, "Documents/budget-new.ods"))
            shutil.rmtree(os.path.join(self.home, "Documents/Budget Archive"))
            fourth = index.refresh(now=time.time() + 10)
            self.assertEqual(fourth["removed"], 2)
            self.assertEqual(index.candidates(["2019"], 5), [])
        finally:
            index.close()

    def test_limits(self):
        for number in range(30):
            write(os.path.join(self.home, f"many/file-{number:02}.txt"), "x")
        deep = os.path.join(self.home, *[f"d{level}" for level in range(12)], "deepfile.txt")
        write(deep, "x")
        index = search.SearchIndex(self.home, max_depth=4)
        try:
            index.refresh()
            self.assertEqual(index.candidates(["deepfile"], 5), [])
            self.assertEqual(len(index.candidates(["d2"], 5)), 1)
            self.assertEqual(index.candidates(["d5"], 5), [])
        finally:
            index.close()
        small = search.SearchIndex(self.home, path=os.path.join(self.tmp, "small.sqlite"), max_entries=10)
        try:
            stats = small.refresh()
            self.assertTrue(stats["truncated"])
            self.assertLess(small.count(), 40)
        finally:
            small.close()

    def test_query_limit_and_text_bounds(self):
        for number in range(30):
            write(os.path.join(self.home, f"many/report-{number:02}.txt"), "x")
        self.assertEqual(len(self.q("report", kinds=("file",), limit=7)), 7)
        self.assertEqual(self.q("   "), [])
        with self.assertRaises(ValueError):
            self.q("x", kinds=("passwords",))


class ScopeTest(SearchTestBase):
    def test_refuses_another_uid(self):
        with self.assertRaises(search.SearchRefused):
            self.q("budget", uid=os.getuid() + 1)
        self.assertTrue(self.q("budget", uid=os.getuid()))

    def test_refuses_to_run_as_root(self):
        with mock.patch.object(search, "_euid", return_value=0):
            with self.assertRaises(search.SearchRefused):
                self.q("budget")

    def test_refuses_a_home_the_user_does_not_own(self):
        if os.stat("/").st_uid == os.getuid():
            self.skipTest("running as the owner of /")
        with self.assertRaises(search.SearchRefused):
            self.q("budget", home="/", kinds=("file",))
        with self.assertRaises(search.SearchRefused):
            self.q("budget", home=os.path.join(self.tmp, "missing"), kinds=("file",))

    def test_kinds_without_a_home_need_no_home(self):
        hits = search.query("wifi", kinds=("setting",), home="/nonexistent")
        self.assertEqual(hits[0]["id"], "setting:network")


class OtherSourcesTest(SearchTestBase):
    def test_apps_respect_nodisplay_hidden_type_and_overrides(self):
        hits = self.q("budget", kinds=("app",))
        self.assertEqual([hit["id"] for hit in hits], ["app:budget-planner.desktop"])
        self.assertEqual(hits[0]["title"], "Budget Planner")
        self.assertEqual(hits[0]["icon"], "budget")
        self.assertEqual(hits[0]["desktopId"], "budget-planner.desktop")
        self.assertEqual([hit["title"] for hit in self.q("text editor", kinds=("app",))], ["Text Editor"])
        self.assertEqual([hit["title"] for hit in self.q("finance", kinds=("app",))], ["Budget Planner"])

    def test_actions_by_title_only(self):
        hits = self.q("rename computer", kinds=("action",))
        self.assertEqual(hits[0]["id"], "action:hostname.set")
        self.assertEqual(hits[0]["title"], "Rename this computer")
        self.assertEqual(hits[0]["risk"], "privileged")
        self.assertNotIn("params", hits[0])

    def test_settings_sections(self):
        hits = self.q("wifi", kinds=("setting",))
        self.assertEqual([hit["id"] for hit in hits], ["setting:network"])
        self.assertIn("setting:developer-options", [hit["id"] for hit in self.q("developer", kinds=("setting",))])

    def test_memory_is_read_from_the_users_own_file_and_never_created(self):
        path = os.path.join(self.home, ".local/share/hannah/os-memory.sqlite")
        self.assertEqual(self.q("dark", kinds=("memory",)), [])
        self.assertFalse(os.path.exists(path))
        memory = Memory(path)
        memory.remember("Prefers dark mode while coding", "preference")
        memory.remember("Works on the webapp project", "project", workspace="work")
        memory.close()
        hits = self.q("dark mode", kinds=("memory",))
        self.assertEqual([hit["title"] for hit in hits], ["Prefers dark mode while coding"])
        self.assertTrue(hits[0]["id"].startswith("memory:"))
        self.assertEqual(len(self.q("webapp", kinds=("memory",))), 1)

    def test_skills_from_the_users_install(self):
        rows = [{"id": "com.example.weather", "version": "1.0.0", "name": "Weather", "description": "Forecasts"},
                {"id": "com.example.weather", "version": "0.9.0", "name": "Weather", "description": "Forecasts"}]
        with mock.patch("hannah_os.skills.package.installed", return_value=rows) as installed:
            hits = self.q("forecast", kinds=("skill",))
        installed.assert_called_once_with(self.home)
        self.assertEqual([hit["id"] for hit in hits], ["skill:com.example.weather"])
        self.assertEqual(self.q("weather", kinds=("skill",)), [])   # nothing installed in the fake home

    def test_everything_ranked_together(self):
        hits = self.q("budget", limit=50)
        kinds = {hit["kind"] for hit in hits}
        self.assertTrue({"app", "file", "folder"} <= kinds)
        scores = [hit["score"] for hit in hits]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_scoring(self):
        self.assertEqual(search.score(["notes"], "notes"), 100)
        self.assertGreater(search.score(["not"], "notes.txt"), search.score(["tes"], "notes.txt"))
        self.assertEqual(search.score(["notes", "zzz"], "notes"), 0)
        self.assertGreater(search.score(["archive"], "Budget Archive"), 0)


if __name__ == "__main__":
    unittest.main()
