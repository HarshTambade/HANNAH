"""Actions for recovery: status, rollback to a known-good boot entry, and factory reset (see hannah_os/recovery.py)."""
from __future__ import annotations

import os
from typing import List

from .. import recovery, syscmd, updates
from ..actions import Risk, Verification, action
from ..schema import obj

BOOTCTL_LIST = ["bootctl", "--no-pager", "--json=short", "list"]
BOOTCTL_STATUS = ["bootctl", "--no-pager", "status"]


def _entries() -> tuple:
    result = syscmd.runner().run(BOOTCTL_LIST, timeout=30)
    if result.returncode != 0:
        return None, (result.stderr or "bootctl list failed").strip()[:300]
    try:
        return recovery.parse_bootctl_list(result.stdout), None
    except ValueError as error:
        return None, str(error)


def _find(results, prefix):
    return next((r for r in results if r.argv[:len(prefix)] == prefix), None)


def parse_status(params: dict, results) -> dict:
    run = syscmd.runner()
    edition = updates.read_edition()
    out: dict = {"imageBased": bool(edition.get("image_based")), "problems": []}
    listing = _find(results, BOOTCTL_LIST)
    status = _find(results, BOOTCTL_STATUS)
    try:
        entries = recovery.parse_bootctl_list(listing.stdout) if listing and listing.returncode == 0 else []
    except ValueError as error:
        entries = []
        out["problems"].append(str(error))
    out["bootLoader"] = recovery.parse_bootctl_status(status.stdout) if status and status.stdout else None
    out["entries"] = entries
    out["current"] = next((e["id"] for e in entries if e["isSelected"]), None)
    out["default"] = next((e["id"] for e in entries if e["isDefault"]), None)
    out["bad"] = [e["id"] for e in entries if e["state"] == "bad"]
    out["triesPending"] = [{"id": e["id"], "triesLeft": e["triesLeft"], "triesDone": e["triesDone"]} for e in entries if e["state"] == "indeterminate"]
    target, problem = recovery.rollback_target(entries)
    out["rollbackTo"] = target["id"] if target else None
    out["rollbackProblem"] = problem
    if out["imageBased"]:
        listing = run.run(["systemd-sysupdate", "--offline", "--json=short", "list"], timeout=60)
        try:
            versions = updates.parse_sysupdate_list(listing.stdout) if listing.returncode == 0 else None
        except ValueError:
            versions = None
        running = updates.os_release().get("IMAGE_VERSION") or edition.get("version")
        if versions:
            others = [v for v in versions["versions"] if v != running]
            out["slots"] = {"running": running, "newestInstalled": versions["current"], "other": others[0] if others else None,
                            "installed": versions["versions"]}
    state = run.run(["systemctl", "is-system-running"], timeout=15)
    out["system"] = state.stdout.strip() or "unknown"   # running | degraded | starting | ... (exit status 1 is an answer here)
    out["lastBoot"] = recovery.read_last_boot()
    out["recoveryTarget"] = any(os.path.exists(os.path.join(d, "rescue.target")) for d in ("/usr/lib/systemd/system", "/lib/systemd/system"))
    out["recoveryEntry"] = next((e["id"] for e in entries if "recovery" in e["id"].lower()), None)
    reset = run.run([recovery.FACTORY_RESET_TOOL, "status"], timeout=15)
    out["factoryReset"] = {0: "not requested", 10: "running", 11: "pending"}.get(reset.returncode, "unsupported")
    out["layout"] = recovery.LAYOUT
    return out


action(
    id="recovery.status", title="Recovery status",
    description="Boot entries with their boot-counting state, which one is running and which is the default, the A/B slots, whether the last boot was good, and what rollback would choose.",
    risk=Risk.READ, runs_as="caller", params=obj({}), build=lambda p: [list(BOOTCTL_STATUS), list(BOOTCTL_LIST)],
    parse=parse_status, needs=("bootctl",), category="recovery",
    examples=("did the last update boot", "can I roll back"),
)


ROLLBACK_PARAMS = obj({"entry": {"type": "string", "pattern": recovery.ENTRY_ID}, "oneshot": {"type": "boolean"}})


def _choose(params: dict):
    entries, problem = _entries()
    if entries is None:
        return None, problem
    return recovery.rollback_target(entries, params.get("entry"))


def _rollback_check(params: dict) -> List[str]:
    target, problem = _choose(params)
    return [problem] if target is None else []


def build_rollback(params: dict) -> List[List[str]]:
    target, problem = _choose(params)
    if target is None:
        raise ValueError(problem)
    return [["bootctl", "set-oneshot" if params.get("oneshot") else "set-default", target["id"]]]


def verify_rollback(params: dict, parsed) -> Verification:
    entry_id = parsed["entry"]
    if params.get("oneshot"):
        value = recovery.read_loader_variable("LoaderEntryOneShot")
        return Verification(value == entry_id, f"The next boot starts {entry_id}." if value == entry_id
                            else f"The one-time boot entry is {value!r}, not {entry_id}.", value)
    entries, problem = _entries()
    default = next((e["id"] for e in entries or [] if e["isDefault"]), None)
    return Verification(default == entry_id, f"{entry_id} is now the default boot entry; restart to use it." if default == entry_id
                        else f"The default boot entry is {default!r} ({problem or 'bootctl didn’t take the change'}).", default)


action(
    id="recovery.rollback", title="Go back to the previous version",
    description="Make the newest boot entry that is known to work (other than the running one) the default, or only for the next boot. Your files are not touched.",
    risk=Risk.PRIVILEGED, params=ROLLBACK_PARAMS, extra_check=_rollback_check, build=build_rollback,
    parse=lambda p, results: {"entry": results[-1].argv[-1], "how": results[-1].argv[1]} if results else {"entry": None},
    verify=verify_rollback, needs=("bootctl",), category="recovery", reversible=True,
    examples=("roll back the update", "boot the previous version"),
)


def _reset_check(params: dict) -> List[str]:
    if params.get("confirm_text") != recovery.FACTORY_RESET_PHRASE:
        return [f'Type "{recovery.FACTORY_RESET_PHRASE}" to confirm a factory reset.']
    if not updates.read_edition().get("image_based"):
        return ["Factory reset needs an image-based edition: a package-based install has no factory partitions to restore."]
    return []


def build_reset(params: dict) -> List[List[str]]:
    argvs = [["systemctl", "start", "factory-reset.target"]]
    if params.get("reboot"):
        argvs.append(["systemctl", "reboot"])
    return argvs


def verify_reset(params: dict, parsed) -> Verification:
    result = syscmd.runner().run([recovery.FACTORY_RESET_TOOL, "status"], timeout=15)
    pending = result.returncode in (10, 11)
    return Verification(pending, "A factory reset will run on the next boot: the var partition (your files, settings and apps) will be erased." if pending
                        else "No factory reset is pending.", {"exit": result.returncode, "state": result.stdout.strip()})


action(
    id="recovery.factory_reset", title="Factory reset",
    description="Erase all user data, settings and apps (the var partition, including /home) on the next boot and start over with the image's defaults. Needs the typed confirmation.",
    risk=Risk.DESTRUCTIVE, reversible=False,
    params=obj({"confirm_text": {"type": "string", "const": recovery.FACTORY_RESET_PHRASE}, "reboot": {"type": "boolean"}}, ("confirm_text",)),
    extra_check=_reset_check, build=build_reset, parse=lambda p, results: {"commands": [r.argv for r in results]},
    verify=verify_reset, needs=("systemctl", recovery.FACTORY_RESET_TOOL), category="recovery",
    examples=("factory reset this computer", "erase everything and start over"),
)
