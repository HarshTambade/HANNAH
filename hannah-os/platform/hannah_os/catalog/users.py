"""Local user accounts: list, create, delete."""
from __future__ import annotations

import os

from ..actions import Risk, action
from ..schema import obj
from ..state import procfs, under
from .common import caller, sysroot, verified

USERNAME = {"type": "string", "pattern": r"[a-z_][a-z0-9_-]{0,31}"}
FULL_NAME = {"type": "string", "maxLength": 64, "pattern": r"[^:,=\x00-\x1f\x7f]*"}
ADMIN_GROUPS = ("sudo", "admin")
FIRST_UID, LAST_UID = 1000, 60000
RESERVED = {
    "root", "daemon", "bin", "sys", "sync", "games", "man", "lp", "mail", "news", "uucp", "proxy", "www-data", "backup",
    "list", "irc", "gnats", "nobody", "nogroup", "messagebus", "syslog", "adm", "sudo", "admin", "wheel", "staff",
    "users", "polkitd", "avahi", "colord", "gdm", "geoclue", "pulse", "rtkit", "sshd", "tss", "uuidd", "dnsmasq",
    "hannah", "hannah-admin", "hannah-broker", "operator", "dialout", "plugdev", "video", "audio", "input", "render",
}


def _accounts():
    root = sysroot()
    people = procfs.passwd(root)
    groups = procfs.groups(root)
    admin_gids = {g["gid"] for g in groups if g["name"] in ADMIN_GROUPS}
    admin_members = {m for g in groups if g["name"] in ADMIN_GROUPS for m in g["members"]}
    return people, groups, admin_gids, admin_members


def _is_admin(entry, admin_gids, admin_members) -> bool:
    return entry["name"] in admin_members or entry["gid"] in admin_gids


def _list(_params, _results):
    people, groups, admin_gids, admin_members = _accounts()
    out = []
    for entry in people:
        if not FIRST_UID <= entry["uid"] <= LAST_UID:
            continue
        member_of = sorted(g["name"] for g in groups if entry["name"] in g["members"] or g["gid"] == entry["gid"])
        out.append({"username": entry["name"], "uid": entry["uid"], "fullName": entry["gecos"].split(",")[0] or None,
                    "home": entry["home"], "shell": entry["shell"], "admin": _is_admin(entry, admin_gids, admin_members),
                    "groups": member_of})
    reason = None if people else "/etc/passwd couldn't be read."
    return {"users": out, "reason": reason}


action(
    id="users.list", title="List user accounts",
    description="The people who can sign in (uid 1000-60000), their full names, home folders, groups and who is an administrator.",
    risk=Risk.READ, params=obj({}), build=lambda p: [], category="users", parse=_list,
    examples=("Who has an account on this computer?", "List the users", "Who are the administrators?"),
)


def _create_check(params):
    name = params["username"]
    if name in RESERVED or name.startswith(("systemd-", "_")):
        return [f"{name!r} is a name the system uses; pick another."]
    people, groups, _, _ = _accounts()
    if any(e["name"] == name for e in people):
        return [f"There is already an account called {name!r}."]
    if any(g["name"] == name for g in groups):
        return [f"There is already a group called {name!r}; pick another name."]
    return []


def _create_argv(params):
    argv = ["useradd", "--create-home", "--user-group", "--shell", "/bin/bash"]
    if params.get("full_name"):
        argv += ["--comment", params["full_name"]]
    commands = [argv + [params["username"]]]
    group_names = {g["name"] for g in procfs.groups(sysroot())}
    extra = []
    if params.get("admin"):
        extra.append("sudo")
    if "hannah" in group_names:
        extra.append("hannah")  # so the new person can use HANNAH (the broker's socket group)
    if extra:
        commands.append(["usermod", "--append", "--groups", ",".join(extra), params["username"]])
    return commands


def _created(params, _parsed):
    people, _, admin_gids, admin_members = _accounts()
    entry = next((e for e in people if e["name"] == params["username"]), None)
    if entry is None:
        return verified(False, f"No account {params['username']!r} in /etc/passwd after useradd.")
    home_ok = os.path.isdir(under(sysroot(), entry["home"]))
    admin_ok = _is_admin(entry, admin_gids, admin_members) == bool(params.get("admin"))
    detail = (f"{entry['name']} exists (uid {entry['uid']}, home {entry['home']}{'' if home_ok else ' missing'}"
              f"{', administrator' if params.get('admin') else ''}). It has no password yet: set one with 'sudo passwd {entry['name']}'.")
    return verified(home_ok and admin_ok, detail, {"uid": entry["uid"], "home": entry["home"], "homeExists": home_ok,
                                                   "admin": _is_admin(entry, admin_gids, admin_members)})


action(
    id="users.create", title="Create a user account",
    description="Add a person with a home folder, their own group and bash, optionally as an administrator (sudo). "
                "The account has no password until one is set.",
    risk=Risk.PRIVILEGED,
    params=obj({"username": USERNAME, "full_name": FULL_NAME, "admin": {"type": "boolean"}}, ("username",)),
    build=_create_argv, needs=("useradd", "usermod"), category="users", extra_check=_create_check, verify=_created,
    examples=("Create an account for Priya", "Add a user called sam who is an administrator", "Make a new login for my kid"),
)


def _delete_check(params):
    name = params["username"]
    people, _, admin_gids, admin_members = _accounts()
    entry = next((e for e in people if e["name"] == name), None)
    if entry is None:
        return [f"There is no account called {name!r}."]
    if entry["uid"] == 0 or name == "root":
        return ["root is never removed."]
    if not FIRST_UID <= entry["uid"] <= LAST_UID:
        return [f"{name!r} is a system account (uid {entry['uid']}), not a person; HANNAH doesn't remove those."]
    if entry["uid"] == caller(params)["uid"]:
        return ["You can't remove your own account while you're using it."]
    if _is_admin(entry, admin_gids, admin_members):
        others = [e for e in people if e["name"] != name and FIRST_UID <= e["uid"] <= LAST_UID
                  and _is_admin(e, admin_gids, admin_members)]
        if not others:
            return [f"{name!r} is the last administrator; make someone else an administrator first."]
    return []


def _delete_argv(params):
    return [["userdel"] + (["--remove"] if params.get("remove_home") else []) + [params["username"]]]


def _deleted(params, _parsed):
    people = procfs.passwd(sysroot())
    gone = not any(e["name"] == params["username"] for e in people)
    return verified(gone, f"{params['username']} {'is gone from' if gone else 'is still in'} /etc/passwd.", {"removed": gone})


action(
    id="users.delete", title="Remove a user account",
    description="Remove a person's account, and with remove_home their home folder and mail spool. This can't be undone.",
    risk=Risk.DESTRUCTIVE,
    params=obj({"username": USERNAME, "remove_home": {"type": "boolean"}}, ("username",)),
    build=_delete_argv, needs=("userdel",), category="users", extra_check=_delete_check, verify=_deleted,
    reversible=False,
    examples=("Delete the guest account", "Remove the user sam and their files"),
)


# ---- group membership, from a fixed list --------------------------------------------------------

GROUP_ALLOWLIST = ("sudo", "adm", "dialout", "video", "audio", "plugdev", "docker", "lpadmin")
GROUP_MEANING = {"sudo": "administrator", "adm": "read system logs", "dialout": "serial ports", "video": "cameras and GPU",
                 "audio": "sound devices", "plugdev": "removable devices", "docker": "Docker, root-equivalent",
                 "lpadmin": "manage printers"}
GROUP_LIST = {"type": "array", "items": {"type": "string", "enum": list(GROUP_ALLOWLIST)}, "maxItems": len(GROUP_ALLOWLIST)}


def _members(groups, name: str, entry: dict) -> set:
    return {g["name"] for g in groups if name in g["members"] or g["gid"] == entry["gid"]}


def _set_groups_check(params):
    name = params["username"]
    add, remove = params.get("add") or [], params.get("remove") or []
    if not add and not remove:
        return ["Say which groups to add the person to or remove them from."]
    errors = []
    for label, items in (("add", add), ("remove", remove)):
        if len(set(items)) != len(items):
            errors.append(f"A group is listed twice in {label}.")
    both = sorted(set(add) & set(remove))
    if both:
        errors.append(f"{', '.join(both)} can't be both added and removed.")
    people, groups, admin_gids, admin_members = _accounts()
    entry = next((e for e in people if e["name"] == name), None)
    if entry is None:
        return errors + [f"There is no account called {name!r}."]
    if not FIRST_UID <= entry["uid"] <= LAST_UID:
        return errors + [f"{name!r} is a system account (uid {entry['uid']}); HANNAH only changes people's groups."]
    present = {g["name"]: g for g in groups}
    for group in add + remove:
        if group not in present:
            errors.append(f"There is no {group!r} group on this computer" + (" (Docker isn't installed)." if group == "docker" else "."))
        elif group in remove and present[group]["gid"] == entry["gid"]:
            errors.append(f"{group} is {name}'s primary group, so they can't be removed from it.")
    if "sudo" in remove and _is_admin(entry, admin_gids, admin_members):
        if entry["uid"] == caller(params)["uid"]:
            errors.append("You can't remove your own administrator rights; another administrator has to.")
        others = [e for e in people if e["name"] != name and FIRST_UID <= e["uid"] <= LAST_UID
                  and _is_admin(e, admin_gids, admin_members)]
        if not others:
            errors.append(f"{name!r} is the last administrator; make someone else an administrator first.")
    return errors


def _set_groups_argv(params):
    name = params["username"]
    people, groups, _, _ = _accounts()
    entry = next(e for e in people if e["name"] == name)
    current = _members(groups, name, entry)
    commands = []
    to_add = [g for g in params.get("add") or [] if g not in current]
    if to_add:
        commands.append(["usermod", "--append", "--groups", ",".join(to_add), name])
    for group in params.get("remove") or []:
        if group in current:
            commands.append(["gpasswd", "--delete", name, group])
    return commands


def _set_groups_verify(params, _parsed):
    name = params["username"]
    people, groups, _, _ = _accounts()
    entry = next((e for e in people if e["name"] == name), None)
    if entry is None:
        return verified(False, f"{name} is no longer in /etc/passwd.")
    current = _members(groups, name, entry)
    missing = [g for g in params.get("add") or [] if g not in current]
    still = [g for g in params.get("remove") or [] if g in current]
    managed = sorted(g for g in current if g in GROUP_ALLOWLIST)
    detail = f"{name} is in: {', '.join(managed) or 'none of the managed groups'}."
    if missing:
        detail += f" Not added: {', '.join(missing)}."
    if still:
        detail += f" Still in: {', '.join(still)}."
    detail += " Group changes apply from their next sign-in."
    return verified(not missing and not still, detail, {"groups": managed, "missing": missing, "notRemoved": still})


action(
    id="users.set_groups", title="Change a person's groups",
    description="Add a person to, or remove them from, groups on a fixed list: "
                + ", ".join(f"{g} ({GROUP_MEANING[g]})" for g in GROUP_ALLOWLIST)
                + ". Other groups are never touched. /etc/group is read back to confirm.",
    risk=Risk.PRIVILEGED,
    params=obj({"username": USERNAME, "add": GROUP_LIST, "remove": GROUP_LIST}, ("username",)),
    needs=("usermod", "gpasswd"), category="users", extra_check=_set_groups_check,
    build=_set_groups_argv, verify=_set_groups_verify,
    examples=("Let priya use serial ports", "Add sam to the dialout and video groups", "Make guest an administrator",
              "Remove alex from the docker group"),
)
