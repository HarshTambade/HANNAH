"""Login sessions through systemd-logind: who is signed in, locking your own screen, ending someone else's session.

The broker's own processes are in no session, so loginctl is always given a
session id; "self" and "auto" (loginctl's names for the caller's session) are
never used. The checks list the sessions through syscmd's runner to decide
whose a session is before anything runs.
"""
from __future__ import annotations

import json
import time
from typing import List, Optional

from .. import syscmd
from ..actions import Risk, action
from ..schema import obj
from .common import caller, stdout, verified

SESSION_ID = {"type": "string", "minLength": 1, "maxLength": 32, "pattern": r"[A-Za-z0-9]+"}
LIST = ["loginctl", "list-sessions", "--no-pager", "--output=json"]
FIRST_PERSON_UID = 1000
LOCK_WAIT = (0.5, 0.5, 1.0, 1.0)  # seconds between rereads while the desktop's locker catches up


def parse_sessions(text: str) -> List[dict]:
    """`loginctl list-sessions --output=json` (systemd 250+), or the plain table older versions print."""
    text = (text or "").strip()
    rows: List[dict] = []
    if text.startswith("["):
        try:
            data = json.loads(text)
        except ValueError:
            data = []
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict) or "session" not in item:
                continue
            try:
                uid = int(item.get("uid"))
            except (TypeError, ValueError):
                uid = None
            rows.append({"session": str(item["session"]), "uid": uid, "user": item.get("user"),
                         "seat": item.get("seat") or None, "tty": item.get("tty") or None,
                         "state": item.get("state"), "idle": item.get("idle"), "class": item.get("class")})
        return rows
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3 or not parts[1].isdigit():
            continue  # the header, or "N sessions listed."
        rows.append({"session": parts[0], "uid": int(parts[1]), "user": parts[2],
                     "seat": parts[3] if len(parts) > 3 and parts[3] != "-" else None,
                     "tty": parts[4] if len(parts) > 4 and parts[4] != "-" else None,
                     "state": parts[5] if len(parts) > 5 else None, "idle": None, "class": None})
    return rows


def parse_show(text: str) -> dict:
    """`loginctl show-session ID -p ...`: Key=value lines."""
    out = {}
    for line in (text or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


def current_sessions() -> List[dict]:
    result = syscmd.runner().run(LIST, timeout=15)
    return parse_sessions(result.stdout) if result.returncode == 0 else []


action(
    id="sessions.list", title="List login sessions",
    description="Who is signed in right now: each logind session with its user, seat, terminal and whether it is active or idle.",
    risk=Risk.READ, params=obj({}), needs=("loginctl",), category="users",
    build=lambda p: [LIST],
    parse=lambda p, results: {"sessions": parse_sessions(stdout(results))},
    examples=("Who is logged in?", "Show the login sessions", "Is anyone else using this computer?"),
)


# ---- locking your own session -------------------------------------------------------------------

def _own_session(params) -> tuple:
    """(session id, None) for the caller's session to lock, or (None, why not)."""
    who = caller(params)
    mine = [s for s in current_sessions() if s["uid"] == who["uid"]]
    if params.get("session"):
        if any(s["session"] == params["session"] for s in mine):
            return params["session"], None
        return None, f"Session {params['session']} isn't one of yours; you can only lock your own."
    local = [s for s in mine if s["seat"]] or mine
    active = [s for s in local if s.get("state") == "active"] or local
    if not active:
        return None, "You have no login session to lock."
    if len(active) > 1:
        return None, f"You have more than one session ({', '.join(s['session'] for s in active)}); say which to lock."
    return active[0]["session"], None


def _lock_check(params):
    _session, why = _own_session(params)
    return [why] if why else []


def _lock_argv(params):
    session, why = _own_session(params)
    if session is None:
        raise ValueError(why)
    return [["loginctl", "lock-session", session], _show(session)]


def _show(session: str) -> list:
    return ["loginctl", "show-session", session, "-p", "Id", "-p", "Name", "-p", "State", "-p", "LockedHint"]


def _session_state(_params, results):
    props = parse_show(stdout(results))
    return {"session": props.get("Id"), "user": props.get("Name"), "state": props.get("State"),
            "locked": {"yes": True, "no": False}.get(props.get("LockedHint", ""))}


def _lock_verify(params, parsed):
    """LockedHint is set by the desktop's screen locker once its shield is up, so allow it a moment."""
    session = parsed.get("session")
    for pause in LOCK_WAIT:
        if parsed.get("locked") or not session:
            break
        time.sleep(pause)
        reread = syscmd.runner().run(_show(session), timeout=10)
        if reread.returncode == 0:
            parsed = _session_state(params, [reread])
    if parsed.get("locked"):
        return verified(True, f"Session {session} is locked.", parsed)
    if parsed.get("locked") is None:
        return verified(False, f"Session {session} doesn't report whether it is locked (its desktop doesn't set LockedHint).", parsed)
    return verified(False, f"Session {session} was asked to lock but still says it is unlocked.", parsed)


action(
    id="sessions.lock", title="Lock your screen",
    description="Ask your own login session to lock (logind tells the desktop's screen locker), then check the session "
                "reports itself locked.",
    risk=Risk.USER, runs_as="caller", params=obj({"session": SESSION_ID}), needs=("loginctl",), category="users",
    extra_check=_lock_check, build=_lock_argv, parse=_session_state, verify=_lock_verify, timeout=20.0,
    examples=("Lock my screen", "Lock the computer"),
)


# ---- ending another person's session --------------------------------------------------------------

def _find(session: str) -> Optional[dict]:
    return next((s for s in current_sessions() if s["session"] == session), None)


def _terminate_check(params):
    found = _find(params["session"])
    if found is None:
        return [f"There is no session {params['session']}."]
    if found["uid"] == caller(params)["uid"]:
        return ["That is your own session; lock it or sign out instead."]
    if found["uid"] is None or found["uid"] < FIRST_PERSON_UID:
        return [f"Session {params['session']} belongs to {found.get('user') or 'a system account'} (the login screen or a "
                "system service), not a person; HANNAH doesn't end those."]
    return []


def _terminated(params, results):
    remaining = parse_sessions(stdout(results))
    found = next((s for s in remaining if s["session"] == params["session"]), None)
    return {"session": params["session"], "present": found is not None, "state": found.get("state") if found else None}


action(
    id="sessions.terminate", title="End another person's login session",
    description="Sign another person out by ending their logind session (their open apps close and unsaved work is lost), "
                "then check the session is gone or closing. Your own session and the login screen are refused.",
    risk=Risk.PRIVILEGED, params=obj({"session": SESSION_ID}, ("session",)), needs=("loginctl",), category="users",
    extra_check=_terminate_check, reversible=False,
    build=lambda p: [["loginctl", "terminate-session", p["session"]], LIST],
    parse=_terminated,
    verify=lambda p, parsed: verified(not parsed["present"] or parsed["state"] == "closing",
                                      f"Session {p['session']} is {'gone' if not parsed['present'] else parsed['state']}.", parsed),
    examples=("Sign out the guest user", "End session 4"),
)
