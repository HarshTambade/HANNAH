import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from hannah_os import rpc
from hannah_os.crypto import ed25519, public_key_pem
from hannah_os.skills import package, sandbox
from hannah_os.skills.__main__ import run_skill
from hannah_os.skills.proxy import SkillProxy

MANIFEST = {"id": "com.example.weather", "version": "1.2.0", "entry": "main.py"}
NONE = {"network": False, "read_home": False, "write_workspace": False, "devices": [], "actions": []}


def pairs(argv, flag):
    return [tuple(argv[i + 1:i + 3]) for i, item in enumerate(argv) if item == flag]



def _bwrap_works() -> bool:
    """bubblewrap exists and may make a sandbox here (Ubuntu's AppArmor can forbid unprivileged user namespaces)."""
    import subprocess
    if os.uname().sysname != "Linux" or not shutil.which("bwrap"):
        return False
    try:
        return subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-all", "true"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


BWRAP_WORKS = _bwrap_works()

class ArgvTest(unittest.TestCase):
    def build(self, permissions=None, **kw):
        return sandbox.build_argv(MANIFEST, "/home/u/.local/share/hannah/skills/com.example.weather/1.2.0",
                                  "/home/u/.local/share/hannah/skill-workspaces/com.example.weather", "/run/user/1000/hannah/skills/x",
                                  "/home/u", {**NONE, **(permissions or {})}, "/usr/bin/bwrap", **kw)

    def test_minimal_sandbox(self):
        argv = self.build(args=["--city", "Pune"])
        self.assertEqual(argv[:2], ["/usr/bin/bwrap", "--unshare-all"])
        self.assertNotIn("--share-net", argv)
        for flag in ("--die-with-parent", "--new-session", "--clearenv"):
            self.assertIn(flag, argv)
        self.assertIn(("/usr", "/usr"), pairs(argv, "--ro-bind"))
        self.assertIn(("/home/u/.local/share/hannah/skills/com.example.weather/1.2.0", "/skill"), pairs(argv, "--ro-bind"))
        self.assertIn(("/home/u/.local/share/hannah/skill-workspaces/com.example.weather", "/workspace"), pairs(argv, "--ro-bind"))
        self.assertIn(("/run/user/1000/hannah/skills/x", "/run/hannah-skill"), pairs(argv, "--bind"))
        self.assertNotIn(("/home/u", "/home/u"), pairs(argv, "--ro-bind"))
        self.assertFalse(any(src.startswith("/home") and dst.startswith("/home") for src, dst in pairs(argv, "--bind") + pairs(argv, "--ro-bind")))
        self.assertNotIn("/etc/resolv.conf", argv)
        self.assertNotIn("--dev-bind", argv)
        self.assertIn(("HANNAH_OS_BROKER_SOCKET", "/run/hannah-skill/broker.sock"), pairs(argv, "--setenv"))
        self.assertIn(("HOME", "/workspace"), pairs(argv, "--setenv"))
        tail = argv[argv.index("--") + 1:]
        self.assertEqual(tail, ["/usr/bin/python3", "-I", "-B", "/skill/payload/main.py", "--city", "Pune"])

    def test_granted_permissions(self):
        exists = lambda path: path in {"/home/u/.ssh", "/home/u/.gnupg", "/usr/lib64", "/home/u/.local/share/hannah",
                                       "/home/u/.local/state/hannah"}
        argv = self.build({"network": True, "read_home": True, "write_workspace": True}, exists=exists)
        self.assertIn("--share-net", argv)
        self.assertIn(("/etc/resolv.conf", "/etc/resolv.conf"), pairs(argv, "--ro-bind-try"))
        self.assertIn(("/etc/ssl", "/etc/ssl"), pairs(argv, "--ro-bind-try"))
        self.assertIn(("/home/u", "/home/u"), pairs(argv, "--ro-bind"))
        self.assertNotIn(("/home/u", "/home/u"), pairs(argv, "--bind"))          # home is never writable
        hidden = [argv[i + 1] for i, item in enumerate(argv) if item == "--tmpfs"]
        self.assertIn("/home/u/.ssh", hidden)
        self.assertIn("/home/u/.gnupg", hidden)
        # HANNAH's own data: the memory database, the memory sync passphrase, the search index, other skills.
        self.assertIn("/home/u/.local/share/hannah", hidden)
        self.assertIn("/home/u/.local/state/hannah", hidden)
        self.assertIn(("/home/u/.local/share/hannah/skill-workspaces/com.example.weather", "/workspace"), pairs(argv, "--bind"))
        self.assertIn(("usr/lib64", "/lib64"), pairs(argv, "--symlink"))
        self.assertLess(argv.index("/home/u/.ssh"), argv.index("--"))

    def test_devices(self):
        with tempfile.TemporaryDirectory() as dev:
            for name in ("ttyUSB0", "ttyACM1", "i2c-1", "video0", "sda"):
                open(os.path.join(dev, name), "w").close()
            os.makedirs(os.path.join(dev, "bus", "usb"))
            self.assertEqual(sandbox.device_nodes("serial", dev), [f"{dev}/ttyUSB0", f"{dev}/ttyACM1"])
            argv = self.build({"devices": ["serial", "usb"]}, dev_root=dev)
            self.assertEqual(pairs(argv, "--dev-bind"), [(f"{dev}/ttyUSB0", "/dev/ttyUSB0"), (f"{dev}/ttyACM1", "/dev/ttyACM1"),
                                                         (f"{dev}/bus/usb", "/dev/bus/usb")])
            self.assertNotIn(f"{dev}/sda", argv)

    def test_executable_entry(self):
        argv = sandbox.build_argv({**MANIFEST, "entry": "bin/run"}, "/s", "/w", "/p", "/home/u", NONE, "bwrap")
        self.assertEqual(argv[argv.index("--") + 1:], ["/skill/payload/bin/run"])


class FakeBroker:
    def __init__(self, path):
        self.calls = []

        def record(method, answer):
            def handler(ctx, params):
                self.calls.append((method, params))
                if callable(answer):
                    return answer(params)
                return answer
            return handler

        def run(params):
            if params.get("action") == "apps.list":
                raise rpc.RpcError("needs-confirmation", "Confirm it first.")
            return {"status": "done", "action": params["action"]}

        catalog = [{"id": "system.summary"}, {"id": "apps.list"}, {"id": "apps.remove"}, {"id": "recovery.factory_reset"}]
        self.server = rpc.RpcServer(path, {"broker.hello": record("broker.hello", {"protocol": 1}),
                                           "broker.catalog": record("broker.catalog", catalog),
                                           "broker.check": record("broker.check", {"allowed": True}),
                                           "broker.run": record("broker.run", run),
                                           "broker.audit": record("broker.audit", [{"seq": 1}])})
        self.server.serve_in_thread()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ProxyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.broker = FakeBroker(os.path.join(self.tmp.name, "b.sock"))
        self.proxy = SkillProxy(os.path.join(self.tmp.name, "p.sock"), ["system.summary", "apps.list"], "com.example.weather",
                                upstream=os.path.join(self.tmp.name, "b.sock")).start()

    def tearDown(self):
        self.proxy.stop()
        self.broker.close()
        self.tmp.cleanup()

    def call(self, method, params=None):
        return rpc.call(self.proxy.path, method, params or {})

    def test_declared_actions_are_forwarded(self):
        self.assertEqual(self.call("broker.hello"), {"protocol": 1})
        self.assertEqual(self.call("broker.run", {"action": "system.summary", "params": {}}), {"status": "done", "action": "system.summary"})
        # the skill can't confirm for itself, so the proxy always says confirmed: false (test_skill_unattended.py)
        self.assertEqual(self.broker.calls[-1], ("broker.run", {"action": "system.summary", "params": {}, "confirmed": False}))
        self.assertEqual(self.call("broker.check", {"action": "apps.list", "params": {}}), {"allowed": True})
        self.assertEqual(os.stat(self.proxy.path).st_mode & 0o777, 0o600)

    def test_catalog_is_filtered(self):
        self.assertEqual(self.call("broker.catalog"), [{"id": "system.summary"}, {"id": "apps.list"}])

    def test_undeclared_actions_never_reach_the_broker(self):
        before = len(self.broker.calls)
        for method, params in (("broker.run", {"action": "apps.remove", "params": {"source": "apt", "id": "vlc"}}),
                               ("broker.run", {"action": "recovery.factory_reset", "params": {"confirm_text": "erase everything"}}),
                               ("broker.check", {"action": "apps.remove"}), ("broker.run", {}), ("broker.run", {"action": ["system.summary"]})):
            with self.assertRaises(rpc.RpcError) as caught:
                self.call(method, params)
            self.assertEqual(caught.exception.code, "not-authorized")
        for method in ("broker.audit", "broker.audit_verify", "intelligence.ask", "anything"):
            with self.assertRaises(rpc.RpcError) as caught:
                self.call(method)
            self.assertEqual(caught.exception.code, "unknown-method")
        self.assertEqual(len(self.broker.calls), before)
        self.assertEqual(len(self.proxy.denied), 5)

    def test_broker_errors_pass_through_and_absence_is_reported(self):
        with self.assertRaises(rpc.RpcError) as caught:
            self.call("broker.run", {"action": "apps.list", "params": {}})
        self.assertEqual(caught.exception.code, "needs-confirmation")
        self.broker.close()
        with self.assertRaises(rpc.RpcError) as caught:
            self.call("broker.hello")
        self.assertEqual(caught.exception.code, "unavailable")
        self.broker = FakeBroker(os.path.join(self.tmp.name, "b2.sock"))

    def test_other_users_are_refused(self):
        self.proxy.uid = os.getuid() + 1
        with self.assertRaises(rpc.RpcError) as caught:
            self.call("broker.hello")
        self.assertEqual(caught.exception.code, "not-authorized")


class RunSkillTest(unittest.TestCase):
    SECRET = bytes(range(32))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.home = os.path.join(self.tmp.name, "h")
        os.makedirs(os.path.join(self.home, ".config", "hannah"))
        public = ed25519.public_key(self.SECRET)
        with open(os.path.join(self.home, ".config/hannah/trusted-publishers.json"), "w") as handle:
            json.dump([{"name": "Example Ltd", "publicKey": public_key_pem(public)}], handle)
        man = {"schema": "hannah-skill/1", "id": "com.example.weather", "name": "Weather", "version": "1.0.0", "publisher": "Example Ltd",
               "publisherKeyId": ed25519.key_id(public), "description": "", "entry": "main.py",
               "permissions": ["actions:system.summary"]}
        code = b"import json, os, socket\ns = socket.socket(socket.AF_UNIX); s.connect(os.environ['HANNAH_OS_BROKER_SOCKET'])\n" \
               b"s.sendall(b'{\"id\":1,\"method\":\"broker.run\",\"params\":{\"action\":\"apps.remove\"}}\\n')\nprint(s.makefile().readline().strip())\n"
        path = os.path.join(self.tmp.name, "w.hskill")
        with open(path, "wb") as handle:
            handle.write(package.build_package(man, {"main.py": code}, self.SECRET))
        package.install(path, home=self.home, system_trust_dir=os.path.join(self.tmp.name, "none"))
        self.env = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": os.path.join(self.tmp.name, "rt")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_refuses_without_bwrap(self):
        ran = []
        with mock.patch("shutil.which", lambda name, *a, **k: None):
            with self.assertRaises(sandbox.SandboxUnavailable):
                run_skill("com.example.weather", home=self.home, popen=lambda *a, **k: ran.append(a))
        self.assertEqual(ran, [])

    def test_runs_under_bwrap_with_the_proxy_up(self):
        seen = {}

        def fake_run(argv, shell, check):
            seen["argv"] = argv
            proxy_dir = argv[argv.index("/run/hannah-skill") - 1]
            sock = os.path.join(proxy_dir, "broker.sock")
            seen["proxy_up"] = os.path.exists(sock)
            with self.assertRaises(rpc.RpcError) as caught:
                rpc.call(sock, "broker.run", {"action": "apps.remove"})
            seen["denied"] = caught.exception.code
            return subprocess.CompletedProcess(argv, 7)

        code = run_skill("com.example.weather", home=self.home, bwrap="/usr/bin/bwrap", upstream=os.path.join(self.tmp.name, "nobroker"),
                         popen=fake_run)
        self.assertEqual(code, 7)
        self.assertEqual(seen["argv"][0], "/usr/bin/bwrap")
        self.assertTrue(seen["proxy_up"])
        self.assertEqual(seen["denied"], "not-authorized")
        self.assertEqual(os.listdir(os.path.join(self.tmp.name, "rt", "hannah", "skills")), [])   # cleaned up

    @unittest.skipUnless(BWRAP_WORKS, "needs bubblewrap on Linux, allowed to create user namespaces")
    def test_real_bwrap_blocks_undeclared_action(self):
        out = []
        code = run_skill("com.example.weather", home=self.home, upstream=os.path.join(self.tmp.name, "nobroker"),
                         popen=lambda argv, shell, check: out.append(subprocess.run(argv, capture_output=True, text=True)) or out[-1])
        self.assertEqual(code, 0, out[-1].stderr)
        self.assertEqual(json.loads(out[-1].stdout)["error"]["code"], "not-authorized")


if __name__ == "__main__":
    unittest.main()
