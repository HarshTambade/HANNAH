"""Actions for HANNAH skills. All run as the caller, in the caller's own home (format: skills/__init__.py)."""
from __future__ import annotations

import json
import os
import sys
from typing import List

from ..actions import Risk, Verification, action
from ..schema import obj
from ..skills import SKILL_ID, VERSION

SKILLS_CLI = [sys.executable, "-m", "hannah_os.skills"]
PACKAGE_PATH = r"/[^\x00-\x1f]{1,4000}\.hskill"
ARG = {"type": "string", "maxLength": 4096, "pattern": r"[^\x00]*"}


def _json_out(params: dict, results) -> dict:
    last = results[-1] if results else None
    try:
        return json.loads(last.stdout.strip().splitlines()[-1]) if last and last.stdout.strip() else {"ok": False, "error": "no output"}
    except ValueError:
        return {"ok": False, "error": (last.stderr or last.stdout)[-300:]}


def _path_check(params: dict) -> List[str]:
    path = params["path"]
    if os.path.normpath(path) != path or "/../" in path:
        return ["params.path must be a plain absolute path"]
    return []


def verify_installed(params: dict, parsed: dict) -> Verification:
    if not parsed.get("ok"):
        return Verification(False, parsed.get("error", "The skill wasn't installed."), parsed)
    present = os.path.isfile(os.path.join(parsed.get("path", "/nonexistent"), "skill.json"))
    return Verification(present, f"{parsed['id']} {parsed['version']} is installed." if present else "The installed folder isn't there.", parsed)


def verify_ok(params: dict, parsed: dict) -> Verification:
    ok = bool(parsed.get("ok"))
    return Verification(ok, "Done." if ok else parsed.get("error", "It didn't work."), parsed)


action(
    id="skills.list", title="List installed skills", risk=Risk.READ, runs_as="caller",
    description="Your installed HANNAH skills, each re-checked: signature by a key you still trust, and every file unchanged.",
    params=obj({}), build=lambda p: [SKILLS_CLI + ["list"]], parse=_json_out, category="skills",
    examples=("what skills do I have", "list my HANNAH skills"),
)

action(
    id="skills.install", title="Install a skill", risk=Risk.USER, runs_as="caller",
    description="Install a signed .hskill package into your home, only if a publisher you trust signed it.",
    params=obj({"path": {"type": "string", "pattern": PACKAGE_PATH}}, ("path",)), extra_check=_path_check,
    build=lambda p: [SKILLS_CLI + ["install", p["path"]]], parse=_json_out, verify=verify_installed, category="skills",
    examples=("install the skill I downloaded", "add this .hskill package"),
)

def verify_updated(params: dict, parsed: dict) -> Verification:
    if not parsed.get("ok"):
        return Verification(False, parsed.get("error", "The skill wasn't updated."), parsed)
    present = os.path.isfile(os.path.join(parsed.get("path", "/nonexistent"), "skill.json"))
    return Verification(present, f"{parsed['id']} is now {parsed['version']} (was {parsed.get('previous')})." if present
                        else "The new version's folder isn't there.", parsed)


action(
    id="skills.update", title="Update a skill", risk=Risk.USER, runs_as="caller",
    description="Install a newer signed version of a skill you have, from the same publisher; never a downgrade. "
                "If anything fails, the version you have is kept.",
    params=obj({"path": {"type": "string", "pattern": PACKAGE_PATH}}, ("path",)), extra_check=_path_check,
    build=lambda p: [SKILLS_CLI + ["update", p["path"]]], parse=_json_out, verify=verify_updated, category="skills",
    examples=("update the weather skill with this package", "install the new version of my skill"),
)

NAME = {"type": "string", "pattern": r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"}


def _one_target(params: dict) -> List[str]:
    if bool(params.get("agent")) == bool(params.get("workflow")):
        return ["give exactly one of params.agent or params.workflow"]
    return []


def _assign_argv(command: str):
    def build(p):
        target = ["--agent", p["agent"]] if p.get("agent") else ["--workflow", p["workflow"]]
        return [SKILLS_CLI + [command, p["id"]] + target]
    return build


action(
    id="skills.assign", title="Let an agent or workflow use a skill", risk=Risk.USER, runs_as="caller",
    description="Assign an installed skill to one of your agents or workflows. Requests made for an agent or a "
                "workflow can only use the skills assigned to it.",
    params=obj({"id": {"type": "string", "pattern": SKILL_ID, "maxLength": 128}, "agent": NAME, "workflow": NAME}, ("id",)),
    extra_check=_one_target, build=_assign_argv("assign"), parse=_json_out, verify=verify_ok, category="skills",
    examples=("let my coding agent use the weather skill", "assign the invoice skill to the monthly workflow"),
)

action(
    id="skills.unassign", title="Stop an agent or workflow using a skill", risk=Risk.USER, runs_as="caller",
    description="Take a skill away from one of your agents or workflows.",
    params=obj({"id": {"type": "string", "pattern": SKILL_ID, "maxLength": 128}, "agent": NAME, "workflow": NAME}, ("id",)),
    extra_check=_one_target, build=_assign_argv("unassign"), parse=_json_out, verify=verify_ok, category="skills",
    examples=("stop my coding agent using the weather skill", "unassign the invoice skill from the monthly workflow"),
)

action(
    id="skills.allow_unattended", title="Let a skill make changes without asking", risk=Risk.USER, runs_as="caller",
    description="Allow (or stop allowing) one of your skills to make changes to your own files and settings without "
                "you confirming each one. Without this, a skill's changes always wait for you. Administrator actions "
                "still ask for your password, and robot motion is never run.",
    params=obj({"id": {"type": "string", "pattern": SKILL_ID, "maxLength": 128}, "allowed": {"type": "boolean"}}, ("id", "allowed")),
    build=lambda p: [SKILLS_CLI + ["allow-unattended", p["id"], "yes" if p["allowed"] else "no"]],
    parse=_json_out, verify=verify_ok, category="skills",
    examples=("let the weather skill change my files without asking", "make the invoice skill ask me first again"),
)

action(
    id="skills.remove", title="Remove a skill", risk=Risk.USER, runs_as="caller",
    description="Remove an installed skill (one version, or all of them); with purge, its workspace too.",
    params=obj({"id": {"type": "string", "pattern": SKILL_ID, "maxLength": 128}, "version": {"type": "string", "pattern": VERSION},
                "purge": {"type": "boolean"}}, ("id",)),
    build=lambda p: [SKILLS_CLI + ["remove", p["id"]] + (["--version", p["version"]] if p.get("version") else [])
                     + (["--purge"] if p.get("purge") else [])],
    parse=_json_out, verify=verify_ok, category="skills", reversible=False,
    examples=("remove the weather skill", "uninstall that skill"),
)

action(
    id="skills.run", title="Run a skill", risk=Risk.USER, runs_as="caller",
    description="Run an installed skill in its bubblewrap sandbox, with only the permissions it declared. Refused when bubblewrap is missing.",
    params=obj({"id": {"type": "string", "pattern": SKILL_ID, "maxLength": 128}, "version": {"type": "string", "pattern": VERSION},
                "args": {"type": "array", "maxItems": 32, "items": ARG}}, ("id",)),
    build=lambda p: [SKILLS_CLI + ["run", p["id"]] + (["--version", p["version"]] if p.get("version") else []) + ["--"] + list(p.get("args", []))],
    parse=lambda p, results: {"returncode": results[-1].returncode if results else None,
                              "stdout": results[-1].stdout[-20000:] if results else "", "stderr": results[-1].stderr[-5000:] if results else ""},
    needs=("bwrap",), category="skills", timeout=900,
    examples=("run my weather skill", "use the invoice skill on this folder"),
)
