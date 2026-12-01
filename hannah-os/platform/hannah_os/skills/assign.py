"""Which agents and workflows may use which skills, per user.

Stored in ~/.config/hannah/skill-assignments.json (mode 0600):

    {"version": 1, "skills": {"com.example.weather": {"agents": ["coder"], "workflows": ["morning-brief"]}}}

A request the person makes directly may use any installed skill. A request
made on behalf of an agent or a workflow may only use (skills.run) the skills
assigned to that agent or workflow; the Intelligence Service leaves any other
skill step out of the plan (pipeline.Intelligence._admit).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from typing import Dict, List, Optional

from . import SKILL_ID, config_home, skills_root

NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
KINDS = ("agents", "workflows")


class AssignError(ValueError):
    def __init__(self, message: str, reason: str = "invalid"):
        super().__init__(message)
        self.reason = reason


def path(home: Optional[str] = None) -> str:
    return os.path.join(config_home(home), "hannah", "skill-assignments.json")


def load(home: Optional[str] = None) -> Dict[str, Dict[str, List[str]]]:
    """skill id -> {"agents": [...], "workflows": [...]}; malformed entries are dropped, never trusted."""
    try:
        with open(path(home), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    skills = data.get("skills") if isinstance(data, dict) else None
    out: Dict[str, Dict[str, List[str]]] = {}
    for skill_id, entry in (skills or {}).items() if isinstance(skills, dict) else []:
        if not re.fullmatch(SKILL_ID, skill_id) or not isinstance(entry, dict):
            continue
        clean = {kind: sorted({n for n in entry.get(kind, []) if isinstance(n, str) and re.fullmatch(NAME, n)})
                 for kind in KINDS if isinstance(entry.get(kind, []), list)}
        out[skill_id] = {kind: clean.get(kind, []) for kind in KINDS}
    return out


def _save(data: Dict[str, Dict[str, List[str]]], home: Optional[str]) -> None:
    target = path(home)
    directory = os.path.dirname(target)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    kept = {k: v for k, v in sorted(data.items()) if any(v.get(kind) for kind in KINDS)}
    fd, tmp = tempfile.mkstemp(prefix=".skill-assignments.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "skills": kept}, handle, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _target(agent: Optional[str], workflow: Optional[str]) -> tuple:
    if bool(agent) == bool(workflow):
        raise AssignError("Name exactly one agent or one workflow.")
    kind, name = ("agents", agent) if agent else ("workflows", workflow)
    if not isinstance(name, str) or not re.fullmatch(NAME, name):
        raise AssignError(f"{name!r} isn't a valid {kind[:-1]} name (letters, digits, dots, dashes, underscores; 64 at most).")
    return kind, name


def assigned(skill_id: str, home: Optional[str] = None) -> Dict[str, List[str]]:
    return load(home).get(skill_id, {kind: [] for kind in KINDS})


def assign(skill_id: str, agent: Optional[str] = None, workflow: Optional[str] = None, home: Optional[str] = None) -> dict:
    if not re.fullmatch(SKILL_ID, skill_id or ""):
        raise AssignError("Not a valid skill id.")
    kind, name = _target(agent, workflow)
    skill_dir = os.path.join(skills_root(home), skill_id)
    if not os.path.isdir(skill_dir) or os.path.islink(skill_dir):
        raise AssignError(f"{skill_id} isn't installed.", "not-installed")
    data = load(home)
    entry = data.setdefault(skill_id, {k: [] for k in KINDS})
    if name not in entry[kind]:
        entry[kind] = sorted(entry[kind] + [name])
    _save(data, home)
    return {"id": skill_id, "assignments": entry}


def unassign(skill_id: str, agent: Optional[str] = None, workflow: Optional[str] = None, home: Optional[str] = None) -> dict:
    if not re.fullmatch(SKILL_ID, skill_id or ""):
        raise AssignError("Not a valid skill id.")
    kind, name = _target(agent, workflow)
    data = load(home)
    entry = data.get(skill_id, {k: [] for k in KINDS})
    if name not in entry.get(kind, []):
        raise AssignError(f"{skill_id} isn't assigned to the {kind[:-1]} {name}.", "not-assigned")
    entry[kind] = [n for n in entry[kind] if n != name]
    data[skill_id] = entry
    _save(data, home)
    return {"id": skill_id, "assignments": entry}


def forget_skill(skill_id: str, home: Optional[str] = None) -> None:
    """Drop a removed skill's assignments."""
    data = load(home)
    if skill_id in data:
        data.pop(skill_id)
        try:
            _save(data, home)
        except OSError:
            pass


def allowed(skill_id: str, agent: Optional[str] = None, workflow: Optional[str] = None, home: Optional[str] = None) -> bool:
    """May this agent or workflow use the skill? The person themselves (neither given) may use any."""
    if not agent and not workflow:
        return True
    entry = assigned(skill_id, home)
    return (bool(agent) and agent in entry["agents"]) or (bool(workflow) and workflow in entry["workflows"])


def skills_for(agent: Optional[str] = None, workflow: Optional[str] = None, home: Optional[str] = None) -> List[str]:
    return sorted(skill_id for skill_id, entry in load(home).items()
                  if (agent and agent in entry["agents"]) or (workflow and workflow in entry["workflows"]))
