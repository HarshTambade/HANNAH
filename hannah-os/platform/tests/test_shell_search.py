"""shell_search.py: SearchProvider2 result shaping and activation, with a fake index.

The D-Bus glue (serve) and GNOME Shell's use of it are not run here and are unverified
on a real Linux GNOME session; these tests cover the pure logic and the data files.
"""
import configparser
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

from hannah_os import search, shell_search

PLATFORM = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

HITS = [
    {"id": "app:budget-planner.desktop", "kind": "app", "title": "Budget Planner", "subtitle": "Application",
     "icon": "budget", "score": 70},
    {"id": "file:/home/ana/Documents/budget.ods", "kind": "file", "title": "budget.ods", "subtitle": "~/Documents",
     "icon": "text-x-generic", "score": 60, "path": "/home/ana/Documents/budget.ods"},
    {"id": "setting:storage", "kind": "setting", "title": "Storage", "subtitle": "Settings", "icon": "preferences-system",
     "score": 8},
    {"id": "action:disk.usage", "kind": "action", "title": "Show disk usage", "subtitle": "HANNAH action (read)",
     "icon": "hannah", "score": 8},
]
# What the real sources also match on, beyond title, path and subtitle (keywords, ids, categories).
HIDDEN_MATCH = {"setting:storage": "disk space budget quota", "action:disk.usage": "disk.usage budget files"}


class FakeIndex:
    """Matches like search.query: every word must hit the title or one of the hidden fields."""

    def __init__(self, hits):
        self.hits = hits
        self.calls = []

    def __call__(self, text, kinds, limit):
        self.calls.append((text, tuple(kinds), limit))
        words = search.tokens(text)
        return [hit for hit in self.hits if hit["kind"] in kinds and search.score(
            words, hit["title"], hit.get("path") or "", hit["subtitle"], HIDDEN_MATCH.get(hit["id"], ""))][:limit]


class ShellSearchTest(unittest.TestCase):
    def setUp(self):
        self.index = FakeIndex(HITS)
        self.launched = []
        self.reachable = {"/home/ana/Documents/budget.ods"}
        self.logic = shell_search.ShellSearch(
            search_fn=self.index, launcher=self.launched.append, is_reachable=lambda path: path in self.reachable,
            visible_apps=lambda: ["budget-planner.desktop"],
            action_title=lambda action_id: {"disk.usage": "Show disk usage"}.get(action_id))

    def test_initial_result_set(self):
        ids = self.logic.get_initial_result_set(["bud", "get"])
        self.assertEqual(ids, [hit["id"] for hit in HITS])   # two of them only through hidden fields
        self.assertEqual(self.index.calls, [("bud get", shell_search.OVERVIEW_KINDS, shell_search.MAX_RESULTS)])
        self.assertNotIn("memory", shell_search.OVERVIEW_KINDS)
        self.assertEqual(self.logic.get_initial_result_set(["", " "]), [])

    def test_subsearch_narrows_previous_results(self):
        previous = self.logic.get_initial_result_set(["bud"])
        self.assertEqual(self.logic.get_subsearch_result_set(previous, ["budget", "plan"]), ["app:budget-planner.desktop"])
        self.assertEqual(self.logic.get_subsearch_result_set(previous, ["budget.o"]), ["file:/home/ana/Documents/budget.ods"])
        self.assertEqual(self.logic.get_subsearch_result_set(previous + ["file:/unknown"], ["zzz"]), [])
        self.assertEqual(self.logic.get_subsearch_result_set(previous, ["", " "]), [])

    def test_subsearch_keeps_hits_matched_on_hidden_fields(self):
        previous = self.logic.get_initial_result_set(["dis"])
        self.assertEqual(previous, ["setting:storage", "action:disk.usage"])
        # "disk space" is only in the setting's keywords; re-scoring the title would drop it
        self.assertEqual(self.logic.get_subsearch_result_set(previous, ["disk", "space"]), ["setting:storage"])
        self.assertEqual(self.logic.get_subsearch_result_set(previous, ["disk"]), previous)

    def test_subsearch_never_adds_results_that_were_not_there(self):
        previous = ["setting:storage"]
        self.logic.get_initial_result_set(["budget"])
        self.assertEqual(self.logic.get_subsearch_result_set(previous, ["budget"]), ["setting:storage"])

    def test_subsearch_with_the_real_sources(self):
        """Typing 'wif' then 'wifi' keeps the Network setting (matched on its keywords) and an app
        matched on its categories, which narrowing on visible text alone dropped."""
        tmp = os.path.realpath(tempfile.mkdtemp())
        try:
            home = os.path.join(tmp, "home")
            apps = os.path.join(tmp, "usr", "share", "applications")
            os.makedirs(home)
            os.makedirs(apps)
            with open(os.path.join(apps, "ledger.desktop"), "w") as handle:
                handle.write("[Desktop Entry]\nType=Application\nName=Ledger\nExec=ledger\nCategories=Office;Finance;\n")
            dirs = [os.path.join(tmp, "usr", "share")]
            logic = shell_search.ShellSearch(
                search_fn=lambda text, kinds, limit: search.query(text, kinds=kinds, limit=limit, home=home,
                                                                   app_dirs=dirs, refresh="never"),
                kinds=("app", "setting"), launcher=self.launched.append)
            previous = logic.get_initial_result_set(["wif"])
            self.assertIn("setting:network", previous)
            self.assertIn("setting:network", logic.get_subsearch_result_set(previous, ["wifi"]))
            previous = logic.get_initial_result_set(["fin"])
            self.assertIn("app:ledger.desktop", previous)
            self.assertEqual(logic.get_subsearch_result_set(previous, ["finance"]), ["app:ledger.desktop"])
        finally:
            shutil.rmtree(tmp)

    def test_result_metas(self):
        self.logic.get_initial_result_set(["budget"])
        metas = self.logic.get_result_metas(["file:/home/ana/Documents/budget.ods", "app:budget-planner.desktop", "app:gone"])
        self.assertEqual(metas, [
            {"id": "file:/home/ana/Documents/budget.ods", "name": "budget.ods", "description": "~/Documents", "gicon": "text-x-generic"},
            {"id": "app:budget-planner.desktop", "name": "Budget Planner", "description": "Application", "gicon": "budget"},
        ])
        for meta in metas:
            self.assertTrue(all(isinstance(value, str) for value in meta.values()))

    def test_activation_only_opens(self):
        self.assertEqual(self.logic.activate_result("app:budget-planner.desktop", ["b"], 0), ["gtk-launch", "budget-planner"])
        self.assertEqual(self.logic.activate_result("file:/home/ana/Documents/budget.ods"),
                         ["xdg-open", "file:///home/ana/Documents/budget.ods"])
        self.assertEqual(self.logic.activate_result("action:disk.usage"), ["xdg-open", "hannah://ask?q=Show%20disk%20usage"])
        self.assertEqual(self.logic.activate_result("setting:storage"), ["xdg-open", "hannah://settings"])
        self.assertEqual(self.logic.activate_result("skill:com.example.weather"), ["xdg-open", "hannah://marketplace"])
        self.assertEqual(self.logic.activate_result("memory:4"), ["xdg-open", "hannah://memory"])
        self.assertEqual(len(self.launched), 6)
        for argv in self.launched:
            self.assertIn(argv[0], ("xdg-open", "gtk-launch"))
            self.assertEqual(len(argv), 2)

    def test_activation_refuses_what_it_cannot_check(self):
        for bad in ("app:not-installed.desktop", "app:-evil.desktop", "app:../x.desktop", "file:/home/ana/gone.txt",
                    "file:relative.txt", "action:system.erase_everything", "unknown:thing", "nothing"):
            with self.assertRaises(ValueError, msg=bad):
                self.logic.activate_result(bad)
        self.assertEqual(self.launched, [])

    def test_a_runnable_file_opens_its_folder(self):
        tmp = os.path.realpath(tempfile.mkdtemp())
        try:
            script = os.path.join(tmp, "run me.sh")
            launcher = os.path.join(tmp, "evil.desktop")
            for path in (script, launcher):
                with open(path, "w") as handle:
                    handle.write("#!/bin/sh\n")
            os.chmod(script, 0o755)
            self.reachable.update({script, launcher})
            folder_uri = "file://" + tmp.replace(" ", "%20")
            self.assertEqual(self.logic.activate_result("file:" + script), ["xdg-open", folder_uri])
            self.assertEqual(self.logic.activate_result("file:" + launcher), ["xdg-open", folder_uri])
        finally:
            shutil.rmtree(tmp)

    def test_launch_search_fills_the_ask_box(self):
        self.assertEqual(self.logic.launch_search(["tax", "forms"], 0), ["xdg-open", "hannah://ask?q=tax%20forms"])
        self.assertEqual(self.logic.launch_search([], 0), ["xdg-open", "hannah://ask"])

    def test_default_search_function_never_refreshes_in_the_call(self):
        with mock.patch.object(search, "query", return_value=HITS[:1]) as query:
            logic = shell_search.ShellSearch(launcher=self.launched.append)
            self.assertEqual(logic.get_initial_result_set(["budget"]), ["app:budget-planner.desktop"])
        query.assert_called_once_with("budget", kinds=shell_search.OVERVIEW_KINDS, limit=shell_search.MAX_RESULTS,
                                      refresh="never")

    def test_refresh_runs_in_the_background_one_at_a_time(self):
        started, release = threading.Event(), threading.Event()
        calls = []

        def slow_refresh():
            calls.append(1)
            started.set()
            release.wait(5)

        logic = shell_search.ShellSearch(search_fn=self.index, launcher=self.launched.append, refresh_fn=slow_refresh)
        thread = logic.refresh_in_background()
        self.assertTrue(started.wait(5))
        self.assertIsNone(logic.refresh_in_background())   # one is already running
        self.assertEqual(logic.get_initial_result_set(["budget"])[0], "app:budget-planner.desktop")   # not blocked
        release.set()
        thread.join(5)
        self.assertEqual(calls, [1])
        again = logic.refresh_in_background()
        again.join(5)
        self.assertEqual(calls, [1, 1])

    def test_a_failed_refresh_does_not_stop_the_provider(self):
        def broken():
            raise search.SearchRefused("no home")
        logic = shell_search.ShellSearch(search_fn=self.index, launcher=self.launched.append, refresh_fn=broken)
        with mock.patch("sys.stderr"):
            logic.refresh_in_background().join(5)
        self.assertEqual(logic.get_initial_result_set(["budget"])[0], "app:budget-planner.desktop")

    def test_default_refresh_is_refresh_index(self):
        logic = shell_search.ShellSearch(search_fn=self.index, launcher=self.launched.append)
        self.assertIs(logic.refresh_fn, search.refresh_index)

    def test_openers_run_outside_the_service(self):
        self.assertEqual(shell_search.launch_argv(["xdg-open", "hannah://memory"]),
                         ["systemd-run", "--user", "--collect", "--quiet", "--slice=app.slice",
                          "--property=ExitType=cgroup", "--", "xdg-open", "hannah://memory"])
        self.assertNotIn("--scope", shell_search.LAUNCH_PREFIX)   # a scope would still inherit the seccomp filter
        with mock.patch.object(shell_search.shutil, "which", return_value="/usr/bin/systemd-run"), \
                mock.patch.object(shell_search.subprocess, "run") as run, \
                mock.patch.object(shell_search.subprocess, "Popen") as popen:
            shell_search._spawn(["gtk-launch", "budget-planner"])
        popen.assert_not_called()
        argv = run.call_args.args[0]
        self.assertEqual(argv[: len(shell_search.LAUNCH_PREFIX)], list(shell_search.LAUNCH_PREFIX))
        self.assertEqual(argv[-2:], ["gtk-launch", "budget-planner"])
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_no_systemd_run_means_nothing_is_opened(self):
        with mock.patch.object(shell_search.shutil, "which", return_value=None), \
                mock.patch.object(shell_search.subprocess, "run") as run:
            with self.assertRaises(RuntimeError):
                shell_search._spawn(["xdg-open", "hannah://memory"])
        run.assert_not_called()

    def test_real_index_end_to_end(self):
        tmp = os.path.realpath(tempfile.mkdtemp())
        try:
            home = os.path.join(tmp, "home")
            os.makedirs(os.path.join(home, "Documents"))
            with open(os.path.join(home, "Documents", "quarterly-report.txt"), "w") as handle:
                handle.write("x")
            who = search.caller()
            logic = shell_search.ShellSearch(
                search_fn=lambda text, kinds, limit: search.query(text, kinds=kinds, limit=limit, home=home, app_dirs=[]),
                launcher=self.launched.append, is_reachable=lambda path: search.reachable(path, home, who))
            ids = logic.get_initial_result_set(["quarterly"])
            path = os.path.join(home, "Documents", "quarterly-report.txt")
            self.assertEqual(ids, ["file:" + path])
            self.assertEqual(logic.get_result_metas(ids)[0]["description"], "~/Documents")
            self.assertEqual(logic.activate_result(ids[0])[0], "xdg-open")
        finally:
            shutil.rmtree(tmp)

    def test_missing_pygobject_is_a_clear_error(self):
        with mock.patch.dict(sys.modules, {"gi": None}):
            with self.assertRaises(shell_search.ShellSearchUnavailable) as caught:
                shell_search.serve()
            self.assertIn("python3-gi", str(caught.exception))
            with mock.patch("sys.stderr"):
                self.assertEqual(shell_search.main([]), 1)

    def test_interface_xml_names_the_five_methods(self):
        for method in ("GetInitialResultSet", "GetSubsearchResultSet", "GetResultMetas", "ActivateResult", "LaunchSearch"):
            self.assertIn(f'<method name="{method}">', shell_search.INTERFACE_XML)
        self.assertIn('type="aa{sv}"', shell_search.INTERFACE_XML)


class DataFilesTest(unittest.TestCase):
    def read(self, rel):
        parser = configparser.ConfigParser(interpolation=None, strict=True)
        parser.optionxform = str
        with open(os.path.join(PLATFORM, "data", rel)) as handle:
            parser.read_file(handle)
        return parser

    def test_shell_provider_ini(self):
        ini = self.read("gnome-shell/search-providers/org.hannah.OS.SearchProvider.ini")["Shell Search Provider"]
        self.assertEqual(ini["BusName"], shell_search.BUS_NAME)
        self.assertEqual(ini["ObjectPath"], shell_search.OBJECT_PATH)
        self.assertEqual(ini["Version"], "2")
        self.assertTrue(ini["DesktopId"].endswith(".desktop"))

    def test_dbus_activation_and_user_unit_agree(self):
        dbus = self.read("dbus-1/services/org.hannah.OS.SearchProvider.service")["D-BUS Service"]
        unit = self.read("systemd-user/hannah-search-provider.service")
        self.assertEqual(dbus["Name"], shell_search.BUS_NAME)
        self.assertEqual(dbus["SystemdService"], "hannah-search-provider.service")
        self.assertEqual(unit["Service"]["BusName"], shell_search.BUS_NAME)
        self.assertEqual(unit["Service"]["Type"], "dbus")
        self.assertEqual(unit["Service"]["ExecStart"], "/usr/bin/python3 -m hannah_os.shell_search")
        self.assertEqual(dbus["Exec"], unit["Service"]["ExecStart"])

    def test_unit_documents_that_openers_leave_its_sandbox(self):
        with open(os.path.join(PLATFORM, "data", "systemd-user", "hannah-search-provider.service")) as handle:
            text = handle.read()
        self.assertIn("systemd-run --user", text)
        self.assertIn("RestrictAddressFamilies=AF_UNIX", text)


if __name__ == "__main__":
    unittest.main()
