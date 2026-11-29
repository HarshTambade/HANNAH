"""The allowlist: every operation the broker can run, described as data.

An action is never a shell command. It is an id, a parameter schema, a risk
class and a function that turns validated parameters into argument vectors
(run with shell=False). It may also say how to read the result back, so
"done" means the system was checked, not that a command exited 0.

Catalog modules (hannah_os/catalog/*.py) define actions and register them in
REGISTRY. The broker, the Intelligence Service, the CLI and the desktop app
all read the same registry, so a model can only ever pick from it.
"""
from __future__ import annotations

import enum
import shutil
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from .schema import validate


class Risk(str, enum.Enum):
    """How much an action can change, in increasing order. Each has its own rule (policy.py)."""

    READ = "read"                        # looks only: process list, temperatures, service status
    USER = "user"                        # changes only the caller's own files and session
    PRIVILEGED = "privileged"            # changes the system: install a package, restart a service, connect Wi-Fi
    DESTRUCTIVE = "destructive"          # loses data or can't be undone: remove a user, erase a disk, factory reset
    HARDWARE = "hardware"                # drives a device: GPIO output, serial write, a CAN frame
    SAFETY_CRITICAL = "safety-critical"  # moves a robot or machine; never run by the broker

    @property
    def rank(self) -> int:
        return list(Risk).index(self)


RISK_MEANING = {
    Risk.READ: "Only reads the system's state.",
    Risk.USER: "Changes only your own files or session.",
    Risk.PRIVILEGED: "Changes the system for everyone; needs an administrator's password.",
    Risk.DESTRUCTIVE: "Can lose data or can't be undone; needs an administrator's password every time.",
    Risk.HARDWARE: "Drives a connected device; needs an administrator's password.",
    Risk.SAFETY_CRITICAL: "Moves a robot or machine; only the robot's own safety chain may do this.",
}


@dataclass
class CommandResult:
    argv: List[str]
    returncode: int
    stdout: str
    stderr: str
    duration_ms: int


@dataclass
class Verification:
    """What reading the system back after the action showed."""

    verified: bool
    detail: str
    observed: Any = None


@dataclass
class Action:
    id: str                                   # "service.restart"
    title: str                                # "Restart a system service"
    description: str
    risk: Risk
    params: dict                              # schema.py subset
    build: Callable[[dict], List[List[str]]]  # validated params -> argv lists, run in order, shell=False
    runs_as: str = "root"                     # "root" or "caller" (dropped to the caller's uid and gid)
    needs: Sequence[str] = ()                 # executables that must exist for it to be available
    parse: Optional[Callable[[dict, List[CommandResult]], Any]] = None
    verify: Optional[Callable[[dict, Any], Verification]] = None
    reversible: bool = True
    timeout: float = 60.0
    category: str = "system"
    examples: Sequence[str] = ()              # requests in plain words this action answers
    extra_check: Optional[Callable[[dict], List[str]]] = None  # semantic checks beyond the schema

    def check_params(self, params: Any) -> List[str]:
        errors = validate(self.params, params)
        if not errors and self.extra_check:
            errors = self.extra_check(params)
        return errors

    def missing(self) -> List[str]:
        return [tool for tool in self.needs if shutil.which(tool) is None]

    def describe(self) -> Dict[str, Any]:
        return {
            "id": self.id, "title": self.title, "description": self.description, "risk": self.risk.value,
            "riskMeaning": RISK_MEANING[self.risk], "params": self.params, "runsAs": self.runs_as,
            "reversible": self.reversible, "category": self.category, "examples": list(self.examples),
            "available": not self.missing(), "missing": self.missing(),
        }


class Registry:
    def __init__(self) -> None:
        self._actions: Dict[str, Action] = {}

    def register(self, action: Action) -> Action:
        if action.id in self._actions:
            raise ValueError(f"Action {action.id} is registered twice")
        if action.risk is Risk.SAFETY_CRITICAL and action.runs_as != "never":
            raise ValueError(f"{action.id}: a safety-critical action is described for the planner only; set runs_as='never'")
        self._actions[action.id] = action
        return action

    def get(self, action_id: str) -> Optional[Action]:
        return self._actions.get(action_id)

    def all(self) -> List[Action]:
        return sorted(self._actions.values(), key=lambda item: item.id)

    def describe(self) -> List[Dict[str, Any]]:
        return [action.describe() for action in self.all()]


REGISTRY = Registry()


def action(**kwargs) -> Action:
    """Define and register an action in the shared registry."""
    return REGISTRY.register(Action(**kwargs))
