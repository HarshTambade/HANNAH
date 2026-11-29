"""Processes: what's using the machine, and stopping one."""
from __future__ import annotations

import os
import sys
import time

from ..actions import Risk, action
from ..schema import obj
from ..state import procfs
from .common import caller, sysroot, verified

PID = {"type": "integer", "minimum": 1, "maximum": 4194304}
PROTECTED_PIDS = (1, 2)  # init and kthreadd


def _top(params, _results):
    root = sysroot()
    found = procfs.processes(root, sort=params.get("sort", "memory"), limit=params.get("limit", 10))
    if found is None:
        return {"processes": [], "reason": "/proc doesn't exist here (not Linux), so processes can't be measured."}
    found["reason"] = None
    return found


action(
    id="process.top", title="Show the busiest processes",
    description="The processes using the most memory or CPU, read from /proc (CPU from two samples half a second apart).",
    risk=Risk.READ,
    params=obj({"sort": {"type": "string", "enum": ["memory", "cpu"]}, "limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
    build=lambda p: [], category="processes", parse=_top,
    examples=("What's using all my memory?", "Which programs are using the most CPU?", "Why is my computer slow?"),
)


def _target_check(params, own_only: bool):
    pid = params["pid"]
    if pid in PROTECTED_PIDS:
        return [f"Process {pid} is part of the system's core and is never stopped."]
    if pid == os.getpid():
        return ["That is the HANNAH broker itself."]
    if not sys.platform.startswith("linux") and sysroot() == "/":
        return []  # no /proc to look at; the kernel still refuses another user's process when run as the caller
    owner = procfs.process_owner(pid, sysroot())
    if owner is None:
        return [f"There is no process {pid}."]
    if own_only and owner != caller(params)["uid"]:
        return [f"Process {pid} belongs to another user; stopping it needs process.stop_any and an administrator."]
    return []


def _signal_argv(params):
    return [["kill", "-s", "KILL" if params.get("force") else "TERM", str(params["pid"])]]


def _gone(params, _parsed, wait: float = 3.0, sleep=time.sleep):
    pid = params["pid"]
    deadline = time.monotonic() + wait
    while True:
        if sys.platform.startswith("linux") or sysroot() != "/":
            state = procfs.process_state(pid, sysroot())
            stopped = state is None or state in ("Z", "X")
        else:
            try:
                os.kill(pid, 0)
                stopped = False
            except ProcessLookupError:
                stopped = True
            except PermissionError:
                stopped = False
        if stopped or time.monotonic() >= deadline:
            break
        sleep(0.1)
    detail = f"Process {pid} has stopped." if stopped else f"Process {pid} is still running {wait:.0f}s after the signal."
    return verified(stopped, detail, {"pid": pid, "stopped": stopped})


PARAMS = obj({"pid": PID, "force": {"type": "boolean"}}, ("pid",))

action(
    id="process.stop", title="Stop one of your programs",
    description="Send SIGTERM (or SIGKILL with force) to a process you own, as you, then check it has exited.",
    risk=Risk.USER, runs_as="caller", params=PARAMS, build=_signal_argv, needs=("kill",), category="processes",
    extra_check=lambda p: _target_check(p, own_only=True), verify=_gone, reversible=False,
    examples=("Stop process 4242", "Kill the frozen program with PID 9001", "Force quit process 3141"),
)

action(
    id="process.stop_any", title="Stop any process",
    description="Send SIGTERM (or SIGKILL with force) to any user's process as root, then check it has exited.",
    risk=Risk.PRIVILEGED, params=PARAMS, build=_signal_argv, needs=("kill",), category="processes",
    extra_check=lambda p: _target_check(p, own_only=False), verify=_gone, reversible=False,
    examples=("Stop process 812 even though it belongs to another user", "Kill the runaway root process 2201"),
)
