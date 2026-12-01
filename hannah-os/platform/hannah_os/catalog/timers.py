"""Scheduled requests: systemd user timers in the caller's own home (intelligence/schedule.py).

All three run as the caller, never as root: the units are written under the
caller's ~/.config/systemd/user and enabled with `systemctl --user`. A
schedule may only name read and user-risk actions; anything that needs an
administrator or drives hardware can't run unattended and is refused here,
whatever the plan says.
"""
from __future__ import annotations

import json
import sys
from typing import List

from ..actions import REGISTRY, Risk, Verification, action
from ..intelligence import schedule as sched
from ..schema import obj
from ..skills import ACTION_ID
from .common import caller

SCHEDULE_CLI = [sys.executable, "-m", "hannah_os.intelligence.schedule"]
NAME = {"type": "string", "pattern": sched.NAME}
TEXT = r"[^\x00-\x1f\x7f]{1,500}"


def _json_out(params: dict, results) -> dict:
    last = results[-1] if results else None
    try:
        return json.loads(last.stdout.strip().splitlines()[-1]) if last and last.stdout.strip() else {"ok": False, "error": "no output"}
    except ValueError:
        return {"ok": False, "error": (last.stderr or last.stdout)[-300:]}


def _not_root(params: dict) -> List[str]:
    if caller(params).get("uid") == 0:
        return ["scheduled requests are per user and are never set up for root"]
    return []


def _create_check(params: dict) -> List[str]:
    errors = _not_root(params)
    if not sched.valid_schedule(params["schedule"]):
        errors.append("params.schedule must be hourly, daily, weekly, monthly, '*-*-* HH:MM:00' or 'Mon,Fri *-*-* HH:MM:00'")
    for item in params.get("actions", []):
        found = REGISTRY.get(item)
        if found is None:
            errors.append(f"{item} isn't an action")
        elif item.startswith("timers."):
            errors.append(f"{item} can't be scheduled")
        elif found.risk.value not in sched.SCHEDULABLE_RISKS:
            errors.append(f"{item} is {found.risk.value}: only reads and changes to your own files or session can run unattended")
    return errors


def _create_argv(p: dict) -> List[List[str]]:
    return [SCHEDULE_CLI + ["create", "--name", p["name"], "--schedule", p["schedule"],
                            "--workspace", p.get("workspace", "default"), "--actions", ",".join(p.get("actions", [])),
                            "--", p["request"]]]


def _verify_created(params: dict, parsed: dict) -> Verification:
    import os
    if not parsed.get("ok"):
        return Verification(False, parsed.get("error", "The schedule wasn't set up."), parsed)
    present = os.path.isfile(parsed.get("unitPath", "/nonexistent"))
    return Verification(present, f"“{parsed.get('request')}” will run {parsed.get('when')}." if present
                        else "The timer's unit file isn't there.", parsed)


def _verify_ok(params: dict, parsed: dict) -> Verification:
    ok = bool(parsed.get("ok"))
    return Verification(ok, "Removed." if ok else parsed.get("error", "It didn't work."), parsed)


action(
    id="timers.list", title="List scheduled requests", risk=Risk.READ, runs_as="caller",
    description="Your requests that run on a schedule (systemd user timers HANNAH set up): what, when, and whether each is enabled.",
    params=obj({}), build=lambda p: [SCHEDULE_CLI + ["list"]], parse=_json_out, category="timers",
    examples=("what have I scheduled", "list my scheduled requests"),
)

action(
    id="timers.create", title="Schedule a request", risk=Risk.USER, runs_as="caller",
    description="Run a request again on a schedule, as you, with a systemd user timer. Only reads and changes to your own "
                "files or session can be scheduled; each run is planned again and stops if it would need anything else.",
    params=obj({"name": NAME, "schedule": {"type": "string", "maxLength": 64},
                "request": {"type": "string", "pattern": TEXT, "maxLength": 500},
                "actions": {"type": "array", "maxItems": 32, "items": {"type": "string", "pattern": ACTION_ID, "maxLength": 64}},
                "workspace": {"type": "string", "pattern": sched.WORKSPACE}},
               ("name", "schedule", "request", "actions")),
    extra_check=_create_check, build=_create_argv, parse=_json_out, verify=_verify_created, needs=("systemctl",),
    category="timers",
    examples=("check disk space every morning", "organize my downloads every week"),
)

action(
    id="timers.remove", title="Remove a scheduled request", risk=Risk.USER, runs_as="caller",
    description="Stop and remove one of your scheduled requests (its timer, service and job file).",
    params=obj({"name": NAME}, ("name",)), extra_check=_not_root,
    build=lambda p: [SCHEDULE_CLI + ["remove", p["name"]]], parse=_json_out, verify=_verify_ok, needs=("systemctl",),
    category="timers", reversible=False,
    examples=("stop the disk space check", "remove that scheduled request"),
)
