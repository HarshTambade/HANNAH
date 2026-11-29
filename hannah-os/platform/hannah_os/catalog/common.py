"""Helpers shared by the catalog modules.

The caller
----------
An action's build/parse/verify/extra_check receive only params. When the
broker runs an action it validates the params against the schema first and
then passes a copy with one extra key, CALLER_KEY ("_caller"), holding the
kernel-identified caller: {uid, gid, user, home, groups}. A client can't set
it (the schema rejects unknown keys before it is added). When the registry is
used outside the broker (the planner checking a step), there is no "_caller"
and the current process's user is used, which for the per-user Intelligence
Service is that same user.

Secrets
-------
A parameter marked `"secret": true` in its schema is redacted from the audit
log and the journal. A secret that a tool must read is passed as a SecretFile:
an argv element the broker replaces with the path of a 0600 file it writes
just before the command and deletes right after, so the secret is never in any
process's argv.
"""
from __future__ import annotations

import os
import pwd
from typing import Any, List, Optional, Sequence, Tuple

from ..actions import CommandResult, Verification

CALLER_KEY = "_caller"
SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def sysroot() -> str:
    """Where /proc, /sys, /dev and /etc are read from: "/" except in tests and development."""
    return os.environ.get("HANNAH_OS_SYSROOT", "/")


class SecretFile(str):
    """An argv placeholder for a secret the tool reads from a file (see the module docstring)."""

    def __new__(cls, content: str, name: str = "secret"):
        item = super().__new__(cls, f"<secret-file:{name}>")
        item.content = content
        return item


def caller(params: dict) -> dict:
    found = params.get(CALLER_KEY) if isinstance(params, dict) else None
    if isinstance(found, dict):
        return found
    uid = os.getuid()
    try:
        entry = pwd.getpwuid(uid)
        user, home, gid = entry.pw_name, entry.pw_dir, entry.pw_gid
    except KeyError:
        user, home, gid = str(uid), os.path.expanduser("~"), os.getgid()
    return {"uid": uid, "gid": gid, "user": user, "home": home, "groups": sorted(set(os.getgroups()) | {gid})}


def public(params: dict) -> dict:
    """The params without the broker's caller key."""
    return {key: value for key, value in params.items() if key != CALLER_KEY}


def stdout(results: Sequence[CommandResult], index: int = -1) -> str:
    try:
        return results[index].stdout
    except IndexError:
        return ""


def verified(ok: bool, detail: str, observed: Any = None) -> Verification:
    return Verification(verified=bool(ok), detail=detail, observed=observed)


def resolve_in_home(path: str, home: str, must_exist: bool = False) -> Tuple[Optional[str], Optional[str]]:
    """(resolved path, None) when `path` is inside `home` after resolving symlinks, else (None, why).

    Relative paths are taken from the home directory. '..' is refused outright,
    even when it would stay inside, so the plan shows exactly the path used.
    """
    if not home:
        return None, "Your account has no home folder, so no file action can run."
    if not isinstance(path, str) or not path or "\0" in path:
        return None, "The path is empty or not text."
    if ".." in path.replace("\\", "/").split("/"):
        return None, f"{path!r} contains '..'; give the path without it."
    home_real = os.path.realpath(home)
    candidate = path if os.path.isabs(path) else os.path.join(home_real, path)
    real = os.path.realpath(candidate)

    def inside(item: str) -> bool:
        return item == home_real or item.startswith(home_real.rstrip("/") + "/")

    if not inside(real):
        via_link = inside(os.path.normpath(candidate)) or inside(os.path.normpath(os.path.join(home, path)))
        return None, f"{path!r} is outside your home folder ({home})" + (" through a symbolic link." if via_link else ".")
    if must_exist and not os.path.lexists(real):
        return None, f"{path!r} doesn't exist."
    return real, None


def lines(text: str) -> List[str]:
    return [line for line in text.splitlines() if line.strip()]
