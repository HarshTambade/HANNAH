"""A real broker on a real Unix socket in a temp dir, with a scripted executor and authorizer.

Everything the broker does is real (validation, policy, confirmation, polkit
call, environment scrubbing, secret files, audit chain, socket permissions)
except running the commands: the FakeExecutor records each argv and answers
from a script. RealExecutor tests use broker.SubprocessExecutor directly.
"""
from __future__ import annotations

import os
import stat
import tempfile
from typing import Callable, Dict, List, Optional

import hannah_os.catalog  # noqa: F401  registers every action
from hannah_os import broker as broker_module
from hannah_os.actions import CommandResult
from hannah_os.audit import AuditLog
from hannah_os.rpc import Client


class FakeExecutor:
    def __init__(self):
        self.calls: List[dict] = []
        self.script: List[tuple] = []  # (argv prefix, handler(argv) -> (rc, stdout, stderr))

    def on(self, prefix: List[str], stdout: str = "", returncode: int = 0, stderr: str = "",
           handler: Optional[Callable[[List[str]], tuple]] = None) -> None:
        self.script.append((prefix, handler or (lambda argv: (returncode, stdout, stderr))))

    def run(self, argv, *, timeout, env, identity, cwd):
        call = {"argv": list(argv), "timeout": timeout, "env": dict(env), "identity": identity, "cwd": cwd, "secrets": {}}
        for item in argv:  # what a tool would read from a secret file, and the file's mode, while it exists
            if isinstance(item, str) and os.path.isfile(item) and "/secrets/" in item:
                call["secrets"][item] = (open(item).read(), stat.S_IMODE(os.stat(item).st_mode))
        self.calls.append(call)
        for prefix, handler in reversed(self.script):
            if list(argv[:len(prefix)]) == prefix:
                code, out, err = handler(list(argv))
                return CommandResult(argv=list(argv), returncode=code, stdout=out, stderr=err, duration_ms=1)
        return CommandResult(argv=list(argv), returncode=0, stdout="", stderr="", duration_ms=1)


class FakeAuthorizer:
    def __init__(self, grant: bool = True):
        self.grant = grant
        self.calls: List[tuple] = []

    def authorize(self, polkit_action, peer, details):
        self.calls.append((polkit_action, peer, dict(details)))
        return (True, "Authorized by the test.") if self.grant else (False, "The test said no.")


class Harness:
    """with Harness() as h: h.call("broker.run", {...})"""

    def __init__(self, executor=None, authorizer=None, admin: bool = False, home: Optional[str] = None,
                 fake_tools=("systemctl", "nmcli", "ip", "journalctl", "wpctl", "bluetoothctl", "hostnamectl",
                             "useradd", "usermod", "userdel", "gpioset", "gpioget", "kill")):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")  # short path: AF_UNIX paths are limited to ~104 bytes
        self.dir = self.tmp.name
        self.executor = executor if executor is not None else FakeExecutor()
        self.authorizer = authorizer if authorizer is not None else FakeAuthorizer()
        self.home = home or os.path.join(self.dir, "home")
        os.makedirs(self.home, exist_ok=True)
        self.admin = admin
        self.audit_path = os.path.join(self.dir, "audit", "broker.jsonl")
        self.secret_dir = os.path.join(self.dir, "secrets")
        # Stand-ins so action.missing() sees the tools; the fake executor never runs them.
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.bin)
        for tool in fake_tools:
            path = os.path.join(self.bin, tool)
            with open(path, "w") as handle:
                handle.write("#!/bin/sh\nexit 99\n")
            os.chmod(path, 0o755)
        self._old_path = os.environ.get("PATH", "")

    def accounts(self, uid, gid):
        names = ["sudo"] if self.admin else ["users"]
        return broker_module.Identity(uid=uid, gid=gid, user="tester" if uid == os.getuid() else str(uid),
                                      home=self.home, groups=[gid], group_names=names)

    def __enter__(self) -> "Harness":
        os.environ["PATH"] = self.bin + os.pathsep + self._old_path
        self.audit = AuditLog(self.audit_path)
        self.broker = broker_module.Broker(executor=self.executor, authorizer=self.authorizer, audit=self.audit,
                                           accounts=self.accounts, secret_dir=self.secret_dir)
        self.socket = os.path.join(self.dir, "broker.sock")
        self.server = broker_module.serve(self.broker, self.socket)
        self.server.serve_in_thread()
        self.client = Client(self.socket, timeout=30)
        return self

    def __exit__(self, *exc) -> None:
        self.client.close()
        self.server.shutdown()
        self.server.server_close()
        os.environ["PATH"] = self._old_path
        self.tmp.cleanup()

    def call(self, method: str, params: Optional[Dict] = None):
        return self.client.call(method, params or {})

    def run(self, action: str, params: Optional[Dict] = None, **extra):
        return self.call("broker.run", {"action": action, "params": params or {}, **extra})

    def audit_text(self) -> str:
        with open(self.audit_path) as handle:
            return handle.read()
