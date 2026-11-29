"""The Intelligence Service's view of the broker: its catalog, checks and runs.

Risk, parameter schema and availability always come from the broker's
`broker.catalog` answer (or, when no broker is reachable, from the in-process
actions.REGISTRY, which can plan but not run). Nothing a model says about an
action's risk is ever used.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from .. import api, rpc
from ..actions import REGISTRY, Action, Registry, Risk
from ..policy import decide
from ..schema import validate

SECRET_PARAM_NAMES = ("password", "passphrase", "psk", "secret", "token", "key", "pin")


class CatalogEntry:
    def __init__(self, data: dict):
        self.data = data
        self.id: str = data["id"]
        self.title: str = data.get("title") or self.id
        self.description: str = data.get("description") or ""
        self.risk: str = data.get("risk") or "privileged"
        self.params: dict = data.get("params") or {"type": "object", "properties": {}, "additionalProperties": False}
        self.category: str = data.get("category") or self.id.split(".")[0]
        self.available: bool = data.get("available", True)
        self.missing: List[str] = list(data.get("missing") or [])
        self.examples: List[str] = list(data.get("examples") or [])

    @property
    def is_read(self) -> bool:
        return self.risk == Risk.READ.value

    @property
    def is_safety_critical(self) -> bool:
        return self.risk == Risk.SAFETY_CRITICAL.value

    def check(self, params: Any) -> List[str]:
        return validate(self.params, params)

    def secret_params(self) -> List[str]:
        props = self.params.get("properties") or {}
        return [name for name, schema in props.items()
                if isinstance(schema, dict) and (schema.get("secret") or schema.get("format") == "password"
                                                 or name.lower() in SECRET_PARAM_NAMES)]


class Catalog:
    def __init__(self, entries: List[dict], source: str):
        self.source = source  # "broker" or "registry"
        self._entries = {item["id"]: CatalogEntry(item) for item in entries if isinstance(item, dict) and item.get("id")}

    @classmethod
    def from_registry(cls, registry: Registry = REGISTRY) -> "Catalog":
        if registry is REGISTRY:
            _load_catalog_modules()
        return cls(registry.describe(), "registry")

    def get(self, action_id: str) -> Optional[CatalogEntry]:
        return self._entries.get(action_id)

    def __contains__(self, action_id: str) -> bool:
        return action_id in self._entries

    def all(self) -> List[CatalogEntry]:
        return [self._entries[key] for key in sorted(self._entries)]

    def categories(self) -> List[str]:
        return sorted({entry.category for entry in self._entries.values()})


def _load_catalog_modules() -> None:
    """Import hannah_os/catalog/*.py so REGISTRY holds the same actions the broker has (when installed)."""
    import importlib
    import pkgutil
    try:
        package = importlib.import_module("hannah_os.catalog")
    except ImportError:
        return
    for info in pkgutil.iter_modules(getattr(package, "__path__", [])):
        try:
            importlib.import_module(f"hannah_os.catalog.{info.name}")
        except Exception:  # a broken catalog module mustn't stop planning; the broker reports it
            continue


def _decision_preview(entry: CatalogEntry) -> dict:
    """policy.decide for an entry, used only when the broker can't be asked (the broker decides for real)."""
    action = Action(id=entry.id, title=entry.title, description="", risk=Risk(entry.risk), params=entry.params,
                    build=lambda p: [], runs_as="never" if entry.is_safety_critical else "root")
    out = decide(action).to_json()
    out["preview"] = True
    return out


class BrokerUnavailable(Exception):
    pass


class BrokerLink:
    """Calls to the broker as this user. A new connection per call keeps threads independent."""

    CATALOG_TTL = 60.0

    def __init__(self, path: Optional[str] = None, timeout: float = 30.0, run_timeout: float = 900.0):
        self.path = path or api.broker_socket()
        self.timeout = timeout
        self.run_timeout = run_timeout  # a privileged run waits for the polkit password prompt
        self._catalog: Optional[Catalog] = None
        self._catalog_at = 0.0

    def call(self, method: str, params: Optional[dict] = None, timeout: Optional[float] = None) -> Any:
        try:
            return rpc.call(self.path, method, params or {}, timeout=timeout or self.timeout)
        except (FileNotFoundError, ConnectionRefusedError) as error:
            raise BrokerUnavailable(f"The HANNAH OS broker isn't running ({self.path}).") from error
        except OSError as error:
            raise BrokerUnavailable(f"The HANNAH OS broker couldn't be reached: {error}") from error

    def reachable(self) -> bool:
        try:
            self.call("broker.hello", timeout=3)
            return True
        except (BrokerUnavailable, rpc.RpcError):
            return False

    def hello(self) -> dict:
        return self.call("broker.hello")

    def catalog(self, refresh: bool = False) -> Catalog:
        """The broker's catalog, cached for CATALOG_TTL seconds. The in-process fallback is never cached."""
        fresh = self._catalog is not None and time.monotonic() - self._catalog_at < self.CATALOG_TTL
        if refresh or not fresh:
            try:
                answer = self.call("broker.catalog")
            except BrokerUnavailable:
                return Catalog.from_registry()
            entries = answer.get("actions") if isinstance(answer, dict) else answer
            self._catalog, self._catalog_at = Catalog(entries or [], "broker"), time.monotonic()
        return self._catalog

    def check(self, action: str, params: dict) -> dict:
        """The broker's decision for one step. Errors come back as a refused decision with the reason."""
        try:
            answer = self.call("broker.check", {"action": action, "params": params})
        except BrokerUnavailable as error:
            entry = self.catalog().get(action)
            if entry is None:
                return {"allowed": False, "needsConfirmation": False, "polkitAction": None, "reason": str(error)}
            preview = _decision_preview(entry)
            preview["reason"] += f" (The broker couldn't be asked: {error})"
            return preview
        except rpc.RpcError as error:
            return {"allowed": False, "needsConfirmation": False, "polkitAction": None, "reason": error.message, "code": error.code}
        if isinstance(answer, dict) and isinstance(answer.get("decision"), dict):
            decision = dict(answer["decision"])
            if answer.get("errors"):
                decision["errors"] = answer["errors"]
            return decision
        return answer if isinstance(answer, dict) else {"allowed": False, "needsConfirmation": False, "polkitAction": None, "reason": "The broker gave no decision."}

    def run(self, action: str, params: dict, confirmed: bool = False, plan_hash: Optional[str] = None,
            request_id: Optional[str] = None) -> dict:
        """Run one action. Returns {ok, result, verification, error}; never raises for an action's failure."""
        message = {"action": action, "params": params, "confirmed": confirmed}
        if plan_hash:
            message["plan_hash"] = plan_hash
        if request_id:
            message["request_id"] = request_id
        try:
            answer = self.call("broker.run", message, timeout=self.run_timeout)
        except BrokerUnavailable as error:
            return {"ok": False, "result": None, "verification": None, "error": {"code": "unavailable", "message": str(error)}}
        except rpc.RpcError as error:
            return {"ok": False, "result": None, "verification": None, "error": {"code": error.code, "message": error.message, "data": error.data}}
        if isinstance(answer, dict) and ("result" in answer or "verification" in answer):
            verification = answer.get("verification")
            return {"ok": True, "result": answer.get("result"), "verification": verification,
                    "record": answer.get("audit") or answer.get("seq"), "error": None}
        return {"ok": True, "result": answer, "verification": None, "error": None}

    def audit(self, limit: int = 50, since_seq: int = 0) -> Any:
        return self.call("broker.audit", {"limit": limit, "since_seq": since_seq})

    def audit_verify(self) -> Any:
        return self.call("broker.audit_verify")
