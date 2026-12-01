"""The Intelligence Service process: one per signed-in user.

Listens on api.intelligence_socket() (mode 0600, directory 0700) and answers
exactly api.INTELLIGENCE_METHODS. Only the user who owns the service may call
it; the kernel says who's calling (rpc.PeerCredentials), and any other uid is
refused even if the socket's permissions were loosened.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Dict, Optional

from .. import api, rpc, service
from ..memory import KINDS, Memory, SecretRejected
from ..memory_sync import SyncError
from . import config as configuration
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
        steps = p.get("steps")
        return intelligence.approve(_string(p, "plan_id"), _string(p, "plan_hash"), steps)

    def ask(p):
        notify = p.get("notify", False)
        if not isinstance(notify, bool):
            raise rpc.RpcError("bad-request", "notify must be true or false.")
        return intelligence.ask(_string(p, "text"), p.get("workspace") or "default", _string(p, "cwd", required=False),
                                agent=_string(p, "agent", required=False), workflow=_string(p, "workflow", required=False),
                                notify=notify)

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
        "intelligence.run_scheduled": lambda p: intelligence.run_scheduled(_string(p, "name")),
        "intelligence.transcribe": voice(lambda p: intelligence.voice.transcribe(
            _string(p, "path", required=False), _string(p, "audio", required=False), _string(p, "language", required=False))),
        "intelligence.speak": voice(lambda p: intelligence.voice.speak(_string(p, "text"), _string(p, "output", required=False))),
        "memory.sync": sync,
        "intelligence.approve": approve,
        "intelligence.cancel": lambda p: intelligence.cancel(_string(p, "plan_id")),
        "intelligence.plans": lambda p: {"plans": intelligence.plans(int(p.get("limit") or 20))},
        "system.summary": lambda p: intelligence.read("system.summary"),
        "devices.list": lambda p: intelligence.read("devices.list"),
        "apps.list": lambda p: intelligence.apps(),
        "memory.list": lambda p: {"memories": need_memory().list(p.get("workspace") or "default", p.get("kind"), int(p.get("limit") or 200))},
        "memory.remember": remember,
        "memory.forget": forget,
        "memory.export": lambda p: need_memory().export(),
        "models.recommend": lambda p: intelligence.models_recommend(p.get("preferences") if isinstance(p.get("preferences"), dict) else None),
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
