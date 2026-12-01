"""Which agents and workflows may use which skills, per user.

Stored in ~/.config/hannah/skill-assignments.json (mode 0600):

    {"version": 1, "skills": {"com.example.weather": {"agents": ["coder"], "workflows": ["morning-brief"]}},
     "unattended": ["com.example.weather"]}

A request the person makes directly may use any installed skill. A request
made on behalf of an agent or a workflow may only use (skills.run) the skills
assigned to that agent or workflow; the Intelligence Service leaves any other
skill step out of the plan (pipeline.Intelligence._admit).

"unattended" lists the skills the person has allowed to make changes without
asking each time (skills.allow_unattended, itself confirmed by the person).
A skill reaches the broker only through its proxy (proxy.py), and the proxy
forwards a call's "confirmed": true only for a skill listed here; for any
other skill it sends confirmed: false, so the skill can't confirm its own
changes. Administrator actions still ask polkit either way. The file is in the
person's own home, so the setting is per user; a skill's sandbox can't write it.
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


def _read(home: Optional[str]) -> dict:
    try:
        with open(path(home), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_unattended(home: Optional[str] = None) -> List[str]:
    """The skills allowed to make changes without asking; anything malformed counts as not allowed."""
    names = _read(home).get("unattended")
    if not isinstance(names, list):
        return []
    return sorted({n for n in names if isinstance(n, str) and re.fullmatch(SKILL_ID, n)})


def load(home: Optional[str] = None) -> Dict[str, Dict[str, List[str]]]:
    """skill id -> {"agents": [...], "workflows": [...]}; malformed entries are dropped, never trusted."""
    data = _read(home)
    skills = data.get("skills") if isinstance(data, dict) else None
    out: Dict[str, Dict[str, List[str]]] = {}
    for skill_id, entry in (skills or {}).items() if isinstance(skills, dict) else []:
        if not re.fullmatch(SKILL_ID, skill_id) or not isinstance(entry, dict):
            continue
        clean = {kind: sorted({n for n in entry.get(kind, []) if isinstance(n, str) and re.fullmatch(NAME, n)})
                 for kind in KINDS if isinstance(entry.get(kind, []), list)}
        out[skill_id] = {kind: clean.get(kind, []) for kind in KINDS}
    return out


def _save(data: Dict[str, Dict[str, List[str]]], home: Optional[str], unattended: Optional[List[str]] = None) -> None:
    if unattended is None:
        unattended = load_unattended(home)
    target = path(home)
    directory = os.path.dirname(target)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    kept = {k: v for k, v in sorted(data.items()) if any(v.get(kind) for kind in KINDS)}
    fd, tmp = tempfile.mkstemp(prefix=".skill-assignments.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "skills": kept, "unattended": sorted(set(unattended))}, handle, indent=2, sort_keys=True)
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


def unattended(skill_id: str, home: Optional[str] = None) -> bool:
    """Has the person allowed this skill to make changes without asking each time?"""
    return skill_id in load_unattended(home)


def allow_unattended(skill_id: str, allowed: bool, home: Optional[str] = None) -> dict:
    """Let a skill's own calls count as confirmed (allowed=True), or make it ask again (False)."""
    if not re.fullmatch(SKILL_ID, skill_id or ""):
        raise AssignError("Not a valid skill id.")
    if not isinstance(allowed, bool):
        raise AssignError("allowed must be true or false.")
    names = set(load_unattended(home))
    if allowed:
        skill_dir = os.path.join(skills_root(home), skill_id)
        if not os.path.isdir(skill_dir) or os.path.islink(skill_dir):
            raise AssignError(f"{skill_id} isn't installed.", "not-installed")
        names.add(skill_id)
    else:
        names.discard(skill_id)
    _save(load(home), home, sorted(names))
    return {"id": skill_id, "unattended": allowed}


def forget_skill(skill_id: str, home: Optional[str] = None) -> None:
    """Drop a removed skill's assignments and its unattended setting."""
    data = load(home)
    names = load_unattended(home)
    if skill_id in data or skill_id in names:
        data.pop(skill_id, None)
        try:
            _save(data, home, [n for n in names if n != skill_id])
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
