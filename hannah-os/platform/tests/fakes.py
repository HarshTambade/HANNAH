"""Test doubles that speak the real protocols.

FakeBroker   implements api.BROKER_METHODS over a real Unix socket (rpc.RpcServer),
             with a small catalog of the action ids the real catalog will have,
             policy.decide for decisions, strict schema validation, and a record
             of every run. Safety-critical actions are always refused.
FakeModel    an OpenAI-compatible /v1 server on 127.0.0.1 (http.server) that
             records every request body and answers with a scripted reply.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional

from hannah_os import api, rpc
from hannah_os.actions import Action, Risk
from hannah_os.policy import decide
from hannah_os.schema import obj, validate

S = {"type": "string", "minLength": 1, "maxLength": 200}
UNIT = {"type": "string", "pattern": r"[A-Za-z0-9@_.:-]{1,120}"}
PATH = {"type": "string", "pattern": r"/[^\0]{0,4000}"}


def _a(id, risk, params=None, required=(), category=None, title=None, runs_as=None):
    return {"id": id, "title": title or id, "description": "", "risk": risk.value,
            "params": obj(params or {}, tuple(required)), "category": category or id.split(".")[0],
            "runsAs": runs_as or ("caller" if risk is Risk.USER else "never" if risk is Risk.SAFETY_CRITICAL else "root"),
            "available": True, "missing": [], "examples": [], "reversible": True}


R, U, P, D, H, X = Risk.READ, Risk.USER, Risk.PRIVILEGED, Risk.DESTRUCTIVE, Risk.HARDWARE, Risk.SAFETY_CRITICAL
# The ids the planner is tested against, described exactly as the real catalog describes them
# (schema, risk, category, title), so the fake can't drift from what the broker will answer.
_IDS = [
    "system.summary", "process.top", "service.status", "service.failed", "service.logs", "thermal.status", "network.status",
    "wifi.scan", "bluetooth.devices", "audio.status", "power.status", "users.list", "disk.usage", "devices.list", "time.status",
    "apps.list", "apps.search", "skills.list", "updates.check", "updates.status", "recovery.status",
    "process.stop", "bluetooth.connect", "bluetooth.disconnect", "audio.set_volume", "power.suspend", "files.mkdir",
    "files.move", "files.organize", "skills.install", "skills.remove",
    "process.stop_any", "service.restart", "service.start", "service.stop", "wifi.connect", "wifi.disconnect",
    "hostname.set", "power.reboot", "power.poweroff", "users.create", "apps.install", "apps.remove", "apps.update",
    "devenv.prepare", "updates.apply", "recovery.rollback", "users.delete", "recovery.factory_reset",
    "gpio.set", "serial.write", "robot.mission.start", "robot.move",
    "network.connections", "display.list", "sessions.list", "security.events", "containers.list",
    "sessions.lock", "containers.create_toolbox", "containers.start", "containers.stop",
    "network.up", "network.down", "network.set_dns", "network.set_static_ip", "network.set_dhcp", "network.hotspot",
    "sessions.terminate", "users.set_groups", "containers.remove",
    "bluetooth.power", "bluetooth.pair", "bluetooth.remove", "display.brightness",
    "timers.list", "timers.create", "timers.remove", "skills.run", "skills.update", "skills.assign", "skills.unassign",
    "skills.allow_unattended", "apps.info", "apps.launch",
]


def _from_registry(action_id: str) -> dict:
    import hannah_os.catalog  # noqa: F401  registers every action
    from hannah_os.actions import REGISTRY
    entry = REGISTRY.get(action_id).describe()
    entry.update(available=True, missing=[])  # this test machine stands in for one that has every tool
    return entry


CATALOG = [_from_registry(action_id) for action_id in _IDS]


def _as_action(entry: dict) -> Action:
    return Action(id=entry["id"], title=entry["title"], description="", risk=Risk(entry["risk"]), params=entry["params"],
                  build=lambda p: [], runs_as=entry["runsAs"])


class FakeBroker:
    def __init__(self, results: Optional[Dict[str, Any]] = None, catalog: Optional[List[dict]] = None):
        self.dir = tempfile.mkdtemp(prefix="hb", dir="/tmp")
        self.path = os.path.join(self.dir, "broker.sock")
        self.catalog = [dict(e) for e in (catalog or CATALOG)]
        self.results: Dict[str, Any] = dict(results or {})      # action -> result, or callable(params) -> result
        self.failures: Dict[str, rpc.RpcError] = {}              # action -> error to raise from broker.run
        self.verification: Dict[str, dict] = {}                 # action -> verification dict
        self.runs: List[dict] = []
        self.checks: List[dict] = []
        self.audit: List[dict] = []
        self.server = rpc.RpcServer(self.path, {
            "broker.hello": lambda ctx, p: {"protocol": api.PROTOCOL_VERSION, "version": "fake", "caller": {"uid": ctx.peer.uid}},
            "broker.catalog": lambda ctx, p: {"actions": self.catalog},
            "broker.check": self._check,
            "broker.run": self._run,
            "broker.audit": lambda ctx, p: {"records": self.audit[-int(p.get("limit") or 100):]},
            "broker.audit_verify": lambda ctx, p: {"ok": True, "checked": len(self.audit)},
        })
        self.server.serve_in_thread()

    def entry(self, action: str) -> Optional[dict]:
        return next((e for e in self.catalog if e["id"] == action), None)

    def _check(self, ctx, p):
        self.checks.append(p)
        entry = self.entry(p.get("action"))
        if entry is None:
            raise rpc.RpcError("unknown-action", f"No action {p.get('action')!r}.")
        errors = validate(entry["params"], p.get("params") or {})
        if errors:
            raise rpc.RpcError("invalid-params", "; ".join(errors), errors)
        return decide(_as_action(entry)).to_json()

    def _run(self, ctx, p):
        action, params = p.get("action"), p.get("params") or {}
        entry = self.entry(action)
        if entry is None:
            raise rpc.RpcError("unknown-action", f"No action {action!r}.")
        if validate(entry["params"], params):
            raise rpc.RpcError("invalid-params", "bad params")
        decision = decide(_as_action(entry))
        if not decision.allowed:
            self.audit.append({"seq": len(self.audit) + 1, "event": "refused", "action": action})
            raise rpc.RpcError("refused", decision.reason)
        if decision.needs_confirmation and p.get("confirmed") is not True:
            raise rpc.RpcError("needs-confirmation", "Confirm it first.")
        self.runs.append({"action": action, "params": params, "confirmed": p.get("confirmed"), "plan_hash": p.get("plan_hash"),
                          "request_id": p.get("request_id"), "uid": ctx.peer.uid})
        self.audit.append({"seq": len(self.audit) + 1, "event": "run", "action": action, "outcome": "ok"})
        if action in self.failures:
            raise self.failures[action]
        result = self.results.get(action, {"ok": True})
        if callable(result):
            result = result(params)
        out = {"result": result}
        if entry["risk"] != "read":
            out["verification"] = self.verification.get(action, {"verified": True, "detail": f"{action} checked"})
        return out

    def ran(self) -> List[str]:
        return [run["action"] for run in self.runs]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.dir, ignore_errors=True)


class FakeModel:
    """An OpenAI-compatible server. `reply` is a dict (the assistant message) or callable(body) -> message dict."""

    def __init__(self, reply: Any = None, status: int = 200):
        self.requests: List[dict] = []
        self.raw: List[bytes] = []
        self.reply = reply
        self.status = status
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                owner.raw.append(self.path.encode() + b"\n" + str(self.headers).encode())
                if self.path.endswith("/models"):
                    self._send(200, {"data": [{"id": "fake-model"}]})
                else:
                    self._send(404, {})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                owner.raw.append(self.path.encode() + b"\n" + str(self.headers).encode() + b"\n" + raw)
                body = json.loads(raw or b"{}")
                body["_headers"] = {k.lower(): v for k, v in self.headers.items()}
                owner.requests.append(body)
                if owner.status != 200:
                    return self._send(owner.status, {"error": {"message": "nope"}})
                message = owner.reply(body) if callable(owner.reply) else owner.reply
                if isinstance(message, str):
                    message = {"role": "assistant", "content": message}
                self._send(200, {"id": "x", "object": "chat.completion", "choices": [{"index": 0, "message": message, "finish_reason": "stop"}]})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def plan(self, plan: dict) -> None:
        self.reply = {"role": "assistant", "content": json.dumps(plan)}

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


DESKTOP_FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "desktop-entries")


def desktop_fixture_dirs() -> List[str]:
    """The XDG data directories of tests/fixtures/desktop-entries, in the spec's search order."""
    return [os.path.join(DESKTOP_FIXTURES, "home", ".local", "share"), os.path.join(DESKTOP_FIXTURES, "usr", "share"),
            os.path.join(DESKTOP_FIXTURES, "flatpak", "exports", "share")]


def FakeLauncher(tmp: str, home: str, code: Optional[int] = 0, stderr: str = ""):
    """The real apps/launch.py Launcher over the fixture desktop entries, with a spawn that only records."""
    from hannah_os.apps.launch import Launcher
    spawned: List[dict] = []

    def spawn(argv, env, wait):
        spawned.append({"argv": list(argv), "env": dict(env), "wait": wait})
        return code, stderr

    launcher = Launcher(audit_path=os.path.join(tmp, "state", "audit", "session-actions.jsonl"), spawn=spawn,
                        which=lambda tool: None, dirs=desktop_fixture_dirs(), home=home,
                        environment={"HOME": home, "WAYLAND_DISPLAY": "wayland-0"}, wait=0.01)
    launcher.spawned = spawned
    return launcher


class Env:
    """A temporary HOME, state and config, plus a fake broker, and an Intelligence wired to them."""

    def __init__(self, results=None, config=None):
        from hannah_os.intelligence.link import BrokerLink
        from hannah_os.intelligence.pipeline import Intelligence
        from hannah_os.intelligence.redact import Redactor
        from hannah_os.memory import Memory
        self.tmp = tempfile.mkdtemp(prefix="hos")
        self.home = os.path.join(self.tmp, "home", "alice")
        os.makedirs(self.home)
        self.broker = FakeBroker(results)
        self.memory = Memory(os.path.join(self.tmp, "mem.sqlite"))
        self.config = {"privacy": "local", "local": {}, "private": {}, "cloud": {}, "timeout": 5, "retention": {"activity": 30}, "memoryContext": True}
        self.config.update(config or {})
        self.redactor = Redactor(usernames=["alice"], hostnames=["alice-laptop"], homes=[self.home], serials=["PF2XK9ZQ"])
        from hannah_os.notify import RecordingNotifier
        self.notifier = RecordingNotifier(self.redactor)  # never pops a real notification from a test
        self.launcher = FakeLauncher(self.tmp, self.home)   # never opens a real app from a test
        self.intelligence = Intelligence(BrokerLink(self.broker.path), self.config, self.memory, self.redactor,
                                         history_path=os.path.join(self.tmp, "state", "plans.json"), home=self.home,
                                         notifier=self.notifier, launcher=self.launcher)

    def close(self):
        self.broker.close()
        self.memory.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
