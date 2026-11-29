"""files.*: everything stays inside the caller's home, nothing is overwritten, and the result is checked on disk."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from brokerkit import Harness  # noqa: E402

from hannah_os import broker as broker_module  # noqa: E402
from hannah_os.actions import REGISTRY  # noqa: E402
from hannah_os.catalog.common import CALLER_KEY, resolve_in_home  # noqa: E402
from hannah_os.catalog.files import plan_organize  # noqa: E402
from hannah_os.rpc import RpcError  # noqa: E402


def touch(path, content="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(content)


class PathTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(os.path.join(self.tmp.name, "home"))
        self.outside = os.path.realpath(os.path.join(self.tmp.name, "elsewhere"))
        os.makedirs(self.home)
        os.makedirs(self.outside)
        touch(os.path.join(self.home, "Downloads", "a.pdf"))
        touch(os.path.join(self.outside, "secret.txt"))
        os.symlink(self.outside, os.path.join(self.home, "escape"))
        os.symlink(os.path.join(self.outside, "secret.txt"), os.path.join(self.home, "linked.txt"))

    def tearDown(self):
        self.tmp.cleanup()

    def params(self, **values):
        return {**values, CALLER_KEY: {"uid": os.getuid(), "gid": os.getgid(), "user": "tester", "home": self.home, "groups": []}}

    def check(self, action_id, **values):
        return REGISTRY.get(action_id).extra_check(self.params(**values))

    def test_resolve(self):
        self.assertEqual(resolve_in_home("Downloads/a.pdf", self.home)[0], os.path.join(self.home, "Downloads", "a.pdf"))
        self.assertEqual(resolve_in_home(os.path.join(self.home, "Downloads"), self.home)[0], os.path.join(self.home, "Downloads"))
        self.assertIn("'..'", resolve_in_home("Downloads/../../x", self.home)[1])
        self.assertIn("'..'", resolve_in_home("..", self.home)[1])
        self.assertIn("outside", resolve_in_home("/etc/passwd", self.home)[1])
        self.assertIn("symbolic link", resolve_in_home("escape/secret.txt", self.home)[1])
        self.assertIn("symbolic link", resolve_in_home("escape", self.home)[1])
        self.assertIsNotNone(resolve_in_home(self.home + "-evil/x", self.home)[1])  # a sibling sharing the prefix
        self.assertIsNotNone(resolve_in_home("a\0b", self.home)[1])
        self.assertIsNotNone(resolve_in_home("x", "")[1])

    def test_mkdir_checks(self):
        self.assertEqual(self.check("files.mkdir", path="Projects/new"), [])
        self.assertTrue(self.check("files.mkdir", path="escape/new"))
        self.assertTrue(self.check("files.mkdir", path="/tmp/new"))
        self.assertTrue(self.check("files.mkdir", path="Downloads/a.pdf"))  # exists and isn't a folder

    def test_move_checks(self):
        os.makedirs(os.path.join(self.home, "Documents"))
        self.assertEqual(self.check("files.move", source="Downloads/a.pdf", destination="Documents"), [])
        argv = REGISTRY.get("files.move").build(self.params(source="Downloads/a.pdf", destination="Documents"))
        self.assertEqual(argv, [["mv", "-n", "--", os.path.join(self.home, "Downloads", "a.pdf"),
                                 os.path.join(self.home, "Documents", "a.pdf")]])
        self.assertTrue(self.check("files.move", source="Downloads/a.pdf", destination="escape/a.pdf"))
        self.assertTrue(self.check("files.move", source="linked.txt", destination="mine.txt"))  # link out of home
        self.assertTrue(self.check("files.move", source="escape/secret.txt", destination="mine.txt"))
        self.assertTrue(self.check("files.move", source="nope.txt", destination="x.txt"))
        self.assertTrue(self.check("files.move", source="Downloads", destination="Downloads/sub"))  # into itself
        self.assertTrue(self.check("files.move", source="Downloads/a.pdf", destination="Missing/a.pdf"))
        touch(os.path.join(self.home, "Documents", "a.pdf"), "keep me")
        self.assertIn("never overwrites", self.check("files.move", source="Downloads/a.pdf", destination="Documents")[0])
        self.assertTrue(self.check("files.move", source=self.home, destination="Documents/home"))

    def test_organize_plan_never_overwrites(self):
        downloads = os.path.join(self.home, "Downloads")
        touch(os.path.join(downloads, "photo.JPG"))
        touch(os.path.join(downloads, "song.mp3"))
        touch(os.path.join(downloads, "notes"))
        touch(os.path.join(downloads, ".hidden.pdf"))
        touch(os.path.join(downloads, "Documents", "a.pdf"), "already there")
        os.symlink("/etc/hosts", os.path.join(downloads, "hosts.txt"))
        moves = dict(plan_organize(downloads, "type"))
        self.assertEqual(moves[os.path.join(downloads, "photo.JPG")], os.path.join(downloads, "Images", "photo.JPG"))
        self.assertEqual(moves[os.path.join(downloads, "a.pdf")], os.path.join(downloads, "Documents", "a (1).pdf"))
        self.assertEqual(moves[os.path.join(downloads, "notes")], os.path.join(downloads, "Other", "notes"))
        self.assertNotIn(os.path.join(downloads, ".hidden.pdf"), moves)
        self.assertNotIn(os.path.join(downloads, "hosts.txt"), moves)
        by_date = plan_organize(downloads, "date")
        self.assertTrue(all(len(os.path.basename(os.path.dirname(dst))) == 7 for _, dst in by_date))  # YYYY-MM
        self.assertTrue(self.check("files.organize", directory="escape"))
        self.assertTrue(self.check("files.organize", directory="Downloads/photo.JPG"))
        os.makedirs(os.path.join(self.home, "Empty"))
        self.assertIn("no files", self.check("files.organize", directory="Empty")[0])

    def test_a_name_held_by_a_link_is_left_alone(self):
        downloads = os.path.join(self.home, "Downloads")
        os.symlink(self.outside, os.path.join(downloads, "Documents"))  # would send a.pdf outside home
        self.assertEqual(plan_organize(downloads, "type"), [])


class FilesThroughTheBrokerTest(unittest.TestCase):
    """Real commands (mkdir, mv) run as this user by the broker's own executor, then checked on disk."""

    def test_organize_and_move_for_real(self):
        with Harness(executor=broker_module.SubprocessExecutor()) as h:
            downloads = os.path.join(h.home, "Downloads")
            touch(os.path.join(downloads, "report.pdf"), "new report")
            touch(os.path.join(downloads, "cat.png"))
            touch(os.path.join(downloads, "Documents", "report.pdf"), "old report")
            answer = h.run("files.organize", {"directory": "Downloads", "by": "type"}, confirmed=True)
            self.assertEqual(answer["status"], "done")
            self.assertTrue(answer["verification"]["verified"])
            self.assertEqual(answer["result"]["byFolder"], {"Documents": 1, "Images": 1})
            with open(os.path.join(downloads, "Documents", "report.pdf")) as handle:
                self.assertEqual(handle.read(), "old report")  # untouched
            with open(os.path.join(downloads, "Documents", "report (1).pdf")) as handle:
                self.assertEqual(handle.read(), "new report")
            self.assertTrue(os.path.exists(os.path.join(downloads, "Images", "cat.png")))
            moved = h.run("files.move", {"source": "Downloads/Images/cat.png", "destination": "cat.png"}, confirmed=True)
            self.assertTrue(moved["verification"]["verified"])
            self.assertTrue(os.path.exists(os.path.join(h.home, "cat.png")))
            with self.assertRaises(RpcError) as caught:
                h.run("files.move", {"source": "cat.png", "destination": "/tmp/cat.png"}, confirmed=True)
            self.assertEqual(caught.exception.code, "invalid-params")


if __name__ == "__main__":
    unittest.main()
