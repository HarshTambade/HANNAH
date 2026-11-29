"""What a planner hands back before the pipeline checks it against the broker."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional

from ..plan import Step

ROBOTS_LINK = "hannah://robots"


@dataclass
class Draft:
    understood: str
    capabilities: List[str] = field(default_factory=list)
    steps: List[Step] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    answer: Optional[str] = None       # a plain-words answer from what was inspected
    matched: bool = True               # False when no rule recognised the request


class Probe:
    """Runs READ actions while planning (spec step 3) and records each in the plan's `inspected` list."""

    def __init__(self, run_read: Callable[[str, dict], dict], catalog):
        self._run = run_read
        self.catalog = catalog
        self.inspected: List[dict] = []

    def has(self, action: str) -> bool:
        return action in self.catalog

    def read(self, action: str, params: Optional[dict] = None, why: str = "") -> Any:
        """The action's result, or None when it couldn't be read (the reason is in `inspected`)."""
        params = params or {}
        entry = self.catalog.get(action)
        record = {"action": action, "params": params, "why": why}
        if getattr(self.catalog, "source", "broker") != "broker":
            record["error"] = {"code": "unavailable", "message": f"The HANNAH OS broker isn't reachable, so {action} couldn't be read."}
        elif entry is None:
            record["error"] = {"code": "unknown-action", "message": f"This computer's broker has no {action} action."}
        elif not entry.is_read:
            record["error"] = {"code": "refused", "message": f"{action} isn't a read action, so it isn't run while planning."}
        else:
            errors = entry.check(params)
            if errors:
                record["error"] = {"code": "invalid-params", "message": "; ".join(errors)}
            else:
                outcome = self._run(action, params)
                if outcome.get("ok"):
                    record["result"] = outcome.get("result")
                else:
                    record["error"] = outcome.get("error")
        self.inspected.append(record)
        return record.get("result")

    def failure(self, action: str) -> Optional[str]:
        for record in reversed(self.inspected):
            if record["action"] == action and record.get("error"):
                return (record["error"] or {}).get("message")
        return None
