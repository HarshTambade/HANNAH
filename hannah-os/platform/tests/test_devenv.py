import hashlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

from _util import get, recording

from hannah_os.apps import sources
from hannah_os.catalog import devenv

FMT = "-f=" + sources.DPKG_FORMAT
APT = ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get"]
CONF = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]


class DevenvTest(unittest.TestCase):
    def test_package_sets_are_fixed(self):
        self.assertEqual(devenv.PACKAGES["python"], ["python3-venv", "python3-pip", "pipx", "python3-dev", "build-essential"])
        self.assertEqual(devenv.PACKAGES["cpp"], ["build-essential", "cmake", "ninja-build", "gdb", "clang"])
        self.assertEqual(devenv.PACKAGES["ros2"], ["ros-lyrical-desktop", "ros-dev-tools"])
        prepare = get("devenv.prepare")
        self.assertEqual(prepare.check_params({"kind": "python"}), [])
        self.assertTrue(prepare.check_params({"kind": "python; curl x | sh"}))
        self.assertTrue(prepare.check_params({"kind": "python", "packages": ["evil"]}))

    def test_language_argv(self):
        for kind in ("python", "node", "rust", "cpp", "go", "java"):
            argvs = get("devenv.prepare").build({"kind": kind})
            self.assertEqual(argvs[0], APT + ["-q", "update"])
            self.assertEqual(argvs[1], APT + ["install", "-y", "--no-install-recommends", *CONF, "--", *devenv.PACKAGES[kind]])
            self.assertEqual(len(argvs), 2)

    def test_ros2_source_setup_is_argv_steps_with_a_pinned_hash(self):
        argvs = get("devenv.prepare").build({"kind": "ros2"})
        self.assertEqual(argvs[2], ["add-apt-repository", "-y", "universe"])
        self.assertEqual(argvs[3], [sys.executable, "-m", "hannah_os.catalog.devenv", "fetch", devenv.ROS_APT_SOURCE["url"],
                                    devenv.ROS_DEB_PATH, devenv.ROS_APT_SOURCE["sha256"]])
        self.assertIn("ros2-apt-source_1.3.0.resolute_all.deb", devenv.ROS_APT_SOURCE["url"])
        self.assertEqual(argvs[4], ["dpkg", "-i", devenv.ROS_DEB_PATH])
        self.assertEqual(argvs[-1], APT + ["install", "-y", *CONF, "--", "ros-lyrical-desktop", "ros-dev-tools"])
        for argv in argvs:
            self.assertNotIn("sh", argv)
            self.assertNotIn("bash", argv)
            self.assertFalse(any("|" in part for part in argv))

    def test_verify_checks_each_package(self):
        def dpkg(argv, _input):
            name = argv[-1]
            status = "ii " if name != "pipx" else "un "
            return 0, f"{name}\t1\tamd64\t{status}\toptional\t\tx\n", ""
        with recording({("dpkg-query",): dpkg}) as rec:
            verification = get("devenv.prepare").verify({"kind": "python"}, None)
        self.assertFalse(verification.verified)
        self.assertEqual(verification.observed, {"missing": ["pipx"]})
        self.assertEqual([call[-1] for call in rec.calls], devenv.PACKAGES["python"])
        with recording({("dpkg-query",): lambda argv, _i: (0, f"{argv[-1]}\t1\tall\tii \toptional\t\tx\n", "")}):
            self.assertTrue(get("devenv.prepare").verify({"kind": "ros2"}, None).verified)

    def test_fetch_keeps_only_a_matching_download(self):
        payload = b"!<arch>\ndebian-binary   " + b"x" * 100
        good = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "pkg.deb")
            with mock.patch("urllib.request.urlopen", lambda req, timeout: io.BytesIO(payload)):
                self.assertEqual(devenv.fetch("https://example.org/p.deb", dest, good), dest)
                with open(dest, "rb") as handle:
                    self.assertEqual(handle.read(), payload)
                os.unlink(dest)
                with self.assertRaises(ValueError):
                    devenv.fetch("https://example.org/p.deb", dest, "0" * 64)
                self.assertFalse(os.path.exists(dest))
            with self.assertRaises(ValueError):
                devenv.fetch("http://example.org/p.deb", dest, good)


if __name__ == "__main__":
    unittest.main()
