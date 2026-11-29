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
CATALOG = [
    _a("system.summary", R), _a("process.top", R, {"sort": {"type": "string", "enum": ["memory", "cpu"]}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}}),
    _a("service.status", R, {"unit": UNIT}, ("unit",), "service"), _a("service.failed", R, category="service"),
    _a("service.logs", R, {"unit": UNIT, "lines": {"type": "integer", "minimum": 1, "maximum": 1000}}, ("unit",), "service"),
    _a("thermal.status", R), _a("network.status", R), _a("wifi.scan", R), _a("bluetooth.devices", R), _a("audio.status", R),
    _a("power.status", R), _a("users.list", R), _a("disk.usage", R, {"path": PATH}), _a("devices.list", R), _a("time.status", R),
    _a("apps.list", R), _a("apps.search", R, {"query": S, "source": {"type": "string", "enum": ["apt", "snap", "flatpak"]}}, ("query",)),
    _a("skills.list", R), _a("updates.check", R), _a("updates.status", R), _a("recovery.status", R),
    _a("process.stop", U, {"pid": {"type": "integer", "minimum": 1}, "force": {"type": "boolean"}}, ("pid",)),
    _a("bluetooth.connect", U, {"address": {"type": "string", "pattern": r"([0-9A-F]{2}:){5}[0-9A-F]{2}"}}, ("address",)),
    _a("bluetooth.disconnect", U, {"address": {"type": "string", "pattern": r"([0-9A-F]{2}:){5}[0-9A-F]{2}"}}, ("address",)),
    _a("audio.set_volume", U, {"percent": {"type": "integer", "minimum": 0, "maximum": 100}}, ("percent",), "audio"),
    _a("power.suspend", U, category="power"), _a("files.mkdir", U, {"path": PATH}, ("path",)),
    _a("files.move", U, {"source": PATH, "destination": PATH}, ("source", "destination")),
    _a("files.organize", U, {"directory": PATH, "by": {"type": "string", "enum": ["type", "date"]}}, ("directory",)),
    _a("skills.install", U, {"package_path": PATH}, ("package_path",)), _a("skills.remove", U, {"id": S}, ("id",)),
    _a("process.stop_any", P, {"pid": {"type": "integer", "minimum": 1}}, ("pid",), "process"),
    _a("service.restart", P, {"unit": UNIT}, ("unit",), "service", "Restart a system service"),
    _a("service.start", P, {"unit": UNIT}, ("unit",), "service"), _a("service.stop", P, {"unit": UNIT}, ("unit",), "service"),
    _a("wifi.connect", P, {"ssid": {"type": "string", "minLength": 1, "maxLength": 32}, "password": {"type": "string", "maxLength": 63}}, ("ssid",)),
    _a("wifi.disconnect", P), _a("hostname.set", P, {"name": {"type": "string", "pattern": r"[a-z0-9-]{1,63}"}}, ("name",)),
    _a("power.reboot", P), _a("power.poweroff", P),
    _a("users.create", P, {"username": {"type": "string", "pattern": r"[a-z_][a-z0-9_-]{0,31}"}, "full_name": S, "admin": {"type": "boolean"}}, ("username",)),
    _a("apps.install", P, {"source": {"type": "string", "enum": ["apt", "snap", "flatpak"]}, "id": {"type": "string", "pattern": r"[A-Za-z0-9.+_-]{1,120}"}}, ("source", "id")),
    _a("apps.remove", P, {"source": {"type": "string", "enum": ["apt", "snap", "flatpak"]}, "id": {"type": "string", "pattern": r"[A-Za-z0-9.+_-]{1,120}"}}, ("source", "id")),
    _a("apps.update", P, {"source": {"type": "string", "enum": ["apt", "snap", "flatpak"]}}),
    _a("devenv.prepare", P, {"kind": {"type": "string", "enum": ["python", "node", "rust", "cpp", "ros2", "java", "go"]}}, ("kind",), "devenv",
       "Prepare a development environment"),
    _a("updates.apply", P), _a("recovery.rollback", P),
    _a("users.delete", D, {"username": S}, ("username",), "users"), _a("recovery.factory_reset", D),
    _a("gpio.set", H, {"pin": {"type": "integer"}, "value": {"type": "integer"}}, ("pin", "value")),
    _a("serial.write", H, {"port": S, "data": S}, ("port", "data")),
    _a("robot.mission.start", X, {"robot": S, "mission": S}, (), "robot", "Start a robot mission"),
    _a("robot.move", X, {"robot": S}, (), "robot", "Move a robot"),
]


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
        self.intelligence = Intelligence(BrokerLink(self.broker.path), self.config, self.memory, self.redactor,
                                         history_path=os.path.join(self.tmp, "state", "plans.json"), home=self.home)

    def close(self):
        self.broker.close()
        self.memory.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
