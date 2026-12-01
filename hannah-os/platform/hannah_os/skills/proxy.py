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

"confirmed" means a person said yes, so a skill can't send it for itself: the
proxy forwards broker.run with confirmed: false unless the person has allowed
this skill to make changes without asking (assign.allow_unattended, read again
on every call so a change takes effect at once). skills.allow_unattended is
never forwarded confirmed, whatever the setting, so no skill can grant itself
or another skill that permission. Privileged, destructive and hardware actions
still go to polkit; safety-critical ones are always refused by the broker.
"""
from __future__ import annotations

import os
from typing import Any, Iterable, Optional

from .. import api, rpc
from . import assign

ALLOWED_METHODS = ("broker.hello", "broker.catalog", "broker.check", "broker.run")
NEVER_UNATTENDED = frozenset({"skills.allow_unattended"})


class SkillProxy:
    def __init__(self, path: str, allowed_actions: Iterable[str], skill_id: str,
                 upstream: Optional[str] = None, timeout: float = 600.0, home: Optional[str] = None):
        self.path = path
        self.allowed = frozenset(allowed_actions)
        self.skill_id = skill_id
        self.upstream = upstream or api.broker_socket()
        self.timeout = timeout
        self.home = home
        self.uid = os.getuid()
        self.denied: list = []
        self.stripped: list = []   # actions whose confirmed: true the proxy didn't pass on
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
            if method == "broker.run":
                return self._run(params)
            result = self._forward(method, params)
            if method == "broker.catalog":
                result = self._filter_catalog(result)
            return result
        return handle

    def may_confirm(self, action_id: str) -> bool:
        """May this skill's calls count as confirmed? Only when the person allowed it, and never for the setting itself."""
        return action_id not in NEVER_UNATTENDED and assign.unattended(self.skill_id, self.home)

    def _run(self, params: dict) -> Any:
        action_id = params["action"]
        forwarded = dict(params)
        if not self.may_confirm(action_id):
            if forwarded.get("confirmed") is True:
                self.stripped.append(action_id)
            forwarded["confirmed"] = False
        try:
            return self._forward("broker.run", forwarded)
        except rpc.RpcError as error:
            if error.code != "needs-confirmation":
                raise
            data = dict(error.data) if isinstance(error.data, dict) else {}
            if action_id in NEVER_UNATTENDED:
                message = (f"The skill {self.skill_id} can't change which skills may act without asking; "
                           "only you can, by asking HANNAH directly.")
            else:
                message = (f"The skill {self.skill_id} asked to run {action_id}, which changes your files or settings, "
                           f"and skills can't confirm their own changes. To let {self.skill_id} make changes without "
                           f"asking each time, tell HANNAH “let the skill {self.skill_id} change my files without "
                           f"asking” (the skills.allow_unattended action, with id {self.skill_id} and allowed true), "
                           "and confirm it.")
                data["allowWith"] = {"action": "skills.allow_unattended", "params": {"id": self.skill_id, "allowed": True}}
            data.update(skill=self.skill_id, action=action_id, brokerMessage=error.message)
            raise rpc.RpcError("needs-confirmation", message, data) from None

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
