"""Regressions for defects found in the services: what one local account must not be able to do to the others."""
import json
import os
import socket
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from brokerkit import Harness  # noqa: E402

from hannah_os import rpc  # noqa: E402
from hannah_os.actions import REGISTRY  # noqa: E402
from hannah_os.catalog.common import CALLER_KEY  # noqa: E402
from hannah_os.catalog.system import caller_can_reach  # noqa: E402
from hannah_os.rpc import RpcError  # noqa: E402


class DiskUsageIsNotAnExistenceOracle(unittest.TestCase):
    """disk.usage is a read anyone may run, measured by the root broker: it must not reveal paths the caller can't reach."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        os.makedirs(os.path.join(self.root, "home/alice/private"))
        open(os.path.join(self.root, "home/alice/private/secret.txt"), "w").close()
        os.chmod(os.path.join(self.root, "home/alice/private"), 0o700)
        os.symlink("/home/alice/private", os.path.join(self.root, "home/link"))
        os.environ["HANNAH_OS_SYSROOT"] = self.root
        self.me = {"uid": os.getuid(), "gid": os.getgid(), "user": "me", "home": "/home/alice", "groups": [os.getgid()]}
        self.other = {"uid": 4242, "gid": 4242, "user": "bob", "home": "/home/bob", "groups": [4242]}

    def tearDown(self):
        os.chmod(os.path.join(self.root, "home/alice/private"), 0o755)
        del os.environ["HANNAH_OS_SYSROOT"]
        self.tmp.cleanup()

    def usage(self, path, who):
        return REGISTRY.get("disk.usage").parse({"path": path, CALLER_KEY: who}, [])

    def test_another_users_private_file_is_not_measured(self):
        secret = "/home/alice/private/secret.txt"
        self.assertEqual(len(self.usage(secret, self.me)["filesystems"]), 1)
        hidden = self.usage(secret, self.other)
        self.assertEqual(hidden["filesystems"], [])
        # The same answer as for a path that doesn't exist, so nothing is learned.
        self.assertEqual(hidden["reason"].split(" ", 1)[1], self.usage("/home/alice/private/nope", self.other)["reason"].split(" ", 1)[1])

    def test_links_and_dotdot_are_followed_with_the_callers_permissions(self):
        self.assertFalse(caller_can_reach("/home/link/secret.txt", self.other, self.root))
        self.assertFalse(caller_can_reach("/home/alice/../alice/private/secret.txt", self.other, self.root))
        self.assertTrue(caller_can_reach("/home/link/secret.txt", self.me, self.root))
        self.assertTrue(caller_can_reach("/home/alice", self.other, self.root))
        self.assertTrue(caller_can_reach("/home/alice/private/secret.txt", {**self.other, "uid": 0}, self.root))


class ConnectionsPerAccountAreLimited(unittest.TestCase):
    def test_one_account_cannot_hold_every_thread(self):
        with Harness() as h:
            h.server.max_connections_per_uid = 3
            held = []
            try:
                for _ in range(3):
                    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    sock.connect(h.socket)
                    sock.sendall(b'{"id":1,"method":"broker.hello"}\n')
                    self.assertIn(b'"result"', sock.makefile("rb").readline())
                    held.append(sock)
                with self.assertRaises(RpcError) as refused:
                    rpc.call(h.socket, "broker.hello", timeout=10)
                self.assertEqual(refused.exception.code, "busy")
            finally:
                for sock in held:
                    sock.close()
            # Closed connections are given back.
            for _ in range(20):
                try:
                    self.assertEqual(rpc.call(h.socket, "broker.hello", timeout=10)["protocol"], 1)
                    break
                except RpcError:
                    import time
                    time.sleep(0.05)
            else:
                self.fail("connections were never released")


class RejectedParamsDoNotBloatTheAuditLog(unittest.TestCase):
    def test_a_huge_invalid_request_is_audited_by_size(self):
        with Harness() as h:
            junk = {"x" * 10: "y" * 900_000}
            with self.assertRaises(RpcError) as denied:
                h.run("service.status", junk)
            self.assertEqual(denied.exception.code, "invalid-params")
            self.assertLess(os.path.getsize(h.audit_path), 20_000)
            record = json.loads(h.audit_text().splitlines()[-1])
            self.assertIn("[omitted]", record["params"])
            self.assertTrue(h.audit.verify()["ok"])
            # A valid request's params are still recorded in full.
            h.run("service.status", {"unit": "ssh.service"})
            self.assertEqual(json.loads(h.audit_text().splitlines()[-1])["params"], {"unit": "ssh.service"})


if __name__ == "__main__":
    unittest.main()
