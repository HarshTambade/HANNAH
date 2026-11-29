"""A plan: what the Intelligence Service proposes, and what a person approves.

The approval is bound to the plan's hash. Changing any step (its action or a
parameter) after approval changes the hash, and the broker is given that hash
with every step it runs, so it lands in the audit record.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Step:
    action: str
    params: Dict[str, Any]
    why: str
    risk: str = ""                      # filled from the registry, never from the model
    decision: Optional[dict] = None      # policy.Decision.to_json() preview
    status: str = "proposed"            # proposed | skipped | running | done | failed | not-verified | refused
    result: Any = None
    verification: Optional[dict] = None
    error: Optional[dict] = None


@dataclass
class Plan:
    request: str
    understood: str                      # the request restated
    capabilities: List[str]              # categories of action needed
    inspected: List[dict]                # read-only observations made while planning: {action, result}
    steps: List[Step]
    source: str                          # "rules" or "model:<name>"
    workspace: str = "default"
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    created: float = field(default_factory=time.time)
    status: str = "proposed"            # proposed | approved | running | done | failed | cancelled
    notes: List[str] = field(default_factory=list)
    report: Optional[str] = None

    @property
    def hash(self) -> str:
        body = [{"action": s.action, "params": s.params} for s in self.steps]
        return hashlib.sha256(json.dumps({"id": self.id, "steps": body}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    @property
    def needs_approval(self) -> bool:
        return any(s.decision and s.decision.get("needsConfirmation") for s in self.steps)

    def to_json(self) -> dict:
        data = asdict(self)
        data["hash"] = self.hash
        data["needsApproval"] = self.needs_approval
        return data
