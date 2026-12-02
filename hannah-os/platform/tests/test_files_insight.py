"""files_insight.py: duplicate groups and project markers, read-only, over temporary trees."""
import os
import shutil
import tempfile
import unittest

from hannah_os import files_insight


def write(path, data=b""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data if isinstance(data, bytes) else data.encode())


def snapshot(root):
    out = {}
    for folder, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(folder, name)
            with open(path, "rb") as handle:
                out[path] = handle.read()
    return out


class DuplicatesTest(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        big = os.urandom(200 * 1024)
        write(os.path.join(self.root, "a/photo.jpg"), big)
        write(os.path.join(self.root, "b/photo copy.jpg"), big)
        write(os.path.join(self.root, "c/photo-again.jpg"), big)
        # same size and same first 64 KiB, different end: not a duplicate
        write(os.path.join(self.root, "a/near.bin"), big[:-1] + bytes([big[-1] ^ 1]))
        write(os.path.join(self.root, "a/notes.txt"), "hello")
        write(os.path.join(self.root, "b/notes-copy.txt"), "hello")
        write(os.path.join(self.root, "b/other.txt"), "world")   # same size as notes, different content
        write(os.path.join(self.root, "a/empty1"), b"")
        write(os.path.join(self.root, "b/empty2"), b"")
        write(os.path.join(self.root, "a/node_modules/dep/notes.txt"), "hello")
        os.symlink(os.path.join(self.root, "a/notes.txt"), os.path.join(self.root, "b/notes-link.txt"))

    def tearDown(self):
        shutil.rmtree(self.root)

    def test_groups_by_content(self):
        before = snapshot(self.root)
        result = files_insight.find_duplicates([self.root])
        groups = [[os.path.relpath(path, self.root) for path in group["paths"]] for group in result["groups"]]
        self.assertEqual(groups, [["a/photo.jpg", "b/photo copy.jpg", "c/photo-again.jpg"], ["a/notes.txt", "b/notes-copy.txt"]])
        self.assertEqual(result["groups"][0]["reclaimableBytes"], 2 * 200 * 1024)
        self.assertEqual(len(result["groups"][0]["sha256"]), 64)
        self.assertFalse(result["truncated"])
        self.assertIn("Nothing was deleted", result["note"])
        self.assertEqual(snapshot(self.root), before)   # read-only

    def test_empty_files_only_when_asked(self):
        result = files_insight.find_duplicates(self.root, min_size=0)
        self.assertIn(sorted([os.path.join(self.root, "a/empty1"), os.path.join(self.root, "b/empty2")]),
                      [group["paths"] for group in result["groups"]])

    def test_bounded(self):
        result = files_insight.find_duplicates([self.root], max_files=3)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["filesScanned"], 3)
        result = files_insight.find_duplicates([self.root], max_hash_bytes=1024)
        self.assertTrue(result["truncated"])
        self.assertLessEqual(result["bytesHashed"], 1024)

    def test_a_folder_given_twice_counts_once(self):
        result = files_insight.find_duplicates([self.root, os.path.join(self.root, "a")])
        self.assertEqual(len(result["groups"][1]["paths"]), 2)

    def test_unreadable_paths_are_reported_not_raised(self):
        locked = os.path.join(self.root, "locked")
        write(os.path.join(locked, "x.txt"), "hello")
        os.chmod(locked, 0)
        try:
            result = files_insight.find_duplicates([self.root, os.path.join(self.root, "missing")])
        finally:
            os.chmod(locked, 0o700)
        reported = {item["path"] for item in result["skipped"]}
        self.assertIn(os.path.join(self.root, "missing"), reported)
        if os.getuid() != 0:
            self.assertIn(locked, reported)


class ProjectsTest(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp())
        write(os.path.join(self.home, "code/site/package.json"), '{"name": "my-site", "version": "1.0.0"}')
        os.makedirs(os.path.join(self.home, "code/site/.git"))
        write(os.path.join(self.home, "code/site/packages/ui/package.json"), "not json")
        write(os.path.join(self.home, "code/tool/pyproject.toml"), '[project]\nname = "tool-x"\n')
        write(os.path.join(self.home, "code/engine/Cargo.toml"), '[package]\nname = "engine"\n')
        write(os.path.join(self.home, "code/svc/go.mod"), "module example.org/svc\n\ngo 1.22\n")
        write(os.path.join(self.home, "code/site/node_modules/dep/package.json"), '{"name": "dep"}')
        write(os.path.join(self.home, ".config/thing/package.json"), '{"name": "hidden"}')
        write(os.path.join(self.home, "Documents/readme.txt"), "no marker")
        os.symlink(os.path.join(self.home, "code"), os.path.join(self.home, "code-link"))

    def tearDown(self):
        shutil.rmtree(self.home)

    def test_markers_and_names(self):
        before = snapshot(self.home)
        result = files_insight.detect_projects(self.home)
        found = {os.path.relpath(item["path"], self.home): item for item in result["projects"]}
        self.assertEqual(sorted(found), ["code/engine", "code/site", "code/site/packages/ui", "code/svc", "code/tool"])
        self.assertEqual(found["code/site"]["name"], "my-site")
        self.assertEqual(found["code/site"]["types"], ["git", "node"])
        self.assertEqual(found["code/site"]["markers"], [".git", "package.json"])
        self.assertEqual(found["code/site/packages/ui"]["name"], "ui")   # manifest didn't parse: folder name
        self.assertEqual(found["code/tool"]["name"], "tool-x")
        self.assertEqual(found["code/engine"]["types"], ["rust"])
        self.assertEqual(found["code/svc"]["name"], "example.org/svc")
        self.assertFalse(result["truncated"])
        self.assertEqual(snapshot(self.home), before)

    def test_limits(self):
        self.assertEqual(files_insight.detect_projects(self.home, max_depth=1)["projects"], [])
        limited = files_insight.detect_projects(self.home, limit=2)
        self.assertEqual(len(limited["projects"]), 2)
        self.assertTrue(limited["truncated"])


if __name__ == "__main__":
    unittest.main()
