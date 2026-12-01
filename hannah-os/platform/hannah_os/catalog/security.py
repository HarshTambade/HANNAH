"""security.events: a summary of recent sign-in failures, broker denials and firewall drops.

Sources
-------
- The journal (journalctl -o json, as root): failed sign-ins from sshd, sudo,
  su, login, the GNOME login screen and polkit. Only the kind of failure, the
  account name and (for SSH) the remote address are kept; message text is not
  returned, because a sudo line carries the command line, which can hold secrets.
- The broker's audit log: requests it refused, by action and reason, and
  whether the hash chain still verifies. Parameters are never returned.
- nftables (nft -j list ruleset, when nft is installed): packets counted by
  rules whose verdict is drop or reject.

Every local user may ask (it is a read action), but only an administrator sees
names, addresses and individual records; everyone else gets the counts.
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from typing import List, Optional

from .. import api, syscmd
from ..actions import Risk, action
from ..audit import AuditLog
from ..schema import obj
from ..state import procfs
from .common import caller, stdout, sysroot

# Process names the journal records (_COMM is cut to 15 characters: gdm-session-worker -> gdm-session-wor).
SOURCES = {"sshd": "ssh", "sshd-session": "ssh", "sudo": "sudo", "su": "su", "login": "console", "polkitd": "polkit",
           "gdm-session-wor": "login-screen"}
ADMIN_GROUP_NAMES = ("sudo", "hannah-admin")
MAX_ENTRIES = 5000
RECENT = 20

_SSH_FAILED = re.compile(r"^Failed (\S+) for (?:invalid user )?(\S*) from (\S+)")
_SUDO_WRONG = re.compile(r"^\s*(\S+) : (\d+) incorrect password attempts?")
_SUDO_NOT_ALLOWED = re.compile(r"^\s*(\S+) : (?:user NOT in sudoers|user NOT authorized on host|command not allowed)")
_SU_FAILED = re.compile(r"^FAILED SU \(to (\S+)\) (\S+)")
_LOGIN_FAILED = re.compile(r"^FAILED LOGIN \(\d+\) on '[^']*' FOR '([^']*)'")
_POLKIT_FAILED = re.compile(r"FAILED to authenticate.*\(owned by unix-user:([^)\s]+)\)")
_PAM_FAILURE = re.compile(r"^pam_unix\([^)]*:auth\): authentication failure;.*\buser=(\S*)")


def _message(entry: dict) -> str:
    value = entry.get("MESSAGE")
    if isinstance(value, list):  # the journal gives non-UTF-8 messages as byte arrays
        try:
            value = bytes(value).decode("utf-8", "replace")
        except (TypeError, ValueError):
            return ""
    return value if isinstance(value, str) else ""


def classify(entry: dict) -> Optional[dict]:
    """One journal entry as a failed sign-in {source, kind, user, remote, count}, or None."""
    comm = entry.get("_COMM") or entry.get("SYSLOG_IDENTIFIER") or ""
    source = SOURCES.get(comm) or ("login-screen" if comm.startswith("gdm") else None)
    if source is None:
        return None
    message = _message(entry)
    found = None
    if source == "ssh":
        match = _SSH_FAILED.match(message)
        if match:
            found = {"kind": f"wrong {match.group(1)}", "user": match.group(2) or None, "remote": match.group(3)}
    elif source == "sudo":
        match = _SUDO_WRONG.match(message)
        if match:
            found = {"kind": "wrong password", "user": match.group(1), "count": int(match.group(2))}
        else:
            match = _SUDO_NOT_ALLOWED.match(message)
            if match:
                found = {"kind": "not allowed to use sudo", "user": match.group(1)}
    elif source == "su":
        match = _SU_FAILED.match(message)
        if match:
            found = {"kind": f"wrong password for {match.group(1)}", "user": match.group(2)}
    elif source == "console":
        match = _LOGIN_FAILED.match(message)
        if match:
            found = {"kind": "wrong password", "user": match.group(1) or None}
    elif source == "polkit":
        match = _POLKIT_FAILED.search(message)
        if match:
            found = {"kind": "administrator password not given", "user": match.group(1)}
    elif source == "login-screen":
        match = _PAM_FAILURE.match(message)
        if match:
            found = {"kind": "wrong password", "user": match.group(1) or None}
    if found is None:
        return None
    try:
        when = int(entry.get("__REALTIME_TIMESTAMP", "0")) / 1e6 or None
    except (TypeError, ValueError):
        when = None
    found.setdefault("remote", None)
    found.setdefault("count", 1)
    return {"time": when, "source": source, **found}


def failed_logins(text: str) -> List[dict]:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            event = classify(entry)
            if event:
                out.append(event)
    return out


def audit_path() -> str:
    return os.path.join(api.state_dir(), "audit", "broker.jsonl")


def broker_audit(since: float, detailed: bool, path: Optional[str] = None) -> dict:
    path = path or audit_path()
    if not os.path.exists(path):
        return {"available": False, "reason": "The broker's audit log doesn't exist yet.", "chain": None,
                "denials": 0, "byReason": {}, "byAction": {}, "recent": []}
    try:
        log = AuditLog(path, recover=False)  # a reader: only the broker may cut a torn line
        chain = log.verify()
        denied = [r for r in log.records() if r.get("decision") == "denied" and (r.get("time") or 0) >= since]
    except (OSError, ValueError) as error:
        return {"available": False, "reason": f"The audit log couldn't be read: {error}", "chain": None,
                "denials": 0, "byReason": {}, "byAction": {}, "recent": []}
    out = {"available": True, "reason": None, "chain": chain, "denials": len(denied),
           "byReason": dict(Counter(str(r.get("status")) for r in denied).most_common()),
           "byAction": dict(Counter(str(r.get("action")) for r in denied).most_common(10)), "recent": []}
    if detailed:
        out["recent"] = [{"seq": r.get("seq"), "time": r.get("time"), "user": r.get("user"), "uid": r.get("uid"),
                          "action": r.get("action"), "reason": r.get("status")} for r in denied[-RECENT:]]
    return out


def firewall_drops() -> dict:
    run = syscmd.runner()
    if not run.which("nft"):
        return {"available": False, "reason": "nft isn't installed.", "chains": [], "packets": 0}
    result = run.run(["nft", "-j", "list", "ruleset"], timeout=15)
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()[-1:] or ["no detail"]
        return {"available": False, "reason": f"nft couldn't list the ruleset: {detail[0]}", "chains": [], "packets": 0}
    try:
        items = json.loads(result.stdout or "{}").get("nftables", [])
    except (ValueError, AttributeError):
        return {"available": False, "reason": "nft's output wasn't JSON.", "chains": [], "packets": 0}
    chains = {}
    for item in items if isinstance(items, list) else []:
        rule = item.get("rule") if isinstance(item, dict) else None
        if not isinstance(rule, dict):
            continue
        exprs = [e for e in rule.get("expr") or [] if isinstance(e, dict)]
        if not any("drop" in e or "reject" in e for e in exprs):
            continue
        key = (rule.get("family"), rule.get("table"), rule.get("chain"))
        entry = chains.setdefault(key, {"family": key[0], "table": key[1], "chain": key[2], "rules": 0,
                                        "counted": 0, "packets": 0, "bytes": 0})
        entry["rules"] += 1
        for expr in exprs:
            counter = expr.get("counter")
            if isinstance(counter, dict):
                entry["counted"] += 1
                entry["packets"] += int(counter.get("packets") or 0)
                entry["bytes"] += int(counter.get("bytes") or 0)
    listed = sorted(chains.values(), key=lambda c: c["packets"], reverse=True)
    reason = None if listed else "No drop or reject rules are loaded."
    if listed and not any(c["counted"] for c in listed):
        reason = "The drop rules have no counters, so dropped packets aren't counted."
    return {"available": True, "reason": reason, "chains": listed, "packets": sum(c["packets"] for c in listed)}


def _is_admin(who: dict) -> bool:
    if who.get("uid") == 0:
        return True
    gids = set(who.get("groups") or []) | {who.get("gid")}
    return any(g["name"] in ADMIN_GROUP_NAMES and g["gid"] in gids for g in procfs.groups(sysroot()))


def _events(params, results):
    hours = params.get("hours", 24)
    detailed = _is_admin(caller(params))
    since = time.time() - hours * 3600
    events = failed_logins(stdout(results))
    total = sum(e["count"] for e in events)
    by_source = Counter()
    for event in events:
        by_source[event["source"]] += event["count"]
    logins = {"total": total, "bySource": dict(by_source.most_common())}
    if detailed:
        by_user, by_remote = Counter(), Counter()
        for event in events:
            by_user[event["user"] or "(none)"] += event["count"]
            if event["remote"]:
                by_remote[event["remote"]] += event["count"]
        logins.update(byUser=dict(by_user.most_common(10)), byRemote=dict(by_remote.most_common(10)),
                      recent=events[-RECENT:])
    audit = broker_audit(since, detailed)
    firewall = firewall_drops()
    concerns = []
    if audit.get("chain") and not audit["chain"].get("ok"):
        concerns.append(f"The broker's audit log was altered at record {audit['chain'].get('brokenAt')}.")
    if by_source.get("ssh", 0) >= 10:
        concerns.append(f"{by_source['ssh']} failed SSH sign-ins in the last {hours} h.")
    local = total - by_source.get("ssh", 0)
    if local >= 5:
        concerns.append(f"{local} failed sign-ins on this computer itself in the last {hours} h.")
    return {"hours": hours, "scope": "all" if detailed else "counts", "failedLogins": logins, "broker": audit,
            "firewall": firewall, "concerns": concerns}


action(
    id="security.events", title="Summarize security events",
    description="Failed sign-ins (SSH, sudo, su, console, login screen, polkit) from the journal, requests the broker "
                "refused and whether its audit chain is intact, and packets dropped by nftables rules, over the last hours. "
                "No message text or parameters are returned; only administrators see names and addresses.",
    risk=Risk.READ, params=obj({"hours": {"type": "integer", "minimum": 1, "maximum": 168}}),
    needs=("journalctl",), category="security", timeout=60.0,
    build=lambda p: [["journalctl", "--no-pager", "-o", "json", f"--since=-{p.get('hours', 24)}h", "-n", str(MAX_ENTRIES)]
                     + [f"_COMM={name}" for name in SOURCES]],
    parse=_events,
    examples=("Has anyone tried to break in?", "Show failed logins", "Any security problems today?",
              "Did the firewall block anything?"),
)
