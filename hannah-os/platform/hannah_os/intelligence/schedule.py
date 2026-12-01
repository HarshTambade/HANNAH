"""Requests that run again on a schedule, as systemd *user* timers.

"check disk space every morning" becomes a plan with one step, timers.create
(catalog/timers.py), which the person approves like any other. It writes, as
that person and in their own home:

    ~/.config/hannah/schedules/<name>.json                 the job: request, schedule, allowed actions
    ~/.config/systemd/user/hannah-schedule-<name>.service   runs: python3 -m hannah_os.cli ask --scheduled <name>
    ~/.config/systemd/user/hannah-schedule-<name>.timer     OnCalendar=<schedule>

and enables the timer with `systemctl --user`. Nothing is ever written for
root, and no request text goes into a unit file (only the job's name, which
is [a-z0-9-]), so nothing in it can be read as a systemd specifier or option.

What may be scheduled: only a request whose plan is reads and user-risk
steps (actions.Risk READ and USER). Privileged, destructive, hardware and
safety-critical steps need a person at the computer, so they are refused
when scheduling, and the job records exactly which actions were approved.
When the timer fires, the Intelligence Service plans the request again
(pipeline.Intelligence.run_scheduled); if the new plan needs any action that
wasn't approved, or anything beyond the user's own files and session, it
isn't run, and a notification says why.

Schedules: a strict subset of systemd's OnCalendar:

    hourly | daily | weekly | monthly
    *-*-* HH:MM:00                  every day at that time
    Mon,Wed *-*-* HH:MM:00          on those weekdays at that time

    python3 -m hannah_os.intelligence.schedule {list,create,remove}   (as the user; prints JSON)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from typing import Callable, List, Optional, Tuple

SCHEDULABLE_RISKS = ("read", "user")
NAME = r"[a-z0-9][a-z0-9-]{0,39}"
UNIT_PREFIX = "hannah-schedule-"
WORKSPACE = r"[A-Za-z0-9._-]{1,64}"
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_TIME = r"([01][0-9]|2[0-3]):([0-5][0-9]):00"
SCHEDULE = (r"(hourly|daily|weekly|monthly|"
            r"((Mon|Tue|Wed|Thu|Fri|Sat|Sun)(,(Mon|Tue|Wed|Thu|Fri|Sat|Sun)){0,6} )?\*-\*-\* " + _TIME + r")")
MAX_REQUEST = 500
PYTHON = "/usr/bin/python3"


class ScheduleError(ValueError):
    def __init__(self, message: str, reason: str = "invalid"):
        super().__init__(message)
        self.reason = reason


def valid_schedule(value: object) -> bool:
    if not isinstance(value, str) or not re.fullmatch(SCHEDULE, value):
        return False
    days = value.split(" ")[0].split(",") if value[:1].isalpha() and " " in value else []
    return len(set(days)) == len(days)


def describe(schedule: str) -> str:
    """The schedule in plain words."""
    simple = {"hourly": "every hour", "daily": "every day at midnight", "weekly": "every Monday at midnight",
              "monthly": "on the first of every month at midnight"}
    if schedule in simple:
        return simple[schedule]
    parts = schedule.split(" ")
    clock = parts[-1][:5]
    if len(parts) == 3:
        names = {"Mon": "Monday", "Tue": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday", "Fri": "Friday",
                 "Sat": "Saturday", "Sun": "Sunday"}
        days = [names[d] for d in parts[0].split(",")]
        return f"every {', '.join(days[:-1]) + ' and ' + days[-1] if len(days) > 1 else days[0]} at {clock}"
    return f"every day at {clock}"


# --- understanding "every morning" ----------------------------------------------------------

_DAY_WORDS = {"monday": "Mon", "tuesday": "Tue", "wednesday": "Wed", "thursday": "Thu", "friday": "Fri",
              "saturday": "Sat", "sunday": "Sun"}
_AT = r"(?:\s+at\s+(?P<h>[01]?[0-9]|2[0-3])(?::(?P<m>[0-5][0-9]))?\s*(?P<ampm>am|pm|a\.m\.|p\.m\.)?)?"
_PHRASES: List[Tuple[str, Optional[str], Optional[str]]] = [
    # (pattern, fixed schedule or None, default time "HH:MM" when "at" is missing)
    (r"\b(?:every|each)\s+morning" + _AT, None, "08:00"),
    (r"\b(?:every|each)\s+evening" + _AT, None, "18:00"),
    (r"\b(?:every|each)\s+night" + _AT, None, "21:00"),
    (r"\b(?:every|each)\s+(?P<day>monday|tuesday|wednesday|thursday|friday|saturday|sunday)" + _AT, None, "09:00"),
    (r"\b(?:every|each)\s+weekday" + _AT, "weekday", "09:00"),
    (r"\b(?:(?:every|each)\s+day|daily)" + _AT, "daily", None),
    (r"\b(?:(?:every|each)\s+hour|hourly)\b", "hourly", None),
    (r"\b(?:(?:every|each)\s+week|weekly)\b", "weekly", None),
    (r"\b(?:(?:every|each)\s+month|monthly)\b", "monthly", None),
]


def parse_recurrence(text: str) -> Optional[Tuple[str, str]]:
    """(the request without the schedule words, an OnCalendar value), or None when it isn't recurring."""
    lower = text.lower()
    if len(lower) != len(text):  # a few characters change length when lower-cased; keep the indices right
        text = lower
    for pattern, fixed, default in _PHRASES:
        match = re.search(pattern, lower)
        if not match:
            continue
        groups = match.groupdict()
        if groups.get("h"):
            hour, minute = int(groups["h"]), int(groups.get("m") or 0)
            ampm = (groups.get("ampm") or "").replace(".", "")
            if ampm == "pm" and hour < 12:
                hour += 12
            if ampm == "am" and hour == 12:
                hour = 0
            if hour > 23:
                return None
            clock = f"{hour:02d}:{minute:02d}"
        else:
            clock = default
        if fixed in ("hourly", "weekly", "monthly"):
            schedule = fixed
        elif fixed == "daily":
            schedule = f"*-*-* {clock}:00" if clock else "daily"
        elif fixed == "weekday":
            schedule = f"Mon,Tue,Wed,Thu,Fri *-*-* {clock}:00"
        elif groups.get("day"):
            schedule = f"{_DAY_WORDS[groups['day']]} *-*-* {clock}:00"
        else:
            schedule = f"*-*-* {clock}:00"
        rest = (text[:match.start()] + " " + text[match.end():])
        rest = re.sub(r"(?i)^\s*(please\s+)?(schedule|set up|remind me to|can you)\s+", "", rest)
        rest = re.sub(r"(?i)\s+(and|,)\s*$", "", " ".join(rest.split())).strip(" ,.;:")
        if not rest or not valid_schedule(schedule):
            return None
        return rest, schedule
    return None


def job_name(request: str, schedule: str) -> str:
    words = re.findall(r"[a-z0-9]+", request.lower())
    slug = "-".join(words)[:30].strip("-") or "request"
    return f"{slug}-{hashlib.sha256((request + '|' + schedule).encode()).hexdigest()[:6]}"


# --- files ------------------------------------------------------------------------------------

def _config_home(home: Optional[str]) -> str:
    if home:
        return os.path.join(home, ".config")
    return os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")


def jobs_dir(home: Optional[str] = None) -> str:
    return os.path.join(_config_home(home), "hannah", "schedules")


def units_dir(home: Optional[str] = None) -> str:
    return os.path.join(_config_home(home), "systemd", "user")


def unit_names(name: str) -> Tuple[str, str]:
    return f"{UNIT_PREFIX}{name}.service", f"{UNIT_PREFIX}{name}.timer"


def _python() -> str:
    candidate = sys.executable or PYTHON
    return candidate if re.fullmatch(r"/[A-Za-z0-9._/+-]+", candidate) else PYTHON


def render_service(name: str, python: Optional[str] = None) -> str:
    return (f"# Written by HANNAH OS for the scheduled request {name}; remove it with timers.remove.\n"
            "[Unit]\n"
            f"Description=HANNAH scheduled request {name}\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"ExecStart={python or _python()} -m hannah_os.cli ask --scheduled {name}\n"
            "NoNewPrivileges=yes\n"
            "TimeoutStartSec=15min\n")


def render_timer(name: str, schedule: str) -> str:
    return (f"# Written by HANNAH OS for the scheduled request {name}; remove it with timers.remove.\n"
            "[Unit]\n"
            f"Description=HANNAH scheduled request {name}\n\n"
            "[Timer]\n"
            f"OnCalendar={schedule}\n"
            "Persistent=true\n"
            "RandomizedDelaySec=30\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n")


def _check_name(name: str) -> None:
    if not isinstance(name, str) or not re.fullmatch(NAME, name):
        raise ScheduleError("A schedule's name is 1-40 lower-case letters, digits and dashes.")


def _write_private(path: str, text: str, mode: int = 0o644) -> None:
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".hannah-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, mode)
        if os.path.islink(path):
            raise ScheduleError(f"{path} is a symbolic link; not replacing it.", "unsafe")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_job(name: str, home: Optional[str] = None) -> dict:
    _check_name(name)
    path = os.path.join(jobs_dir(home), f"{name}.json")
    try:
        with open(path, encoding="utf-8") as handle:
            job = json.load(handle)
    except FileNotFoundError:
        raise ScheduleError(f"There's no scheduled request called {name}.", "not-found") from None
    except (OSError, ValueError) as error:
        raise ScheduleError(f"The scheduled request {name} can't be read ({error}).") from None
    if not isinstance(job, dict) or not isinstance(job.get("request"), str) or not valid_schedule(job.get("schedule")) \
            or not isinstance(job.get("actions"), list) or not all(isinstance(a, str) for a in job["actions"]):
        raise ScheduleError(f"The scheduled request {name} is malformed.")
    job["name"] = name
    job.setdefault("workspace", "default")
    return job


Runner = Callable[[List[str]], Tuple[int, str]]


def systemctl_runner(argv: List[str]) -> Tuple[int, str]:
    try:
        done = subprocess.run(argv, shell=False, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        return 127, str(error)
    return done.returncode, (done.stderr or done.stdout or "").strip()


def _refuse_root() -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise ScheduleError("Scheduled requests are per user; they are never set up for root.", "refused")


def create(name: str, schedule: str, request: str, actions: List[str], workspace: str = "default",
           home: Optional[str] = None, runner: Optional[Runner] = None) -> dict:
    runner = runner or systemctl_runner
    _refuse_root()
    _check_name(name)
    if not valid_schedule(schedule):
        raise ScheduleError(f"{schedule!r} isn't a schedule HANNAH accepts (hourly, daily, weekly, monthly, "
                            "'*-*-* HH:MM:00' or 'Mon,Fri *-*-* HH:MM:00').")
    request = " ".join((request or "").split())
    if not request or len(request) > MAX_REQUEST:
        raise ScheduleError(f"The request must be 1-{MAX_REQUEST} characters.")
    if not re.fullmatch(WORKSPACE, workspace or ""):
        raise ScheduleError("Not a valid workspace name.")
    jobs, units = jobs_dir(home), units_dir(home)
    os.makedirs(jobs, mode=0o700, exist_ok=True)
    os.makedirs(units, mode=0o755, exist_ok=True)
    job_path = os.path.join(jobs, f"{name}.json")
    service, timer = unit_names(name)
    if os.path.lexists(job_path) or os.path.lexists(os.path.join(units, timer)):
        raise ScheduleError(f"A scheduled request called {name} already exists; remove it first.", "exists")
    job = {"version": 1, "name": name, "schedule": schedule, "request": request, "actions": sorted(set(actions)),
           "workspace": workspace, "created": time.time()}
    written = []
    try:
        _write_private(job_path, json.dumps(job, indent=2, sort_keys=True) + "\n", 0o600)
        written.append(job_path)
        _write_private(os.path.join(units, service), render_service(name))
        written.append(os.path.join(units, service))
        _write_private(os.path.join(units, timer), render_timer(name, schedule))
        written.append(os.path.join(units, timer))
        for argv in (["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", timer]):
            code, output = runner(argv)
            if code != 0:
                raise ScheduleError(f"{' '.join(argv)} failed: {output[-300:] or f'exit status {code}'}", "failed")
    except BaseException:
        for path in written:
            try:
                os.unlink(path)
            except OSError:
                pass
        runner(["systemctl", "--user", "daemon-reload"])
        raise
    return {"name": name, "schedule": schedule, "when": describe(schedule), "request": request, "actions": job["actions"],
            "timer": timer, "service": service, "unitPath": os.path.join(units, timer), "jobPath": job_path}


def remove(name: str, home: Optional[str] = None, runner: Optional[Runner] = None) -> dict:
    runner = runner or systemctl_runner
    _refuse_root()
    _check_name(name)
    service, timer = unit_names(name)
    paths = [os.path.join(jobs_dir(home), f"{name}.json"), os.path.join(units_dir(home), service),
             os.path.join(units_dir(home), timer)]
    if not any(os.path.lexists(path) for path in paths):
        raise ScheduleError(f"There's no scheduled request called {name}.", "not-found")
    runner(["systemctl", "--user", "disable", "--now", timer])  # may fail if it was never loaded; the files go anyway
    removed = []
    for path in paths:
        if os.path.lexists(path):
            os.unlink(path)
            removed.append(path)
    runner(["systemctl", "--user", "daemon-reload"])
    return {"name": name, "removed": removed}


def list_jobs(home: Optional[str] = None) -> List[dict]:
    out = []
    try:
        names = sorted(item[:-5] for item in os.listdir(jobs_dir(home)) if item.endswith(".json"))
    except OSError:
        return out
    wants = os.path.join(units_dir(home), "timers.target.wants")
    for name in names:
        if not re.fullmatch(NAME, name):
            continue
        service, timer = unit_names(name)
        try:
            job = load_job(name, home)
        except ScheduleError as error:
            out.append({"name": name, "ok": False, "problem": str(error)})
            continue
        out.append({"name": name, "ok": True, "schedule": job["schedule"], "when": describe(job["schedule"]),
                    "request": job["request"], "actions": job["actions"], "workspace": job["workspace"],
                    "timer": timer, "installed": os.path.isfile(os.path.join(units_dir(home), timer)),
                    "enabled": os.path.lexists(os.path.join(wants, timer))})
    return out


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m hannah_os.intelligence.schedule")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    p_create = sub.add_parser("create")
    p_create.add_argument("--name", required=True)
    p_create.add_argument("--schedule", required=True)
    p_create.add_argument("--workspace", default="default")
    p_create.add_argument("--actions", default="")
    p_create.add_argument("request", nargs=argparse.REMAINDER)
    p_remove = sub.add_parser("remove")
    p_remove.add_argument("name")
    options = parser.parse_args(argv)
    try:
        if options.command == "list":
            result = {"timers": list_jobs()}
        elif options.command == "create":
            words = options.request[1:] if options.request[:1] == ["--"] else options.request
            actions = [item for item in options.actions.split(",") if item]
            result = create(options.name, options.schedule, " ".join(words), actions, options.workspace)
        else:
            result = remove(options.name)
    except (ScheduleError, OSError) as error:
        print(json.dumps({"ok": False, "reason": getattr(error, "reason", "failed"), "error": str(error)}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
