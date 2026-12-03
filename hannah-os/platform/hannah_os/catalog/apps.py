"""Actions for applications: list, search, info, launch, install, remove and update (deb via apt, snap, Flatpak).

Installing and removing go to the system: apt with DEBIAN_FRONTEND=noninteractive
and no recommended extras, snaps through snapd, Flatpaks system-wide from
Flathub. "Done" means the package was looked up again afterwards and is (or is
no longer) there. Removing refuses anything apps/protect.py protects.

Installing refuses an unverified source (apps/sources.py): a deb whose
candidate version would come from a PPA or any repository that isn't an
official archive, or a "flathub" remote configured with some other URL. For a
deb the check covers the named package and every package `apt-get -s install`
says it would install or upgrade with it. The check runs when the plan is
checked, against the package index as it is then; the install step refreshes
the index first, so a repository added or changed in between is not seen by it.

apps.info describes one package (apps/info.py) before it is installed, opened
or removed: version, origin, size, licence and, for a Flatpak, its sandbox
permissions. The Intelligence Service attaches that to install and remove
steps so the approval card shows the source and the permissions.

apps.launch is described here so every planner sees it, but it is
runs_as="never" for the broker: the Intelligence Service runs it in the
person's own session (apps/launch.py says why).
"""
from __future__ import annotations

import json
import sys
from typing import Dict, List

from .. import syscmd
from ..actions import Risk, Verification, action
from ..apps import launch, sources
from ..apps.protect import removal_problems
from ..schema import obj

SOURCES = ["apt", "snap", "flatpak"]
SOURCE_TOOL = {"apt": "apt-get", "snap": "snap", "flatpak": "flatpak"}
FLATHUB = "flathub"
ANY_ID = f"{sources.APT_ID}|{sources.SNAP_ID}|{sources.FLATPAK_ID}"
DPKG_CONF = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]


def apt(*args: str) -> List[str]:
    """apt-get, never asking a question (debconf answers with defaults, kept config files stay)."""
    return ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", *args]


def _available(source: str) -> bool:
    return syscmd.runner().which(SOURCE_TOOL[source]) is not None


def _by_tool(results) -> Dict[str, object]:
    out = {}
    for result in results:
        argv = result.argv
        tool = argv[2] if argv[:1] == ["env"] and len(argv) > 2 else argv[0]
        out.setdefault(tool, result)
    return out


def _id_check(params: dict) -> List[str]:
    problem = sources.id_problem(params["source"], params["id"])
    return [problem] if problem else []


def source_problems(source: str, package_id: str, runner=None) -> List[str]:
    """Refuse an unverified source: a deb from a PPA or another unofficial archive, or a hijacked flathub remote.

    Asked of the tools on this system when there are any; with no apt-cache (or no flatpak) there is
    nothing to install from, and the install itself reports that."""
    run = runner or syscmd.runner()
    if source == "apt" and run.which("apt-cache"):
        result = run.run(sources.apt_policy_argv(package_id), timeout=60)
        if result.returncode != 0:
            return [f"apt can't say where {package_id} would come from: {(result.stderr or result.stdout).strip()[:300]}"]
        problem = sources.apt_source_problem(package_id, sources.parse_apt_policy(result.stdout))
        return [problem] if problem else _apt_dependency_problems(package_id, run)
    if source == "flatpak" and run.which("flatpak"):
        result = run.run(sources.FLATPAK_REMOTES, timeout=30)
        remotes = sources.parse_flatpak_remotes(result.stdout) if result.returncode == 0 else {}
        problem = sources.flatpak_remote_problem(FLATHUB, remotes)
        return [problem] if problem else []
    return []


MAX_DEPENDENCIES = 2000


def _apt_dependency_problems(package_id: str, run) -> List[str]:
    """Every other package apt would install or upgrade alongside package_id must come from a verified source too."""
    if not run.which("apt-get"):
        return []
    sim = run.run(sources.apt_simulate_install_argv(package_id), timeout=120)
    if sim.returncode != 0:
        return [f"apt can't work out what installing {package_id} would bring with it: {(sim.stderr or sim.stdout).strip()[-300:]}"]
    planned = sources.parse_apt_simulation(sim.stdout)
    deps = sorted({row["id"] for row in planned["install"] + planned["upgrade"]} - {package_id})
    if not deps:
        return []
    if len(deps) > MAX_DEPENDENCIES:
        return [f"Installing {package_id} would bring {len(deps)} other packages; HANNAH checks the source of at most {MAX_DEPENDENCIES}."]
    result = run.run(["apt-cache", "policy", "--", *deps], timeout=120)
    if result.returncode != 0:
        return [f"apt can't say where {package_id}'s dependencies would come from: {(result.stderr or result.stdout).strip()[:300]}"]
    policies = sources.parse_apt_policies(result.stdout)
    problems = []
    for dep in deps:
        policy = policies.get(dep)
        problem = (f"apt can't say where {dep} would come from." if policy is None else sources.apt_source_problem(dep, policy))
        if problem:
            problems.append(f"{package_id} needs {dep}: {problem}")
    return problems


def _install_check(params: dict) -> List[str]:
    return _id_check(params) or source_problems(params["source"], params["id"])


def is_installed(source: str, package_id: str, runner=None) -> bool:
    run = runner or syscmd.runner()
    if source == "apt":
        result = run.run(sources.dpkg_status_argv(package_id), timeout=30)
        rows = sources.parse_dpkg(result.stdout, installed_only=False) if result.returncode == 0 else []
        return bool(rows) and rows[0]["installed"] and rows[0]["status"].startswith("ii")
    if source == "snap":
        result = run.run(["snap", "list", "--unicode=never", "--", package_id], timeout=30)
        return result.returncode == 0 and any(row["id"] == package_id for row in sources.parse_snap_list(result.stdout))
    result = run.run(["flatpak", "info", "--system", package_id], timeout=30)
    return result.returncode == 0


# ---------------------------------------------------------------- apps.list

APPS_CLI = [sys.executable, "-m", "hannah_os.apps"]


def parse_list(params: dict, results) -> dict:
    """apps/__main__.py prints one JSON object: deb, snap, flatpak, desktop, skills, unavailable, counts."""
    last = results[-1] if results else None
    if last is None or last.returncode != 0:
        return {"error": ((last.stderr if last else "") or "listing applications failed").strip()[-300:]}
    found = json.loads(last.stdout)
    if params.get("desktop") is False:
        found["desktop"] = []
        found["counts"]["desktop"] = 0
    return found


action(
    id="apps.list", title="List installed applications",
    description="Installed deb packages, snaps, Flatpaks, the desktop entries that launch them (each linked to its package) and your HANNAH skills.",
    risk=Risk.READ, runs_as="caller", params=obj({"desktop": {"type": "boolean"}}), build=lambda p: [list(APPS_CLI)], parse=parse_list,
    category="apps", timeout=120,
    examples=("what apps are installed", "is firefox installed", "list my snaps"),
)


# ---------------------------------------------------------------- apps.search

def build_search(params: dict) -> List[List[str]]:
    query = params["query"]
    wanted = [params["source"]] if params.get("source") else SOURCES
    argvs = []
    for source in wanted:
        if source == "apt" and syscmd.runner().which("apt-cache"):
            argvs.append(["apt-cache", "search", "--names-only", query])
        elif source != "apt" and _available(source):
            argvs.append(["snap", "find", query] if source == "snap"
                         else ["flatpak", "search", f"--columns={sources.FLATPAK_SEARCH_COLUMNS}", query])
    return argvs


def parse_search(params: dict, results) -> dict:
    tools = _by_tool(results)
    out = {"query": params["query"], "results": [], "unavailable": {}}
    for tool, source, parser in (("apt-cache", "apt", sources.parse_apt_search), ("snap", "snap", sources.parse_snap_find),
                                 ("flatpak", "flatpak", sources.parse_flatpak_search)):
        if params.get("source") not in (None, source):
            continue
        result = tools.get(tool)
        if result is None:
            out["unavailable"][source] = f"{tool} isn't installed"
        elif result.returncode != 0:
            # `snap find` exits 1 with "No matching snaps" when nothing matched.
            if "No matching" not in (result.stderr + result.stdout):
                out["unavailable"][source] = (result.stderr or "").strip()[:300] or f"{tool} failed"
        else:
            out["results"] += parser(result.stdout)
    return out


action(
    id="apps.search", title="Search for applications",
    description="Search the apt archive (package names), the Snap Store and Flathub.",
    risk=Risk.READ, runs_as="caller",
    params=obj({"query": {"type": "string", "pattern": sources.SEARCH_QUERY}, "source": {"type": "string", "enum": SOURCES}}, ("query",)),
    build=build_search, parse=parse_search, category="apps", timeout=120,
    examples=("find a video editor", "is there a snap for vlc"),
)


# ---------------------------------------------------------------- apps.info

INFO_SOURCES = ["apt", "deb", "snap", "flatpak"]


def _info_check(params: dict) -> List[str]:
    problem = sources.id_problem("apt" if params["source"] == "deb" else params["source"], params["id"])
    return [problem] if problem else []


def build_info(params: dict) -> List[List[str]]:
    source = "apt" if params["source"] == "deb" else params["source"]
    return [[*APPS_CLI, "info", source, "--", params["id"]]]


def parse_info(params: dict, results) -> dict:
    last = results[-1] if results else None
    if last is None or last.returncode != 0:
        try:
            message = json.loads(last.stdout).get("error") if last is not None else None
        except (ValueError, AttributeError):
            message = None
        return {"error": (message or (last.stderr if last else "") or "reading the package failed").strip()[-300:]}
    return json.loads(last.stdout)


action(
    id="apps.info", title="Show an application's details",
    description="Version, where it comes from (and whether that source is verified), size, licence and, for a Flatpak, "
                "its sandbox permissions; for an installed snap, its connected interfaces.",
    risk=Risk.READ, runs_as="caller",
    params=obj({"source": {"type": "string", "enum": INFO_SOURCES}, "id": {"type": "string", "minLength": 2, "maxLength": 255, "pattern": ANY_ID}},
               ("source", "id")),
    build=build_info, parse=parse_info, extra_check=_info_check, category="apps", timeout=120,
    examples=("what permissions does gimp have", "where does vlc come from", "how big is the spotify flatpak"),
)


# ---------------------------------------------------------------- apps.launch

action(
    id="apps.launch", title="Open an application",
    description="Open an installed application by its desktop entry, in your own session, as you. Only an entry that is installed "
                "and shown in the launcher; never a command line. Run by your Intelligence Service, not the broker.",
    risk=Risk.USER, runs_as="never",
    params=obj({"desktop_id": {"type": "string", "pattern": launch.DESKTOP_ID, "maxLength": 210}}, ("desktop_id",)),
    build=lambda p: [launch.command(launch.resolve(p["desktop_id"])[0])] if launch.resolve(p["desktop_id"])[0] else [],
    extra_check=lambda p: [problem for problem in [launch.resolve(p["desktop_id"])[1]] if problem],
    category="apps", timeout=30, reversible=True,
    examples=("open firefox", "launch the text editor"),
)


# ---------------------------------------------------------------- apps.install

def build_install(params: dict) -> List[List[str]]:
    source, package_id = params["source"], params["id"]
    if source == "apt":
        return [apt("-q", "update"), apt("install", "-y", "--no-install-recommends", *DPKG_CONF, "--", package_id)]
    if source == "snap":
        return [["snap", "install", package_id]]
    return [["flatpak", "remote-add", "--system", "--if-not-exists", FLATHUB, "https://dl.flathub.org/repo/flathub.flatpakrepo"],
            ["flatpak", "install", "-y", "--noninteractive", "--system", FLATHUB, package_id]]


def parse_change(params: dict, results) -> dict:
    return {"source": params["source"], "id": params["id"], "commands": [r.argv for r in results],
            "returncodes": [r.returncode for r in results]}


def verify_installed(params: dict, _parsed) -> Verification:
    present = is_installed(params["source"], params["id"])
    return Verification(present, f"{params['id']} is {'installed' if present else 'not installed'} ({params['source']}).", present)


def verify_removed(params: dict, _parsed) -> Verification:
    present = is_installed(params["source"], params["id"])
    return Verification(not present, f"{params['id']} is {'still installed' if present else 'no longer installed'} ({params['source']}).", not present)


PACKAGE_PARAMS = obj({"source": {"type": "string", "enum": SOURCES}, "id": {"type": "string", "minLength": 2, "maxLength": 255}}, ("source", "id"))

action(
    id="apps.install", title="Install an application",
    description="Install a package from apt, the Snap Store or Flathub (system-wide), then check that it's installed.",
    risk=Risk.PRIVILEGED, params=PACKAGE_PARAMS, build=build_install, parse=parse_change, verify=verify_installed,
    extra_check=_install_check, category="apps", timeout=1800,
    examples=("install vlc", "install the gimp flatpak"),
)


# ---------------------------------------------------------------- apps.remove

def _remove_check(params: dict) -> List[str]:
    return _id_check(params) or removal_problems(params["source"], params["id"])


def build_remove(params: dict) -> List[List[str]]:
    source, package_id = params["source"], params["id"]
    if source == "apt":
        return [apt("remove", "-y", *DPKG_CONF, "--", package_id)]
    if source == "snap":
        return [["snap", "remove", package_id]]
    return [["flatpak", "uninstall", "-y", "--noninteractive", "--system", package_id]]


action(
    id="apps.remove", title="Remove an application",
    description="Remove a package. Parts of the operating system, and anything whose removal would take them along, are refused.",
    risk=Risk.PRIVILEGED, params=PACKAGE_PARAMS, build=build_remove, parse=parse_change, verify=verify_removed,
    extra_check=_remove_check, category="apps", timeout=900, reversible=True,
    examples=("uninstall vlc", "remove the spotify snap"),
)


# ---------------------------------------------------------------- apps.update

def build_update(params: dict) -> List[List[str]]:
    wanted = [params["source"]] if params.get("source") else SOURCES
    argvs = []
    for source in wanted:
        if not _available(source):
            continue
        if source == "apt":
            argvs += [apt("-q", "update"), apt("-y", *DPKG_CONF, "upgrade")]
        elif source == "snap":
            argvs.append(["snap", "refresh"])
        else:
            argvs.append(["flatpak", "update", "-y", "--noninteractive", "--system"])
    return argvs


def parse_update(params: dict, results) -> dict:
    return {"commands": [r.argv for r in results], "returncodes": [r.returncode for r in results]}


def verify_update(params: dict, parsed) -> Verification:
    if params.get("source") not in (None, "apt") or not _available("apt"):
        ok = all(code == 0 for code in parsed["returncodes"])
        return Verification(ok, "Every update command finished." if ok else "An update command failed.", parsed["returncodes"])
    result = syscmd.runner().run(["apt-get", "-s", *DPKG_CONF, "upgrade"], timeout=120)
    pending = sources.parse_apt_simulation(result.stdout)["upgrade"] if result.returncode == 0 else None
    if pending is None:
        return Verification(False, "apt couldn't say what's left to upgrade.")
    return Verification(not pending, f"{len(pending)} deb package(s) still have upgrades (held back or new dependencies)." if pending
                        else "Every deb package is up to date.", [item["id"] for item in pending])


action(
    id="apps.update", title="Update applications",
    description="Upgrade installed deb packages (keeping your changed config files), refresh snaps and update Flatpaks.",
    risk=Risk.PRIVILEGED, params=obj({"source": {"type": "string", "enum": SOURCES}}), build=build_update,
    parse=parse_update, verify=verify_update, category="apps", timeout=3600,
    examples=("update my apps", "refresh snaps"),
)
