"""Active-app context sharing (intelligence/context.py) with a fake reader and a fake busctl.

Nothing here runs GNOME: the reader the image uses (busctl_reader, which reads
the hannah@os.hannah extension's D-Bus properties) is exercised with a fake
subprocess runner. It has not run in a real GNOME session.
"""
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from hannah_os.intelligence import context


class FakeReader:
    def __init__(self, value=None, error=None):
        self.value, self.error, self.calls = value, error, 0

    def __call__(self):
        self.calls += 1
        if self.error:
            raise self.error
        return self.value


class ContextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = os.path.join(self.tmp.name, "hannah", "context-sharing.json")

    def test_off_by_default_and_the_reader_is_never_called(self):
        reader = FakeReader({"appId": "org.gnome.Nautilus.desktop", "windowTitle": "Documents"})
        self.assertEqual(context.state_path(), self.path)
        self.assertFalse(context.sharing_enabled())
        self.assertEqual(context.context_snapshot(reader), {"shared": False})
        self.assertEqual(reader.calls, 0)

    def test_toggle_on_shares_the_focused_app_and_off_stops(self):
        reader = FakeReader({"appId": "org.gnome.Nautilus.desktop", "windowTitle": "Documents"})
        context.set_sharing(True)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(self.path)).st_mode & 0o777, 0o700)
        with open(self.path) as handle:
            self.assertEqual(json.load(handle), {"shareActiveApp": True})
        self.assertEqual(context.context_snapshot(reader),
                         {"shared": True, "appId": "org.gnome.Nautilus.desktop", "windowTitle": "Documents"})
        context.set_sharing(False)
        self.assertEqual(context.context_snapshot(reader), {"shared": False})
        self.assertEqual(reader.calls, 1)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["context-sharing.json"], "no temporary files left")

    def test_a_switch_file_readable_by_others_counts_as_off(self):
        context.set_sharing(True)
        os.chmod(self.path, 0o644)
        self.assertEqual(context.context_snapshot(FakeReader({"appId": "x"})), {"shared": False})

    def test_a_symlinked_or_garbled_switch_counts_as_off(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700)
        real = os.path.join(self.tmp.name, "elsewhere.json")
        with open(real, "w") as handle:
            json.dump({"shareActiveApp": True}, handle)
        os.chmod(real, 0o600)
        os.symlink(real, self.path)
        self.assertFalse(context.sharing_enabled())
        os.unlink(self.path)
        for body in ["not json", "[true]", '{"shareActiveApp": "yes"}']:
            with open(self.path, "w") as handle:
                handle.write(body)
            os.chmod(self.path, 0o600)
            self.assertFalse(context.sharing_enabled(), body)

    def test_reader_failures_and_empty_focus_are_reported_as_unavailable(self):
        context.set_sharing(True)
        failed = context.context_snapshot(FakeReader(error=RuntimeError("org.hannah.Shell is not running")))
        self.assertEqual(failed["shared"], True)
        self.assertFalse(failed["available"])
        self.assertIn("org.hannah.Shell is not running", failed["reason"])
        self.assertFalse(context.context_snapshot(FakeReader(None))["available"])
        self.assertFalse(context.context_snapshot(FakeReader({"appId": "", "windowTitle": ""}))["available"])

    def test_titles_are_cleaned_and_bounded(self):
        context.set_sharing(True)
        snap = context.context_snapshot(FakeReader({"appId": "a\x00b", "windowTitle": "t\n" + "x" * 500, "pid": 4}))
        self.assertEqual(snap["appId"], "a b")
        self.assertEqual(len(snap["windowTitle"]), context.MAX_FIELD)
        self.assertNotIn("\n", snap["windowTitle"])
        self.assertEqual(set(snap), {"shared", "appId", "windowTitle"}, "only the two fields leave")

    def test_busctl_reader_uses_an_argv_and_reads_both_properties(self):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            value = {"FocusedAppId": "org.gnome.Ptyxis.desktop", "FocusedWindowTitle": "~"}[argv[-1]]
            return subprocess.CompletedProcess(argv, 0, json.dumps({"type": "s", "data": value}), "")

        context.set_sharing(True)
        snap = context.context_snapshot(context.busctl_reader(run=run))
        self.assertEqual(snap, {"shared": True, "appId": "org.gnome.Ptyxis.desktop", "windowTitle": "~"})
        for argv, kw in calls:
            self.assertEqual(argv[:7], ["busctl", "--user", "--json=short", "get-property", "org.hannah.Shell",
                                        "/org/hannah/Shell", "org.hannah.Shell.Context"])
            self.assertNotIn("shell", kw)
            self.assertIn("timeout", kw)

    def test_sharing_turned_off_by_another_writer_stops_reads(self):
        # The panel and set_sharing write the same file; whoever wrote last wins, and off means no read.
        reader = FakeReader({"appId": "org.gnome.TextEditor.desktop", "windowTitle": "notes.txt"})
        context.set_sharing(True)
        context.set_sharing(False)
        self.assertEqual(context.context_snapshot(reader), {"shared": False})
        self.assertEqual(reader.calls, 0)

    def test_a_switch_file_owned_by_someone_else_counts_as_off(self):
        context.set_sharing(True)
        if not hasattr(os, "getuid"):
            self.skipTest("no getuid on this platform")
        with mock.patch.object(context.os, "getuid", return_value=os.getuid() + 1):
            self.assertFalse(context.sharing_enabled())

    def test_busctl_reader_failure_is_unavailable(self):
        def run(argv, **kw):
            return subprocess.CompletedProcess(argv, 1, "", "Failed to get property: Unknown object '/org/hannah/Shell'.")

        context.set_sharing(True)
        snap = context.context_snapshot(context.busctl_reader(run=run))
        self.assertFalse(snap["available"])
        self.assertIn("Unknown object", snap["reason"])


if __name__ == "__main__":
    unittest.main()
