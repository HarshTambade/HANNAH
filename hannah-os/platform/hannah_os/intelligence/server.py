"""The Intelligence Service process: one per signed-in user.

Listens on api.intelligence_socket() (mode 0600, directory 0700) and answers
exactly api.INTELLIGENCE_METHODS. Only the user who owns the service may call
it; the kernel says who's calling (rpc.PeerCredentials), and any other uid is
refused even if the socket's permissions were loosened.

The apps methods are reads through the broker (apps.info, apps.search) and
apps.plan, which only makes a plan: launching, installing, removing and
updating still need intelligence.approve with the plan's hash.

RESERVED lists methods other HANNAH OS parts implement (search, memory kinds,
the assistant pause, context). Each is a thin, schema-checked call into its
module, imported only when the method is first used, so this service starts
and answers "not-available" until that part is installed.

The global assistant pause (intelligence/pause.py) is enforced here: while it
is on, intelligence.ask, intelligence.approve, intelligence.run_scheduled and
apps.plan answer "refused" and nothing is planned or run. "Continue my X" is
answered from stored memory (intelligence/continuity.py) before any planning.
"""
from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, Optional

from .. import api, rpc, service
from ..apps import sources as app_sources
from ..schema import obj, validate
from ..memory import KINDS, Memory, SecretRejected
from ..memory_sync import SyncError
from .. import models as local_models
from . import config as configuration
from . import continuity
from . import pause as assistant_pause
from .link import BrokerLink
from .pipeline import Intelligence
from .voice import VoiceError

log = logging.getLogger("hannah_os.intelligence")


def _string(params: dict, key: str, required: bool = True, default: Optional[str] = None) -> Optional[str]:
    value = params.get(key, default)
    if value is None and not required:
        return None
    if not isinstance(value, str) or (required and not value.strip()):
        raise rpc.RpcError("bad-request", f"{key} must be a non-empty string.")
    return value


PACKAGE_SOURCES = ["apt", "deb", "snap", "flatpak"]
KIND = {"type": "string", "pattern": r"[a-z][a-z-]{0,31}"}
WORKSPACE = {"type": "string", "pattern": r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"}
SCHEMAS = {
    "apps.info": obj({"source": {"type": "string", "enum": PACKAGE_SOURCES}, "id": {"type": "string", "minLength": 2, "maxLength": 255}},
                     ("source", "id")),
    "apps.search": obj({"query": {"type": "string", "pattern": app_sources.SEARCH_QUERY},
                        "source": {"type": "string", "enum": ["apt", "snap", "flatpak"]}}, ("query",)),
    "apps.plan": obj({"op": {"type": "string", "enum": ["launch", "install", "remove", "update"]},
                      "desktop_id": {"type": "string", "maxLength": 210}, "source": {"type": "string", "enum": PACKAGE_SOURCES},
                      "id": {"type": "string", "minLength": 2, "maxLength": 255}, "workspace": WORKSPACE}, ("op",)),
    "search.query": obj({"text": {"type": "string", "minLength": 1, "maxLength": 200},
                         "kinds": {"type": "array", "items": KIND, "maxItems": 16},
                         "limit": {"type": "integer", "minimum": 1, "maximum": 200}}, ("text",)),
    "memory.update": obj({"id": {"type": "integer", "minimum": 1}, "text": {"type": "string", "minLength": 1, "maxLength": 4000},
                          "kind": KIND}, ("id",)),
    "memory.kinds": obj({}),
    "memory.set_kind_enabled": obj({"kind": KIND, "enabled": {"type": "boolean"}}, ("kind", "enabled")),
    "assistant.pause": obj({"paused": {"type": "boolean"}, "reason": {"type": "string", "maxLength": 200}}, ("paused",)),
    "assistant.status": obj({}),
    "context.status": obj({}),
    "context.set": obj({"enabled": {"type": "boolean"}, "sources": {"type": "array", "items": KIND, "maxItems": 16}}, ("enabled",)),
    "models.measure_latency": obj({"endpoint": {"type": "string", "pattern": r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:[0-9]{1,5})?(/[A-Za-z0-9._/-]*)?$", "maxLength": 200},
                                   "model": {"type": "string", "minLength": 1, "maxLength": 200}}, ("endpoint", "model")),
    "firstrun.complete": obj({}),
}
# method -> (module, function, passes the caller's uid). Memory methods call the Memory object instead.
RESERVED = {
    "search.query": ("hannah_os.search", "query", True),
    "assistant.pause": ("hannah_os.assistant", "pause", False),
    "assistant.status": ("hannah_os.assistant", "status", False),
    "context.status": ("hannah_os.context", "status", True),
    "context.set": ("hannah_os.context", "set", True),
}
RESERVED_MEMORY = {"memory.update": "update", "memory.kinds": "kinds", "memory.set_kind_enabled": "set_kind_enabled"}


def checked(method: str, params: dict) -> dict:
    errors = validate(SCHEMAS[method], params)
    if errors:
        raise rpc.RpcError("invalid-params", "; ".join(errors), {"errors": errors})
    return params


def not_available(what: str) -> rpc.RpcError:
    return rpc.RpcError("not-available", f"{what} isn't installed on this computer yet.")


def call_reserved(fn: Callable, what: str, *args, **kwargs) -> Any:
    """Call a reserved function only if it takes the arguments this service passes.

    The signatures are this service's side of the contract, called by keyword unless noted:
    hannah_os.search.query(text, kinds, limit, uid) (positional); hannah_os.assistant.pause(paused, reason=)
    and status(); hannah_os.context.status(uid=) and set(enabled, sources=, uid=); Memory.update(id, text=, kind=),
    Memory.kinds(), Memory.set_kind_enabled(kind, enabled). Optional parameters are passed only when the caller sent them. A part installed with a
    different signature answers "not-available" saying so, instead of an internal error; a TypeError
    raised inside the function is still that function's own failure."""
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        signature = None
    if signature is not None:
        try:
            signature.bind(*args, **kwargs)
        except TypeError as error:
            raise rpc.RpcError("not-available", f"{what} is installed but doesn't take the arguments HANNAH passes ({error}).")
    try:
        return fn(*args, **kwargs)
    except PermissionError as error:
        raise rpc.RpcError("not-authorized", str(error))
    except ValueError as error:
        raise rpc.RpcError("invalid-params", str(error))


def reserved_call(method: str, params: dict, uid: int, importer=importlib.import_module) -> Any:
    """One of RESERVED: import the module when first asked; "not-available" when it (or its function) isn't there."""
    module_name, function, with_uid = RESERVED[method]
    try:
        module = importer(module_name)
    except ModuleNotFoundError as error:
        if error.name and (module_name == error.name or module_name.startswith(error.name + ".")):
            raise not_available(module_name)
        raise
    fn = getattr(module, function, None)
    if not callable(fn):
        raise not_available(f"{module_name}.{function}")
    kwargs = dict(checked(method, params))
    what = f"{module_name}.{function}"
    if method == "search.query":
        return call_reserved(fn, what, kwargs["text"], kwargs.get("kinds"), kwargs.get("limit", 20), uid)
    if with_uid:
        kwargs["uid"] = uid
    return call_reserved(fn, what, **kwargs)


def firstrun_marker() -> str:
    """$XDG_STATE_HOME/hannah/firstrun.done: the desktop's start-desktop-app keeps the app's window open at login until it exists."""
    home = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(home, "hannah", "firstrun.done")


def mark_firstrun_done(path: Optional[str] = None) -> dict:
    path = path or firstrun_marker()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(f"{int(time.time())}\n")
    return {"done": True}


def not_paused() -> None:
    """Raise "refused" while the global assistant pause is on (read from disk on every call; fails closed)."""
    state = assistant_pause.status()
    if state.get("paused"):
        reason = f" ({state['reason']})" if state.get("reason") else ""
        raise rpc.RpcError("refused", f"HANNAH is paused{reason}. Resume her to plan or run anything.", {"paused": state})


def handlers(intelligence: Intelligence, memory: Optional[Memory]) -> Dict[str, Callable[[rpc.Context, dict], Any]]:
    owner = os.getuid()

    def guarded(fn):
        def handle(ctx: rpc.Context, params: dict):
            if ctx.peer.uid != owner:
                raise rpc.RpcError("not-authorized", "This Intelligence Service belongs to another user.")
            return fn(params)
        return handle

    def need_memory():
        if memory is None:
            raise rpc.RpcError("unavailable", "OS memory isn't available.")
        return memory

    def remember(p):
        kind = _string(p, "kind")
        if kind not in KINDS:
            raise rpc.RpcError("bad-request", f"kind must be one of {', '.join(KINDS)}")
        try:
            stored = need_memory().remember(_string(p, "text"), kind, p.get("workspace") or "default", source="user")
        except SecretRejected as error:
            raise rpc.RpcError("invalid-params", str(error))
        except ValueError as error:
            raise rpc.RpcError("bad-request", str(error))
        intelligence.memory_changed()
        return stored

    def forget(p):
        if not isinstance(p.get("id"), int) or isinstance(p.get("id"), bool):
            raise rpc.RpcError("bad-request", "id must be a memory's number.")
        forgotten = need_memory().forget(p["id"])
        if forgotten:
            intelligence.memory_changed()
        return {"forgotten": forgotten}

    def sync(p):
        need_memory()
        storage = intelligence.storage
        try:
            result = storage.sync()
        except SyncError as error:
            raise rpc.RpcError("failed", str(error))
        except OSError as error:
            raise rpc.RpcError("failed", f"The memory copy couldn't be written: {error.strerror or error}.")
        return {**result, "status": storage.status()}

    def approve(p):
        not_paused()
        steps = p.get("steps")
        return intelligence.approve(_string(p, "plan_id"), _string(p, "plan_hash"), steps)

    def ask(p):
        not_paused()
        notify = p.get("notify", False)
        if not isinstance(notify, bool):
            raise rpc.RpcError("bad-request", "notify must be true or false.")
        text, workspace = _string(p, "text"), p.get("workspace") or "default"
        # "Continue my X" is answered from what is stored about X, never planned or guessed.
        resumed = continuity.continue_context(memory, text, workspace)
        if resumed is not None:
            # Shaped like a plan with nothing to run, so every client shows it the way it shows a plan's report.
            digest = hashlib.sha256(json.dumps(resumed, sort_keys=True, default=str).encode()).hexdigest()
            return {"id": f"continue-{digest[:16]}", "hash": digest, "request": text, "understood": f"continue {resumed['topic']}",
                    "capabilities": [], "inspected": [], "steps": [], "source": "memory", "workspace": workspace,
                    "created": time.time(), "status": "answered", "notes": [], "report": resumed["answer"],
                    "needsApproval": False, "continuation": resumed, "answer": resumed["answer"]}
        return intelligence.ask(text, workspace, _string(p, "cwd", required=False),
                                agent=_string(p, "agent", required=False), workflow=_string(p, "workflow", required=False),
                                notify=notify)

    def package_info(p):
        params = checked("apps.info", p)
        source = "apt" if params["source"] == "deb" else params["source"]
        problem = app_sources.id_problem(source, params["id"])
        if problem:
            raise rpc.RpcError("invalid-params", problem)
        return intelligence.read("apps.info", {"source": source, "id": params["id"]})

    def search_apps(p):
        params = checked("apps.search", p)
        return intelligence.read("apps.search", params)

    def plan_app(p):
        not_paused()
        params = dict(checked("apps.plan", p))
        op, workspace = params.pop("op"), params.pop("workspace", "default")
        return intelligence.plan_app(op, params, workspace)

    def reserved(method):
        return lambda p: reserved_call(method, p, owner)

    def reserved_memory(method):
        def call(p):
            params = dict(checked(method, p))
            fn = getattr(memory, RESERVED_MEMORY[method], None) if memory is not None else None
            if not callable(fn):
                raise not_available(f"Memory.{RESERVED_MEMORY[method]}")
            answer = call_reserved(fn, f"Memory.{RESERVED_MEMORY[method]}", **params)
            if method != "memory.kinds":
                intelligence.memory_changed()
            return answer
        return call

    def measure(p):
        params = checked("models.measure_latency", p)
        return local_models.measure_latency(params["endpoint"], params["model"])

    def speak(p):
        speed = p.get("speed")
        if speed is not None and (isinstance(speed, bool) or not isinstance(speed, (int, float))):
            raise rpc.RpcError("bad-request", "speed must be a number.")
        return intelligence.voice.speak(_string(p, "text"), _string(p, "output", required=False),
                                        _string(p, "language", required=False), speed)

    def run_scheduled(p):
        not_paused()
        return intelligence.run_scheduled(_string(p, "name"))

    def memory_list(p):
        search = _string(p, "search", required=False)
        return {"memories": need_memory().list(p.get("workspace") or "default", p.get("kind"), int(p.get("limit") or 200), search)}

    def voice(fn):
        def call(p):
            try:
                return fn(p)
            except VoiceError as error:
                raise rpc.RpcError(error.code, str(error))
        return call

    table = {
        "intelligence.hello": lambda p: intelligence.hello(),
        "intelligence.ask": ask,
        "intelligence.run_scheduled": run_scheduled,
        "intelligence.transcribe": voice(lambda p: intelligence.voice.transcribe(
            _string(p, "path", required=False), _string(p, "audio", required=False), _string(p, "language", required=False))),
        "intelligence.speak": voice(speak),
        "memory.sync": sync,
        "intelligence.approve": approve,
        "intelligence.cancel": lambda p: intelligence.cancel(_string(p, "plan_id")),
        "intelligence.plans": lambda p: {"plans": intelligence.plans(int(p.get("limit") or 20))},
        "system.summary": lambda p: intelligence.read("system.summary"),
        "devices.list": lambda p: intelligence.read("devices.list"),
        "apps.list": lambda p: intelligence.apps(),
        "apps.info": package_info,
        "apps.search": search_apps,
        "apps.plan": plan_app,
        **{method: reserved(method) for method in RESERVED},
        **{method: reserved_memory(method) for method in RESERVED_MEMORY},
        "memory.list": memory_list,
        "memory.remember": remember,
        "memory.forget": forget,
        "memory.export": lambda p: need_memory().export(),
        "models.recommend": lambda p: intelligence.models_recommend(p.get("preferences") if isinstance(p.get("preferences"), dict) else None),
        "models.measure_latency": measure,
        "firstrun.complete": lambda p: mark_firstrun_done(),
    }
    if set(table) != set(api.INTELLIGENCE_METHODS):
        raise RuntimeError("The Intelligence Service must answer exactly api.INTELLIGENCE_METHODS.")
    return {name: guarded(fn) for name, fn in table.items()}


class IntelligenceService:
    def __init__(self, socket_path: Optional[str] = None, intelligence: Optional[Intelligence] = None, memory: Optional[Memory] = None):
        self.socket_path = socket_path or api.intelligence_socket()
        self.memory = memory
        self.intelligence = intelligence
        self.server: Optional[rpc.RpcServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self.memory is None:
            try:
                self.memory = Memory()
            except (OSError, Exception) as error:  # sqlite3.Error included; the service still plans without memory
                log.warning("OS memory isn't available: %s", error)
        if self.intelligence is None:
            self.intelligence = Intelligence(BrokerLink(), configuration.load(), self.memory)
        if self.memory is not None:
            self.memory.apply_retention(self.intelligence.config.get("retention"))
        directory = os.path.dirname(self.socket_path)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.chmod(directory, 0o700)
        self.server = rpc.RpcServer(self.socket_path, handlers(self.intelligence, self.memory), mode=0o600,
                                    on_error=lambda error: log.exception("handler error", exc_info=error))
        self._thread = self.server.serve_in_thread()
        log.info("listening on %s (privacy: %s)", self.socket_path, self.intelligence.privacy)

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.memory is not None:
            self.memory.close()

    def healthy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


def main() -> None:
    service.configure_logging(os.environ.get("HANNAH_OS_LOG_LEVEL", "INFO"))
    svc = IntelligenceService()
    service.run("hannah-intelligence", svc.start, svc.stop, svc.healthy)
