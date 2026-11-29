"""The broker as a skill sees it: a proxy that forwards only what the skill declared.

The sandbox has no route to /run/hannah/broker.sock. Its only socket is this
proxy's, bound in at /run/hannah-skill/broker.sock. The proxy runs as the user
(outside the sandbox), accepts connections only from the same uid, and

    broker.hello      forwarded
    broker.catalog    forwarded, with every action the skill didn't declare removed
    broker.check      forwarded only when params.action is declared
    broker.run        forwarded only when params.action is declared
    anything else     refused (the audit log is the user's, not the skill's)

The broker still applies its own rules to every forwarded call: it sees the
user's uid, asks polkit for anything privileged, and audits. The proxy only
narrows what the skill may ask for; it can't widen anything.
"""
from __future__ import annotations

import os
from typing import Any, Iterable, Optional

from .. import api, rpc

ALLOWED_METHODS = ("broker.hello", "broker.catalog", "broker.check", "broker.run")


class SkillProxy:
    def __init__(self, path: str, allowed_actions: Iterable[str], skill_id: str,
                 upstream: Optional[str] = None, timeout: float = 600.0):
        self.path = path
        self.allowed = frozenset(allowed_actions)
        self.skill_id = skill_id
        self.upstream = upstream or api.broker_socket()
        self.timeout = timeout
        self.uid = os.getuid()
        self.denied: list = []
        handlers = {method: self._handler(method) for method in ALLOWED_METHODS}
        self.server = rpc.RpcServer(path, handlers, mode=0o600)

    def _forward(self, method: str, params: dict) -> Any:
        try:
            with rpc.Client(self.upstream, timeout=self.timeout) as client:
                return client.call(method, params)
        except rpc.RpcError:
            raise
        except OSError:
            raise rpc.RpcError("unavailable", "The HANNAH broker isn't reachable.") from None

    def _handler(self, method: str):
        def handle(context: rpc.Context, params: dict) -> Any:
            if context.peer.uid != self.uid:
                raise rpc.RpcError("not-authorized", "This proxy belongs to another user.")
            if method in ("broker.check", "broker.run"):
                action_id = params.get("action")
                if not isinstance(action_id, str) or action_id not in self.allowed:
                    self.denied.append((method, action_id))
                    raise rpc.RpcError("not-authorized", f"The skill {self.skill_id} didn't declare the action {action_id!r}.",
                                       {"allowed": sorted(self.allowed)})
            result = self._forward(method, params)
            if method == "broker.catalog":
                result = self._filter_catalog(result)
            return result
        return handle

    def _filter_catalog(self, result: Any) -> Any:
        def keep(items):
            return [item for item in items if isinstance(item, dict) and item.get("id") in self.allowed]
        if isinstance(result, list):
            return keep(result)
        if isinstance(result, dict) and isinstance(result.get("actions"), list):
            return {**result, "actions": keep(result["actions"])}
        return []

    def start(self) -> "SkillProxy":
        self.server.serve_in_thread()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def __enter__(self) -> "SkillProxy":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
