"""Actions for operating-system updates: check, status and apply (methods: hannah_os/updates.py)."""
from __future__ import annotations

from typing import List

from .. import syscmd, updates
from ..actions import Risk, Verification, action
from ..apps.sources import parse_apt_simulation
from ..schema import obj
from .apps import DPKG_CONF, apt

SYSUPDATE = "systemd-sysupdate"
APT_SIMULATE = ["apt-get", "-s", "-o", "Debug::NoLocking=1", *DPKG_CONF, "full-upgrade"]
SNAP_REFRESH_LIST = ["snap", "refresh", "--list"]
FLATPAK_UPDATES = ["flatpak", "remote-ls", "--updates", "--columns=application,version,branch,origin"]


def _app_checks() -> List[List[str]]:
    run = syscmd.runner()
    argvs = []
    if run.which("snap"):
        argvs.append(list(SNAP_REFRESH_LIST))
    if run.which("flatpak"):
        argvs.append(list(FLATPAK_UPDATES))
    return argvs


def build_check(params: dict) -> List[List[str]]:
    if updates.method() == "image":
        argvs = [[SYSUPDATE, "--json=short", "check-new"], [SYSUPDATE, "--json=short", "list"]]
    else:
        argvs = [["apt", "list", "--upgradable"], list(APT_SIMULATE)]
    return argvs + _app_checks()


def _find(results, prefix):
    for result in results:
        if result.argv[:len(prefix)] == prefix:
            return result
    return None


def parse_check(params: dict, results) -> dict:
    edition = updates.read_edition()
    out = {"method": updates.method(edition), "edition": edition, "os": {}, "snaps": [], "flatpaks": [], "problems": []}
    if out["method"] == "image":
        check = _find(results, [SYSUPDATE, "--json=short", "check-new"])
        listing = _find(results, [SYSUPDATE, "--json=short", "list"])
        try:
            available = updates.parse_sysupdate_check_new(check.stdout) if check and check.returncode == 0 else None
            versions = updates.parse_sysupdate_list(listing.stdout) if listing and listing.returncode == 0 else {"current": None, "versions": []}
        except ValueError as error:
            available, versions = None, {"current": None, "versions": []}
            out["problems"].append(f"systemd-sysupdate's answer couldn't be read: {error}")
        if check is None or check.returncode != 0:
            out["problems"].append(((check.stderr if check else "") or "systemd-sysupdate check-new failed").strip()[:300])
        running = updates.os_release().get("IMAGE_VERSION") or edition.get("version")
        out["os"] = {"running": running, "installed": versions["current"], "available": available,
                     "versions": versions["versions"], "updateAvailable": bool(available)}
    else:
        listing = _find(results, ["apt", "list", "--upgradable"])
        simulation = _find(results, APT_SIMULATE)
        upgradable = updates.parse_apt_upgradable(listing.stdout) if listing and listing.returncode == 0 else []
        plan = parse_apt_simulation(simulation.stdout) if simulation and simulation.returncode == 0 else {"install": [], "remove": [], "upgrade": []}
        if simulation is not None and simulation.returncode != 0:
            out["problems"].append((simulation.stderr or "apt-get -s full-upgrade failed").strip()[:300])
        out["os"] = {"upgradable": upgradable, "security": sum(1 for row in upgradable if row["security"]),
                     "newPackages": [row["id"] for row in plan["install"]], "removals": [row["id"] for row in plan["remove"]],
                     "listsAgeSeconds": updates.apt_lists_age(), "updateAvailable": bool(upgradable or plan["upgrade"])}
    snaps = _find(results, SNAP_REFRESH_LIST)
    if snaps is not None and snaps.returncode == 0:
        out["snaps"] = updates.parse_snap_refresh_list(snaps.stdout)
    flatpaks = _find(results, FLATPAK_UPDATES)
    if flatpaks is not None and flatpaks.returncode == 0:
        out["flatpaks"] = updates.parse_flatpak_updates(flatpaks.stdout)
    out["updateAvailable"] = bool(out["os"].get("updateAvailable") or out["snaps"] or out["flatpaks"])
    return out


action(
    id="updates.check", title="Check for updates",
    description="What updates are available: the OS image (systemd-sysupdate) or deb packages (apt), plus snaps and Flatpaks.",
    risk=Risk.READ, runs_as="caller", params=obj({}), build=build_check, parse=parse_check, category="updates", timeout=300,
    examples=("are there updates", "is my system up to date"),
)


def build_status(params: dict) -> List[List[str]]:
    return [[SYSUPDATE, "--offline", "--json=short", "list"]] if updates.method() == "image" else []


def parse_status(params: dict, results) -> dict:
    edition = updates.read_edition()
    release = updates.os_release()
    out = {"method": updates.method(edition), "edition": edition, "osRelease": {k: release.get(k) for k in ("PRETTY_NAME", "VERSION_ID", "IMAGE_ID", "IMAGE_VERSION")}}
    if out["method"] == "image":
        listing = _find(results, [SYSUPDATE, "--offline", "--json=short", "list"])
        versions = updates.parse_sysupdate_list(listing.stdout) if listing and listing.returncode == 0 else {"current": None, "versions": []}
        running = release.get("IMAGE_VERSION") or edition.get("version")
        out.update(running=running, installed=versions["current"], versions=versions["versions"],
                   rebootRequired=updates.newer(versions["current"], running))
    else:
        reboot = updates.reboot_required_apt()
        out.update(rebootRequired=reboot["required"], rebootPackages=reboot["packages"], listsAgeSeconds=updates.apt_lists_age())
    return out


action(
    id="updates.status", title="Update status",
    description="Which update method this system uses, what is running, and whether a reboot is needed to finish an update.",
    risk=Risk.READ, runs_as="caller", params=obj({}), build=build_status, parse=parse_status, category="updates",
    examples=("do I need to reboot", "is an update waiting to finish"),
)


def build_apply(params: dict) -> List[List[str]]:
    run = syscmd.runner()
    if updates.method() == "image":
        argvs = [[SYSUPDATE, "update"]]
    else:
        argvs = [apt("-q", "update"), apt("-y", *DPKG_CONF, "full-upgrade")]
    if params.get("apps", True):
        if run.which("snap"):
            argvs.append(["snap", "refresh"])
        if run.which("flatpak"):
            argvs.append(["flatpak", "update", "-y", "--noninteractive", "--system"])
    return argvs


def parse_apply(params: dict, results) -> dict:
    return {"method": updates.method(), "commands": [r.argv for r in results], "returncodes": [r.returncode for r in results]}


def verify_apply(params: dict, parsed: dict) -> Verification:
    run = syscmd.runner()
    if parsed["method"] == "image":
        check = run.run([SYSUPDATE, "--json=short", "check-new"], timeout=300)
        listing = run.run([SYSUPDATE, "--offline", "--json=short", "list"], timeout=120)
        try:
            available = updates.parse_sysupdate_check_new(check.stdout) if check.returncode == 0 else "unknown"
            installed = updates.parse_sysupdate_list(listing.stdout)["current"] if listing.returncode == 0 else None
        except ValueError:
            available, installed = "unknown", None
        running = updates.os_release().get("IMAGE_VERSION") or updates.read_edition().get("version")
        reboot = updates.newer(installed, running)
        observed = {"installed": installed, "running": running, "stillAvailable": available, "rebootRequired": reboot}
        if available is None:
            return Verification(True, f"Version {installed} is installed{'; restart to start using it' if reboot else ''}.", observed)
        return Verification(False, f"A newer version ({available}) is still not installed.", observed)
    simulation = run.run(list(APT_SIMULATE), timeout=300)
    plan = parse_apt_simulation(simulation.stdout) if simulation.returncode == 0 else None
    reboot = updates.reboot_required_apt()
    observed = {"pending": None if plan is None else [row["id"] for row in plan["upgrade"]], "rebootRequired": reboot["required"],
                "rebootPackages": reboot["packages"]}
    if plan is None:
        return Verification(False, "apt couldn't say whether anything is left to upgrade.", observed)
    if plan["upgrade"]:
        return Verification(False, f"{len(plan['upgrade'])} package(s) still have upgrades.", observed)
    return Verification(True, "Every package is up to date" + ("; restart to finish." if reboot["required"] else "."), observed)


action(
    id="updates.apply", title="Install updates",
    description="Install the new OS image with systemd-sysupdate (it starts on the next boot, with automatic fallback), or upgrade every deb package; then snaps and Flatpaks.",
    risk=Risk.PRIVILEGED, params=obj({"apps": {"type": "boolean"}}), build=build_apply, parse=parse_apply, verify=verify_apply,
    category="updates", timeout=3600, reversible=True,
    examples=("install updates", "update the system"),
)
