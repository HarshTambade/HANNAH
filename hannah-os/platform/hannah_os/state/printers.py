"""Printers, from CUPS's `lpstat` (run in the C locale so its sentences parse).

`lpstat -e` lists the queues, `lpstat -p` says whether each is idle, printing
or disabled (with the scheduler's message on the next, indented line), and
`lpstat -d` names the default. When lpstat isn't installed the answer is
"CUPS not installed", not an empty list.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

from .gpu import NOT_RUN, Runner, tool_reason

LIST_QUEUES = ["lpstat", "-e"]
QUEUE_STATES = ["lpstat", "-p"]
DEFAULT_QUEUE = ["lpstat", "-d"]

NOT_INSTALLED = "CUPS not installed (lpstat isn't on this system)."

_PRINTER = re.compile(r"^printer (\S+) (?:is (idle)|now (printing) (\S+?)|(disabled))\.?\s+(?:(enabled|disabled) )?since (.+?)\s*-?\s*$")


def parse_queues(text: str) -> List[str]:
    """`lpstat -e`: one destination name per line."""
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith(("lpstat:", " ", "\t"))]


def parse_states(text: str) -> Dict[str, dict]:
    """`lpstat -p` -> {queue: {state, enabled, since, job, message}}."""
    out: Dict[str, dict] = {}
    last = None
    for line in text.splitlines():
        if line.startswith(("\t", " ")) and last is not None:
            message = line.strip()
            if message:
                out[last]["message"] = (out[last]["message"] + " " if out[last]["message"] else "") + message
            continue
        match = _PRINTER.match(line.strip())
        if not match:
            last = None
            continue
        name, idle, printing, job, disabled, enabled_word, since = match.groups()
        state = "idle" if idle else "printing" if printing else "disabled"
        enabled = not disabled and enabled_word != "disabled"
        out[name] = {"state": state, "enabled": enabled, "since": since.strip() or None, "job": job, "message": None}
        last = name
    return out


def parse_default(text: str) -> Optional[str]:
    """`lpstat -d`: "system default destination: NAME" or "no system default destination"."""
    match = re.search(r"system default destination:\s*(\S+)", text)
    return match.group(1) if match else None


def printers(run: Runner) -> dict:
    """{"printers": [...], "default": name|None, "reason": None|why the list couldn't be read}."""
    listed = run(LIST_QUEUES)
    if listed is None:
        return {"printers": [], "default": None, "reason": NOT_INSTALLED}
    code, stdout, stderr = listed
    if code == NOT_RUN:
        return {"printers": [], "default": None, "reason": tool_reason(listed, "lpstat -e")}
    if code != 0:
        detail = (stderr or stdout).strip()
        if "scheduler is not running" in detail.lower():
            return {"printers": [], "default": None, "reason": "CUPS is installed but its scheduler (cupsd) isn't running."}
        return {"printers": [], "default": None, "reason": f"lpstat -e failed: {detail[:200] or f'exit {code}'}"}
    names = parse_queues(stdout)
    if not names:
        return {"printers": [], "default": None, "reason": None}
    states_run = run(QUEUE_STATES)
    states = parse_states(states_run[1]) if states_run and states_run[0] == 0 else {}
    default_run = run(DEFAULT_QUEUE)
    default = parse_default(default_run[1]) if default_run and default_run[0] == 0 else None
    out = []
    for name in names:
        state = states.get(name)
        out.append({"name": name, "default": name == default,
                    "state": state["state"] if state else None, "enabled": state["enabled"] if state else None,
                    "since": state["since"] if state else None, "job": state["job"] if state else None,
                    "message": state["message"] if state else None,
                    "stateReason": None if state else "lpstat -p didn't report this queue."})
    return {"printers": out, "default": default, "reason": None}
