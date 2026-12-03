"""The deterministic planner: request patterns mapped to plan templates.

It needs no model, so it always works. Each rule recognises one kind of
request, reads whatever it needs to decide (through the Probe, read actions
only) and proposes steps that use only catalog actions. When a request is
ambiguous (which development environment? which Bluetooth device?) the rule
says what it needs to know instead of guessing.
"""
from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass
from typing import Callable, List, Optional

from ..plan import Step
from . import explain
from .draft import ROBOTS_LINK, Draft, Probe


@dataclass
class RuleContext:
    probe: Probe
    home: str
    cwd: Optional[str] = None

    def path(self, raw: str) -> str:
        raw = raw.strip().strip("'\"").rstrip(".,")
        if raw.startswith("~"):
            raw = self.home + raw[1:]
        elif not raw.startswith("/"):
            raw = os.path.join(self.cwd or self.home, raw)
        return os.path.normpath(raw)


Rule = Callable[[str, "re.Match", RuleContext], Draft]
RULES: List[tuple] = []


def rule(pattern: str):
    compiled = re.compile(pattern, re.IGNORECASE)

    def register(fn: Rule) -> Rule:
        RULES.append((fn.__name__, compiled, fn))
        return fn
    return register


def plan(text: str, ctx: RuleContext) -> Draft:
    request = " ".join((text or "").split())
    for _name, pattern, fn in RULES:
        match = pattern.search(request)
        if match:
            draft = fn(request, match, ctx)
            if draft is not None:
                return draft
    return Draft(understood=f"I couldn't match “{request}” to anything I can do on this computer.", matched=False,
                 notes=["Try asking about memory or CPU use, temperature, a failed service, Bluetooth, Wi-Fi, volume, apps, updates or a development environment."])


# --- letting a skill act without asking (first, so the "stop" and "files" rules don't take it) -----

_UNATTENDED = (r"without (asking|confirm\w*|checking|my (ok|okay|approval|permission))|unattended|"
               r"on (its|their) own|by (itself|themselves)|ask(ing)? (me )?(first|before)|confirm(ing)? (with me )?first")


@rule(r"\bskill\b.*\b(" + _UNATTENDED + r")\b|\b(" + _UNATTENDED + r")\b.*\bskill\b")
def skill_unattended(text, _m, ctx):
    lower = text.lower()
    allowed = not re.search(r"\b(stop|don'?t|do not|never|no longer|disallow|forbid|revoke|block|prevent)\b|"
                            r"\bask(ing)? (me )?(first|before)\b|\bconfirm(ing)? (with me )?first\b", lower)
    listing = ctx.probe.read("skills.list", {}, "Finds the installed skill.")
    found = {}
    for s in explain.items(listing, ("skills", "items")):
        if not isinstance(s, dict) or not s.get("id"):
            continue
        names = [str(s["id"]).lower()] + ([str(s["name"]).lower()] if s.get("name") else [])
        if any(re.search(r"(?<![\w.-])" + re.escape(n) + r"(?![\w-])", lower) for n in names):
            found[s["id"]] = s
    verb = "Let" if allowed else "Stop"
    if len(found) != 1:
        why = ctx.probe.failure("skills.list") if listing is None else None
        return Draft(understood=f"{verb} a skill making changes without asking.", capabilities=["skills"],
                     notes=[f"I couldn't list your skills: {why}" if why else
                            f"I found {len(found)} installed skills named in that; name the skill exactly (its name or id)."])
    skill = next(iter(found.values()))
    name = skill.get("name") or skill["id"]
    if allowed:
        return Draft(understood=f"Let the skill {name} make changes without asking.", capabilities=["skills"],
                     steps=[Step("skills.allow_unattended", {"id": skill["id"], "allowed": True},
                                 f"Lets {name} change your own files and settings without asking you each time. "
                                 "Administrator actions still ask for your password; robot motion is never run.")],
                     notes=[f"Only allow this for a skill you trust: {name} could then make any change its declared actions allow, without asking."])
    return Draft(understood=f"Make the skill {name} ask before it changes anything.", capabilities=["skills"],
                 steps=[Step("skills.allow_unattended", {"id": skill["id"], "allowed": False},
                             f"{name} will have to ask you before each change again.")])


# --- development environments (before apps, so "install a dev environment" lands here) -----

DEVENV_KINDS = [
    ("ros2", r"\bros ?2?\b|\brobot(ics)? (software )?develop"),
    ("python", r"\bpython\b|\bpip\b|\bdjango\b|\bflask\b|\bjupyter\b"),
    ("node", r"\bnode(\.?js)?\b|\bjavascript\b|\btypescript\b|\bnpm\b|\breact\b"),
    ("rust", r"\brust\b|\bcargo\b"),
    ("cpp", r"\bc\+\+|\bcpp\b|\bcmake\b|\bc/c\+\+"),
    ("java", r"\bjava\b|\bjdk\b|\bkotlin\b|\bgradle\b|\bmaven\b"),
    ("go", r"\bgo(lang)?\b(?! to)"),
]


@rule(r"\b(dev(elopment)?\s*env(ironment)?s?|devenv|toolchain|(set ?up|prepare|ready)\b.*\b(develop(ment)?|coding|programming)|"
      r"(develop(ment)?|coding|programming) (tools|setup))\b")
def devenv(text, _m, ctx):
    lower = text.lower()
    kinds = [kind for kind, pattern in DEVENV_KINDS if re.search(pattern, lower)]
    if not kinds:
        return Draft(understood="Set up a development environment.", capabilities=["devenv"],
                     notes=["Which kind of development environment? I can prepare python, node, rust, cpp, ros2, java or go. "
                            "Ask again with one, for example “install a Python development environment”."])
    kind = kinds[0]
    names = {"ros2": "ROS 2", "cpp": "C/C++", "node": "Node.js"}
    draft = Draft(understood=f"Prepare this computer for {names.get(kind, kind.capitalize())} development.", capabilities=["devenv"],
                  steps=[Step("devenv.prepare", {"kind": kind}, f"Installs the {names.get(kind, kind)} toolchain and the usual tools.")])
    if len(kinds) > 1:
        draft.notes.append(f"You mentioned more than one ({', '.join(kinds)}); this plan prepares {kind}. Ask again for the others.")
    return draft


# --- which app uses the most memory / CPU -----------------------------------

@rule(r"\b(which|what)\b.*\b(app|apps|application|program|process|processes|task)\b.*\b(ram|memory|cpu|processor)\b|"
      r"\b(what|who)('s| is) (using|eating|hogging) (all )?(the |my )?(ram|memory|cpu)\b|\btop (processes|apps)\b")
def top_process(text, _m, ctx):
    sort = "cpu" if re.search(r"\b(cpu|processor)\b", text, re.I) else "memory"
    result = ctx.probe.read("process.top", {"sort": sort, "limit": 5}, f"Lists the processes using the most {sort}.")
    what = "CPU" if sort == "cpu" else "memory (RAM)"
    if result is None:
        return Draft(understood=f"Find which app uses the most {what}.", capabilities=["process"],
                     answer=f"I couldn't read the process list: {ctx.probe.failure('process.top')}")
    return Draft(understood=f"Find which app uses the most {what}.", capabilities=["process"],
                 answer=explain.top_process_answer(result, sort))


# --- temperature --------------------------------------------------------------

@rule(r"\b(overheat\w*|too hot|running hot|getting hot|temperatures?|thermal|how hot|fans?)\b")
def overheating(text, _m, ctx):
    thermal = ctx.probe.read("thermal.status", {}, "Reads every temperature sensor and its limits.")
    summary = ctx.probe.read("system.summary", {}, "Reads CPU load and the rest of the system's state.")
    if thermal is None and summary is None:
        return Draft(understood="Check whether the computer is overheating.", capabilities=["thermal", "system"],
                     answer=f"I couldn't read the temperatures: {ctx.probe.failure('thermal.status')}")
    _verdict, words = explain.thermal_verdict(thermal, summary)
    return Draft(understood="Check whether the computer is overheating.", capabilities=["thermal", "system"], answer=words)


# --- security events (before service failures, so "what failed logins" lands here) ----

@rule(r"\b(failed|wrong|bad)\s+(log ?ins?|sign[- ]?ins?|passwords?|ssh)\b|\bsecurity\s+(events?|problems?|issues?|log|report|check)\b|"
      r"\bbreak(ing)?[- ]?in\b|\bbrute[- ]?force\b|\bintru(der|sion)s?\b|\bbeen hacked\b|\bfirewall\b|\bblocked\b.*\b(connections?|packets?|traffic)\b")
def security(text, _m, ctx):
    hours = 168 if re.search(r"\b(week|7 days)\b", text, re.I) else 24
    result = ctx.probe.read("security.events", {"hours": hours}, f"Summarizes failed sign-ins, refused requests and firewall drops of the last {hours} hours.")
    if result is None:
        return Draft(understood="Check for security events.", capabilities=["security"],
                     answer=f"I couldn't read the security events: {ctx.probe.failure('security.events')}")
    logins = result.get("failedLogins") or {}
    broker = result.get("broker") or {}
    firewall = result.get("firewall") or {}
    parts = [f"In the last {hours} hours: {logins.get('total', 0)} failed sign-in(s)"
             + (" (" + ", ".join(f"{source} {count}" for source, count in (logins.get("bySource") or {}).items()) + ")" if logins.get("total") else "")
             + f", {broker.get('denials', 0)} request(s) HANNAH refused"]
    if firewall.get("available"):
        parts.append(f"{firewall.get('packets', 0)} packet(s) dropped by the firewall")
    answer = "; ".join(parts) + "."
    chain = broker.get("chain") or {}
    if chain:
        answer += " HANNAH's audit log is intact." if chain.get("ok") else f" HANNAH's audit log was altered at record {chain.get('brokenAt')}."
    for concern in result.get("concerns") or []:
        answer += f" {concern}"
    return Draft(understood="Check for security events.", capabilities=["security"], answer=answer)


# --- robot missions: never run here -------------------------------------------

@rule(r"\brobots?\b.*\b(mission|move|drive|go|start|stop|halt|run|navigate|launch)\b|\b(mission|move|drive|start|stop|halt|run|launch)\b.*\brobots?\b")
def robot(text, _m, ctx):
    if re.search(r"\b(folder|directory|files?)\b", text, re.I):
        return None  # "a folder called Robot Mission" is about files
    move = re.search(r"\b(move|drive|navigate|go|stop|halt)\b", text, re.I) and not re.search(r"\bmission\b", text, re.I)
    action = "robot.move" if move else "robot.mission.start"
    named = re.search(r"\brobot\s+(?:called\s+|named\s+)?[\"“]?([A-Za-z0-9][\w-]{1,40})[\"”]?", text)
    mission = re.search(r"\bmission\s+(?:called\s+|named\s+)?[\"“]?([A-Za-z0-9][\w-]{1,60})[\"”]?", text)
    params = {}
    if named and named.group(1).lower() not in ("mission", "to", "and", "the", "my"):
        params["robot"] = named.group(1)
    if mission and mission.group(1).lower() not in ("on", "for", "with", "now", "please"):
        params["mission"] = mission.group(1)
    step = Step(action, params, "Robot motion is started only from the Robots screen, through the robot's own safety chain and approval.")
    return Draft(understood="Start your approved robot mission." if action == "robot.mission.start" else "Move a robot.",
                 capabilities=["robot"], steps=[step],
                 notes=[f"Moving a robot is safety-critical, so nothing is run here. Open the Robots screen ({ROBOTS_LINK}) to start it; "
                        "the robot's safety chain checks the mission and asks for its own approval."])


# --- apps: open one, or say what it may do (after robots, so "launch the robot mission" stays there) ----

_SOURCES = ("apt", "snap", "flatpak")
_LISTED = {"deb": "apt", "apt": "apt", "snap": "snap", "flatpak": "flatpak"}


def _installed(listing) -> List[dict]:
    """Installed packages from apps.list, as {source (apt|snap|flatpak), id, name, names}.

    apps.list answers {deb, snap, flatpak, desktop, ...} (apps/__main__.py); an older or simpler answer is a
    list under "apps". A package's desktop entries add the names people use ("VLC media player")."""
    rows: List[dict] = []
    raw = list(explain.items(listing, ("apps", "items")))
    if isinstance(listing, dict):
        for key in ("deb", "snap", "flatpak"):
            raw += [dict(item, source=key) for item in listing.get(key) or [] if isinstance(item, dict)]
    for item in raw:
        source = _LISTED.get(str(item.get("source"))) if isinstance(item, dict) else None
        if source is None or not item.get("id") or item.get("kind") in ("base", "snapd"):
            continue
        rows.append({"source": source, "id": str(item["id"]), "name": item.get("name") or item.get("title"),
                     "names": [str(item.get(k)).lower() for k in ("id", "name", "title") if item.get(k)]})
    for entry in _desktop(listing):
        source = _LISTED.get(str(entry.get("source")))
        for row in rows:
            if row["source"] == source and row["id"] == entry.get("package") and entry.get("name"):
                row["names"].append(str(entry["name"]).lower())
                row["name"] = row["name"] or entry["name"]
    return rows


def _desktop(listing) -> List[dict]:
    found = listing.get("desktop") if isinstance(listing, dict) else None
    return [e for e in found or [] if isinstance(e, dict) and e.get("id") and not e.get("no_display") and not e.get("hidden")]


def _pick(name: str, rows: List[dict], keys) -> List[dict]:
    """Exact matches on any of the keys, else the rows containing the name."""
    wanted = name.lower().strip()
    exact = [r for r in rows if any(wanted == str(v).lower() for v in keys(r))]
    return exact or [r for r in rows if any(wanted in str(v).lower() for v in keys(r))]


_APP_TAIL = r"(?:\s+(?:app|application|program|flatpak|snap|package))?\s*[.!?]?$"


@rule(r"^(?:please\s+)?(?:can you\s+)?(?:open|launch)\s+(?:up\s+)?(?:the\s+|my\s+)?(?:app\s+|application\s+|program\s+)?(?:called\s+|named\s+)?(.+?)"
      + _APP_TAIL)
def open_app(text, m, ctx):
    name = m.group(1).strip().strip("'\"“”")
    if not name or re.search(r"\b(folder|directory|file|files|settings?|website|url|link|port)\b", name, re.I):
        return None
    listing = ctx.probe.read("apps.list", {}, f"Finds {name} among the apps you can open.")
    if listing is None:
        return Draft(understood=f"Open {name}.", capabilities=["apps"], notes=[f"I couldn't list your apps: {ctx.probe.failure('apps.list')}"])
    entries = _desktop(listing)
    stem = lambda e: str(e["id"])[: -len(".desktop")] if str(e["id"]).endswith(".desktop") else str(e["id"])
    found = _pick(name, entries, lambda e: (e.get("name") or "", e["id"], stem(e), e.get("package") or ""))
    if len(found) != 1:
        shown = ", ".join(f"{e.get('name')} ({e['id']})" for e in found[:6])
        return Draft(understood=f"Open {name}.", capabilities=["apps"],
                     notes=[f"No app you can open is called “{name}”." if not found else
                            f"{len(found)} apps match “{name}”: {shown}. Name the one you want."])
    entry = found[0]
    return Draft(understood=f"Open {entry.get('name') or entry['id']}.", capabilities=["apps"],
                 steps=[Step("apps.launch", {"desktop_id": entry["id"]}, f"Opens {entry.get('name') or entry['id']} in your session, as you.")])


# Only questions about what an app may do: "what permissions does X have", "X's permissions",
# "permissions of/for X", "show (me) X permissions". Everything else that mentions permission
# (denied errors, group membership, device access, "give me permission to ...") belongs to other rules.
_PERMISSION_NAME = (r"\b(?:what|which)\s+permissions?\s+(?:does|do|did|will|would)\s+(?:the\s+)?(.+?)\s+(?:have|has|get|need|use|ask for|want)\b",
                    r"^(?:(?:show|list|tell)\s+(?:me\s+)?)?(?:what\s+(?:are|is)\s+)?(?:the\s+)?permissions?\s+(?:of|for)\s+(?:the\s+)?(.+?)" + _APP_TAIL,
                    r"^(?:(?:show|list|tell)\s+(?:me\s+)?|what\s+(?:are|is)\s+)?(?:the\s+)?(.+?)(?:'s|’s)\s+permissions?" + _APP_TAIL,
                    r"^(?:show|list)\s+(?:me\s+)?(?:the\s+)?(.+?)\s+permissions?" + _APP_TAIL)
_NOT_APP_PERMISSION = re.compile(r"\bdenied\b|\b(?:give|grant|let|allow|need|get)\s+(?:me|us|him|her|them|\w+)\s+(?:the\s+)?permission|"
                                 r"/dev/|\bgroups?\b|\bdocker\b|\bserial\b|\busb\b|\bsudo\b|\broot\b|\bskill\b|"
                                 r"\b(?:folder|file|files|directory|port|ports|device|devices)\b", re.I)
# An app or package name: one to four short words of letters, digits and . _ + -.
_APP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}(?:\s[A-Za-z0-9][A-Za-z0-9._+-]{0,31}){0,3}")
_NOT_APP_NAMES = frozenset("what which the my your me you i it this that app apps application applications program skill file files "
                           "folder".split())


@rule(r"\bpermissions?\b")
def app_permissions(text, _m, ctx):
    if _NOT_APP_PERMISSION.search(text):
        return None
    name = None
    for pattern in _PERMISSION_NAME:
        match = re.search(pattern, text.strip(), re.I)
        if match:
            name = re.sub(r"\s+(?:app|application|program|flatpak|snap|package)$", "", match.group(1).strip().strip("'\"“”"), flags=re.I)
            break
    if not name or name.lower() in _NOT_APP_NAMES or not _APP_NAME.fullmatch(name):
        return None
    listing = ctx.probe.read("apps.list", {}, f"Finds {name} among the installed apps.")
    pool = _pick(name, _installed(listing), lambda r: r["names"])
    if not pool:
        results = ctx.probe.read("apps.search", {"query": name}, f"Searches the app sources for {name}.")
        found = [r for r in explain.items(results, ("results",)) if isinstance(r, dict) and r.get("source") in _SOURCES and r.get("id")]
        pool = _pick(name, [{"source": r["source"], "id": r["id"], "name": r.get("name"),
                             "names": [str(r["id"]).lower()] + ([str(r["name"]).lower()] if r.get("name") else [])} for r in found],
                     lambda r: r["names"])[:1]
    if len(pool) != 1:
        return Draft(understood=f"Show what {name} is allowed to do.", capabilities=["apps"],
                     notes=[f"I found no app called “{name}”." if not pool else
                            f"{len(pool)} apps match “{name}”: " + ", ".join(f"{r['id']} ({r['source']})" for r in pool[:6]) + ". Name it exactly."])
    pick = pool[0]
    info = ctx.probe.read("apps.info", {"source": pick["source"], "id": pick["id"]}, f"Reads {pick['id']}'s source and permissions.")
    if not isinstance(info, dict) or info.get("error"):
        why = info.get("error") if isinstance(info, dict) else ctx.probe.failure("apps.info")
        return Draft(understood=f"Show what {pick.get('name') or pick['id']} is allowed to do.", capabilities=["apps"],
                     answer=f"I couldn't read {pick['id']}'s details: {why}")
    from ..apps.info import describe as describe_package
    return Draft(understood=f"Show what {pick.get('name') or pick['id']} is allowed to do.", capabilities=["apps"],
                 answer=describe_package(info))


# --- why did a service fail ---------------------------------------------------

_UNIT = r"([A-Za-z0-9][A-Za-z0-9@_.:-]{0,80})"


_NOT_UNITS = frozenset("this that the a my which what system every any failed fail failing fails crashed crash is was keeps "
                       "logs log status broke broken stopped did does".split())


def _unit_name(raw: str) -> str:
    raw = raw.strip().strip("'\"“”").rstrip(".,?")
    return raw if "." in raw else raw + ".service"


@rule(r"\b(why|what)\b.*\b(fail\w*|crash\w*|broke|broken|stopped|not (running|working|starting))\b|\bfailed services?\b|\bservice logs?\b")
def service_failure(text, _m, ctx):
    named = re.search(r"\b(?:the\s+)?" + _UNIT + r"\s+(?:service|daemon|unit)\b", text, re.I) or \
        re.search(r"\b(?:service|unit)\s+[\"“]?" + _UNIT, text, re.I) or re.search(r"\b([A-Za-z0-9@_-]+\.(?:service|socket|timer|mount))\b", text)
    unit = None
    if named and named.group(1).lower() not in _NOT_UNITS:
        unit = _unit_name(named.group(1))
    failed = None
    if unit is None:
        failed = ctx.probe.read("service.failed", {}, "Lists the services that failed.")
        units = explain.failed_units(failed)
        if failed is None:
            return Draft(understood="Explain why a service failed.", capabilities=["service"],
                         answer=f"I couldn't list the failed services: {ctx.probe.failure('service.failed')}")
        if not units:
            return Draft(understood="Explain why a service failed.", capabilities=["service"],
                         answer="No service is in the failed state right now. Name the service if it's running but misbehaving.")
        unit = units[0]
        extra = f" ({len(units) - 1} other(s) also failed: {', '.join(units[1:4])})" if len(units) > 1 else ""
    else:
        extra = ""
    status = ctx.probe.read("service.status", {"unit": unit}, f"Reads {unit}'s state and exit code.")
    logs = ctx.probe.read("service.logs", {"unit": unit, "lines": 50}, f"Reads {unit}'s recent log lines.")
    if status is None and logs is None:
        answer = f"I couldn't read {unit}: {ctx.probe.failure('service.status') or ctx.probe.failure('service.logs')}"
    else:
        answer = explain.service_failure_answer(unit, status, logs) + extra
    draft = Draft(understood=f"Explain why {unit} failed.", capabilities=["service"], answer=answer)
    if status is not None and str(explain.service_state(status)).startswith("failed"):
        draft.notes.append(f"Ask “restart {unit}” to try it again once the cause is fixed.")
    return draft


# --- power (before service restart, so "restart the computer" lands here) ------

@rule(r"\b(suspend|go to sleep|put (it|the computer|this computer|my (computer|laptop|pc)) to sleep|hibernate)\b|^\s*sleep\b")
def suspend(text, _m, ctx):
    return Draft(understood="Suspend this computer.", capabilities=["power"],
                 steps=[Step("power.suspend", {}, "Saves the session to memory and sleeps; it wakes where you left off.")])


@rule(r"\b(reboot|restart)\b.*\b(computer|pc|laptop|machine|system|device|this)\b|\breboot\b")
def reboot(text, _m, ctx):
    if re.search(r"\.service\b|\bservice\b", text, re.I):
        return None
    return Draft(understood="Restart this computer.", capabilities=["power"],
                 steps=[Step("power.reboot", {}, "Restarts the computer; unsaved work in open apps is lost.")])


@rule(r"\b(shut ?down|power ?off|turn off)\b.*\b(computer|pc|laptop|machine|system|this)?\b")
def poweroff(text, _m, ctx):
    if re.search(r"\b(wi-?fi|bluetooth|volume|sound|vpn|connection|profile|hotspot|screen|display|brightness|containers?|toolbox)\b",
                 text, re.I):
        return None
    return Draft(understood="Turn this computer off.", capabilities=["power"],
                 steps=[Step("power.poweroff", {}, "Shuts the computer down; unsaved work in open apps is lost.")])


# --- services -----------------------------------------------------------------

@rule(r"\b(restart|start|stop)\s+(?:the\s+)?" + _UNIT + r"(?:\s+(?:service|daemon|unit))?\b")
def service_control(text, m, ctx):
    verb, unit = m.group(1).lower(), m.group(2)
    if verb != "restart" and not re.search(r"\b(service|daemon|unit)\b|\.service\b", text, re.I):
        return None  # "stop firefox" is an app, not a service
    if unit.lower() in ("my", "the", "a", "approved", "robot", "mission", "process", "app", "program", "computer", "wifi", "bluetooth"):
        return None
    unit = _unit_name(unit)
    status = ctx.probe.read("service.status", {"unit": unit}, f"Checks {unit} exists and reads its state first.")
    draft = Draft(understood=f"{verb.capitalize()} the {unit} service.", capabilities=["service"],
                  steps=[Step(f"service.{verb}", {"unit": unit}, {"restart": f"Stops and starts {unit}.", "start": f"Starts {unit}.",
                                                                   "stop": f"Stops {unit} until it's started again."}[verb])])
    if status is not None:
        draft.notes.append(f"{unit} is {explain.service_state(status)} now.")
    return draft


# --- bluetooth ----------------------------------------------------------------

def _device_name(device: dict) -> str:
    return str(device.get("name") or device.get("alias") or device.get("address") or "?")


_BT_THINGS = r"(bluetooth|headphones?|headset|earbuds|speaker|airpods|keyboard|mouse|controller)"


@rule(r"\b(turn|switch)\s+(on|off)\s+(?:the\s+)?bluetooth\b|\b(turn|switch)\s+(?:the\s+)?bluetooth\s+(on|off)\b|"
      r"\b(enable|disable)\s+(?:the\s+)?bluetooth\b|^\s*bluetooth\s+(on|off)\s*$")
def bluetooth_power(text, _m, ctx):
    state = "off" if re.search(r"\b(off|disable)\b", text, re.I) else "on"
    return Draft(understood=f"Turn Bluetooth {state}.", capabilities=["bluetooth"],
                 steps=[Step("bluetooth.power", {"state": state},
                             "Powers the Bluetooth radio on." if state == "on" else "Powers the Bluetooth radio off; connected devices drop.")])


def _bt_known(ctx) -> Optional[list]:
    devices = ctx.probe.read("bluetooth.devices", {}, "Lists the Bluetooth devices this computer knows.")
    if devices is None:
        return None
    known = [d for d in explain.items(devices, ("devices", "items")) if isinstance(d, dict) and (d.get("address") or d.get("mac"))]
    for device in known:
        device.setdefault("address", device.get("mac"))
    return known


def _bt_named(text: str, known: list) -> list:
    words = set(re.findall(r"[a-z0-9]{3,}", text.lower())) - {
        "pair", "unpair", "forget", "remove", "bluetooth", "device", "please", "the", "and", "new", "old", "with", "this"}
    return [d for d in known if words & set(re.findall(r"[a-z0-9]{3,}", _device_name(d).lower()))]


@rule(r"\b(forget|unpair|remove)\b.*\b" + _BT_THINGS + r"\b|\bpair\b(?!ed)")
def bluetooth_pairing(text, _m, ctx):
    forget = bool(re.search(r"\b(forget|unpair|remove)\b", text, re.I))
    understood = "Forget a Bluetooth device." if forget else "Pair a Bluetooth device."
    known = _bt_known(ctx)
    if known is None:
        return Draft(understood=understood, capabilities=["bluetooth"],
                     answer=f"I couldn't read the Bluetooth devices: {ctx.probe.failure('bluetooth.devices')}")
    address = re.search(r"\b([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})\b", text)
    named = [d for d in known if address and d["address"].upper() == address.group(1).upper()] or _bt_named(text, known)
    if forget:
        pool = [d for d in named if d.get("paired") is not False]
    else:
        pool = named or [d for d in known if not d.get("paired")]
    if not forget and address and not pool:
        pool = [{"address": address.group(1).upper(), "name": None, "paired": False}]
    listing = ", ".join(f"{_device_name(d)} ({d['address']})" for d in known[:8]) or "none"
    if len(pool) != 1:
        why = "more than one device matches" if pool else ("no device by that name is paired" if forget else
                                                            "no device waiting to pair was found (put it in pairing mode first)")
        return Draft(understood=understood, capabilities=["bluetooth"],
                     notes=[f"I didn't pick a device because {why}. Known devices: {listing}. Ask again with the device's name or address."])
    device = pool[0]
    if not forget and device.get("paired"):
        return Draft(understood=understood, capabilities=["bluetooth"],
                     answer=f"{_device_name(device)} is already paired; ask to connect it instead.")
    if forget:
        return Draft(understood=f"Forget {_device_name(device)}.", capabilities=["bluetooth"],
                     steps=[Step("bluetooth.remove", {"address": device["address"]},
                                 f"Removes the pairing with {_device_name(device)} ({device['address']}); it has to be paired again to reconnect.")])
    return Draft(understood=f"Pair {_device_name(device)}.", capabilities=["bluetooth"],
                 steps=[Step("bluetooth.pair", {"address": device["address"]},
                             f"Pairs with and trusts {_device_name(device)} ({device['address']}); it must be in pairing mode.")],
                 notes=["Devices that ask for a PIN or passkey have to be paired in Settings."])


# --- hotspot, network profiles, DNS and addressing -----------------------------

@rule(r"\bhotspot\b|\b(share|tether)\b.*\b(internet|connection|wi-?fi)\b")
def hotspot(text, _m, ctx):
    if re.search(r"\b(stop|turn off|disable|end|switch off)\b", text, re.I):
        return Draft(understood="Stop the Wi-Fi hotspot.", capabilities=["network"],
                     steps=[Step("network.hotspot", {"state": "stop"}, "Turns the hotspot off; the Wi-Fi can join networks again.")])
    params = {"state": "start"}
    name = re.search(r"\b(?:called|named)\s+[\"“']?([^\"”'\s-][^\"”']{0,31}?)[\"”']?\s*$", text, re.I)
    if name:
        params["ssid"] = name.group(1).strip()
    return Draft(understood="Start a Wi-Fi hotspot" + (f" called {params['ssid']}." if "ssid" in params else "."), capabilities=["network"],
                 steps=[Step("network.hotspot", params, "Shares this computer's connection over Wi-Fi; NetworkManager picks the password.")],
                 notes=["While the hotspot runs, this computer's Wi-Fi isn't connected to any other network. "
                        "See the password with 'nmcli device wifi show-password'."])


def _quoted_or_called(text: str) -> Optional[str]:
    found = re.search(r"[\"“']([^\"”']{1,100})[\"”']", text) or \
        re.search(r"\b(?:called|named|profile|on)\s+([A-Za-z0-9][\w.-]{0,99})\b(?!\s*(?:profile|connection))", text)
    return found.group(1).strip() if found else None


def _profile_target(text: str, ctx, want_active: Optional[bool], kinds: Optional[tuple] = None):
    """(profile name, None) or (None, Draft-note text) for a request about a saved connection."""
    result = ctx.probe.read("network.connections", {}, "Lists the saved network connections.")
    if result is None:
        return None, f"I couldn't list the saved connections: {ctx.probe.failure('network.connections')}"
    profiles = [p for p in explain.items(result, ("connections", "items")) if isinstance(p, dict) and p.get("name")
                and p.get("type") not in ("loopback",)]
    named = _quoted_or_called(text)
    if named:
        exact = [p for p in profiles if p["name"].lower() == named.lower()]
        if exact:
            return exact[0]["name"], None
    lower = text.lower()
    by_word = [p for p in profiles if re.search(r"\b" + re.escape(p["name"].lower()) + r"\b", lower)]
    if len(by_word) == 1:
        return by_word[0]["name"], None
    pool = profiles
    if kinds:
        pool = [p for p in pool if any(kind in str(p.get("type")) for kind in kinds)]
    if want_active is not None:
        pool = [p for p in pool if bool(p.get("active")) == want_active]
    if len(pool) == 1:
        return pool[0]["name"], None
    listing = ", ".join(f"{p['name']} ({p.get('type')}{', active' if p.get('active') else ''})" for p in profiles[:8]) or "none"
    return None, f"Which connection? Saved connections: {listing}. Ask again with its name in quotes."


@rule(r"\b(bring up|bring down|activate|deactivate|turn on|turn off|connect|disconnect)\b.*\b(vpn|connection|profile|ethernet|wired)\b")
def network_profile(text, _m, ctx):
    down = bool(re.search(r"\b(bring down|deactivate|turn off|disconnect)\b", text, re.I))
    kinds = ("vpn", "wireguard") if re.search(r"\bvpn\b", text, re.I) else ("ethernet",) if re.search(r"\b(ethernet|wired)\b", text, re.I) else None
    profile, why = _profile_target(text, ctx, want_active=down, kinds=kinds)
    understood = "Turn off a network connection." if down else "Turn on a network connection."
    if profile is None:
        return Draft(understood=understood, capabilities=["network"], notes=[why])
    action = "network.down" if down else "network.up"
    return Draft(understood=f"{'Turn off' if down else 'Turn on'} the connection {profile}.", capabilities=["network"],
                 steps=[Step(action, {"profile": profile}, f"{'Deactivates' if down else 'Activates'} the saved connection {profile}.")])


_IP = r"\b(\d{1,3}(?:\.\d{1,3}){3}|[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{0,4}){2,7})\b"


@rule(r"\bdns\b")
def dns(text, _m, ctx):
    servers = []
    for raw in re.findall(_IP, text):
        try:
            ipaddress.ip_address(raw)
        except ValueError:
            continue
        if raw not in servers:
            servers.append(raw)
    automatic = re.search(r"\b(automatic|default|reset|back to|dhcp|router's|provider's)\b", text, re.I)
    if not servers and not automatic:
        return Draft(understood="Change the DNS servers.", capabilities=["network"],
                     notes=["Which DNS servers? Ask again with their addresses, for example “use 1.1.1.1 and 9.9.9.9 as DNS”."])
    profile, why = _profile_target(text, ctx, want_active=True)
    if profile is None:
        return Draft(understood="Change the DNS servers.", capabilities=["network"], notes=[why])
    servers = servers[:4]
    return Draft(understood=(f"Use {', '.join(servers)} for DNS on {profile}." if servers else f"Use the network's own DNS on {profile}."),
                 capabilities=["network"],
                 steps=[Step("network.set_dns", {"profile": profile, "servers": servers, "apply": True},
                             f"Saves the DNS servers on {profile} and reconnects it so they take effect (a brief drop).")])


@rule(r"\b(static|fixed|manual)\s+(ip|address|ipv4)\b|\bdhcp\b|\b(automatic|dynamic)\s+(ip|address)\b")
def addressing(text, _m, ctx):
    to_dhcp = bool(re.search(r"\bdhcp\b|\b(automatic|dynamic)\s+(ip|address)\b", text, re.I)) and \
        not re.search(r"\b(static|fixed|manual)\b", text, re.I)
    profile, why = _profile_target(text, ctx, want_active=True)
    understood = "Get the IPv4 address automatically." if to_dhcp else "Give this computer a fixed IPv4 address."
    if profile is None:
        return Draft(understood=understood, capabilities=["network"], notes=[why])
    if to_dhcp:
        return Draft(understood=f"Switch {profile} to DHCP.", capabilities=["network"],
                     steps=[Step("network.set_dhcp", {"profile": profile, "apply": True},
                                 f"Sets {profile} to get its address automatically and reconnects it.")])
    address = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3}/\d{1,2})\b", text)
    if not address:
        return Draft(understood=understood, capabilities=["network"],
                     notes=["Which address? Ask again with it and its prefix length, for example “static IP 192.168.1.50/24 gateway 192.168.1.1”."])
    params = {"profile": profile, "address": address.group(1), "apply": True}
    gateway = re.search(r"\b(?:gateway|router)\s+(?:is\s+)?(\d{1,3}(?:\.\d{1,3}){3})\b", text, re.I)
    if gateway:
        params["gateway"] = gateway.group(1)
    return Draft(understood=f"Give {profile} the fixed address {params['address']}.", capabilities=["network"],
                 steps=[Step("network.set_static_ip", params, f"Sets {profile} to {params['address']}"
                             + (f" via {params['gateway']}" if gateway else "") + " and reconnects it.")],
                 notes=[] if gateway else ["No gateway was given, so this computer won't reach other networks over this connection."])


# --- displays and brightness -----------------------------------------------------

@rule(r"\bbrightness\b|\b(brighter|dimmer|darker)\b|\bdim\b")
def brightness(text, _m, ctx):
    lower = text.lower()
    number = re.search(r"\b(\d{1,3})\s*(%|percent)?", lower)
    if number:
        percent = max(1, min(100, int(number.group(1))))
    else:
        result = ctx.probe.read("display.list", {}, "Reads the current screen brightness.")
        lights = explain.items(result, ("backlights",)) if result is not None else []
        current = next((light.get("percent") for light in lights if isinstance(light, dict) and light.get("percent") is not None), None)
        up = re.search(r"\b(brighter|up|raise|increase|more)\b", lower)
        down = re.search(r"\b(dim|dimmer|darker|down|lower|decrease|less)\b", lower)
        if current is None:
            reason = ctx.probe.failure("display.list") or ("This computer has no backlight HANNAH can set." if result is not None else None)
            return Draft(understood="Change the screen brightness.", capabilities=["display"],
                         answer=reason or "I couldn't read the brightness.")
        if not up and not down:
            return Draft(understood="Show the screen brightness.", capabilities=["display"], answer=f"The screen is at {current}% brightness.")
        percent = int(max(5, min(100, current + (20 if up else -20))))
    return Draft(understood=f"Set the screen brightness to {percent}%.", capabilities=["display"],
                 steps=[Step("display.brightness", {"percent": percent}, f"Sets the built-in screen's backlight to {percent}%.")])


# --- sessions and groups ---------------------------------------------------------

@rule(r"\block\b.*\b(screen|computer|pc|laptop|session|desktop|this)\b|^\s*lock( it| up)?\s*$")
def lock(text, _m, ctx):
    return Draft(understood="Lock your screen.", capabilities=["sessions"],
                 steps=[Step("sessions.lock", {}, "Locks your session; your apps keep running and your password unlocks it.")])


@rule(r"\b(sign|log|kick)\s+(\w+\s+)?(out|off)\b|\b(end|terminate)\b.*\bsession\b")
def end_session(text, _m, ctx):
    result = ctx.probe.read("sessions.list", {}, "Lists who is signed in.")
    if result is None:
        return Draft(understood="Sign someone out.", capabilities=["sessions"],
                     answer=f"I couldn't list the sessions: {ctx.probe.failure('sessions.list')}")
    sessions = [s for s in explain.items(result, ("sessions", "items")) if isinstance(s, dict) and s.get("session")]
    number = re.search(r"\bsession\s+([A-Za-z0-9]+)\b", text, re.I)
    words = set(re.findall(r"[a-z_][a-z0-9_-]*", text.lower()))
    pool = [s for s in sessions if number and s["session"] == number.group(1)] or \
        [s for s in sessions if str(s.get("user", "")).lower() in words]
    if len(pool) != 1:
        listing = ", ".join(f"{s.get('user')} (session {s['session']})" for s in sessions[:8]) or "nobody"
        return Draft(understood="Sign someone out.", capabilities=["sessions"],
                     notes=[f"Whose session? Signed in: {listing}. Ask again with their name or the session number."])
    session = pool[0]
    return Draft(understood=f"Sign {session.get('user')} out (session {session['session']}).", capabilities=["sessions"],
                 steps=[Step("sessions.terminate", {"session": session["session"]},
                             f"Ends {session.get('user')}'s session {session['session']}; their unsaved work is lost.")])


_GROUP_WORDS = {"serial": "dialout", "serial ports": "dialout", "arduino": "dialout", "camera": "video", "cameras": "video",
                "logs": "adm", "printers": "lpadmin", "printer": "lpadmin", "administrator": "sudo", "admin": "sudo"}


@rule(r"\b(add|put)\s+([a-z_][a-z0-9_-]{0,31})\s+(?:to|in|into)\s+(?:the\s+)?(.+?)\s+groups?\b|"
      r"\b(remove|take)\s+([a-z_][a-z0-9_-]{0,31})\s+(?:out\s+)?(?:of|from)\s+(?:the\s+)?(.+?)\s+groups?\b|"
      r"\bmake\s+([a-z_][a-z0-9_-]{0,31})\s+an?\s+(administrator|admin)\b|\blet\s+([a-z_][a-z0-9_-]{0,31})\s+use\s+(?:the\s+)?(.+)$")
def groups(text, m, ctx):
    entry = ctx.probe.catalog.get("users.set_groups")
    allowed = []
    if entry is not None:
        allowed = ((entry.params.get("properties") or {}).get("add") or {}).get("items", {}).get("enum") or []
    remove = bool(m.group(4))
    username = m.group(2) or m.group(5) or m.group(7) or m.group(9)
    if username in ("me", "us", "them", "him", "her", "it", "my", "the", "this"):
        return None  # "let me use the printer" names nobody; the planner can't guess whose account
    phrase = (m.group(3) or m.group(6) or m.group(8) or m.group(10) or "").lower()
    found = [g for g in allowed if re.search(r"\b" + re.escape(g) + r"\b", phrase)]
    for word, group in _GROUP_WORDS.items():
        if re.search(r"\b" + re.escape(word) + r"\b", phrase) and group in allowed and group not in found:
            found.append(group)
    if not found:
        return Draft(understood=f"Change {username}'s groups.", capabilities=["users"],
                     notes=[f"HANNAH only manages these groups: {', '.join(allowed) or 'none'}. Ask again naming one of them."])
    key = "remove" if remove else "add"
    return Draft(understood=f"{'Remove' if remove else 'Add'} {username} {'from' if remove else 'to'} {', '.join(found)}.",
                 capabilities=["users"],
                 steps=[Step("users.set_groups", {"username": username, key: found},
                             f"{'Removes' if remove else 'Adds'} {username} {'from' if remove else 'to'} {', '.join(found)}; it applies from their next sign-in.")])


# --- containers ------------------------------------------------------------------

@rule(r"\b(start|stop|remove|delete|create|make|new)\b.*\b(containers?|toolbox(es)?|distrobox(es)?)\b")
def containers(text, _m, ctx):
    verb = re.search(r"\b(start|stop|remove|delete|create|make|new)\b", text, re.I).group(1).lower()
    name = re.search(r"\b(?:called|named)\s+[\"“']?([A-Za-z0-9][A-Za-z0-9_.-]{0,127})", text, re.I)
    if verb in ("create", "make", "new"):
        image = re.search(r"\b([a-z0-9][a-z0-9.-]*\.[a-z]{2,}/[a-z0-9._/-]+(?::[A-Za-z0-9._-]+)?)\b", text)
        if not name or not image:
            return Draft(understood="Create a toolbox container.", capabilities=["containers"],
                         notes=["Give the toolbox a name and the image from the allowed list, for example "
                                "“create a toolbox called dev from registry.fedoraproject.org/fedora-toolbox:43”."])
        return Draft(understood=f"Create the toolbox {name.group(1)}.", capabilities=["containers"],
                     steps=[Step("containers.create_toolbox", {"name": name.group(1), "image": image.group(1)},
                                 f"Creates the toolbox {name.group(1)} from {image.group(1)} as you.")])
    listing = ctx.probe.read("containers.list", {}, "Lists your containers.")
    if listing is None:
        return Draft(understood="Manage a container.", capabilities=["containers"],
                     answer=f"I couldn't list your containers: {ctx.probe.failure('containers.list')}")
    known = [c for c in explain.items(listing, ("containers", "items")) if isinstance(c, dict) and c.get("name")]
    words = set(re.findall(r"[A-Za-z0-9_.-]+", text.lower()))
    pool = [c for c in known if name and c["name"] == name.group(1)] or [c for c in known if c["name"].lower() in words]
    action = {"start": "containers.start", "stop": "containers.stop", "remove": "containers.remove", "delete": "containers.remove"}[verb]
    if len(pool) != 1:
        listing_text = ", ".join(f"{c['name']} ({c.get('state')})" for c in known[:8]) or "none"
        return Draft(understood="Manage a container.", capabilities=["containers"],
                     notes=[f"Which container? Yours: {listing_text}. Ask again with its name."])
    target = pool[0]["name"]
    why = {"containers.start": f"Starts {target}.", "containers.stop": f"Stops {target}.",
           "containers.remove": f"Deletes {target} and everything changed inside it; your home folder is untouched."}[action]
    params = {"name": target}
    if action == "containers.remove" and pool[0].get("state") == "running":
        params["force"] = True
        why += " It is running, so it is stopped first."
    return Draft(understood=f"{verb.capitalize()} the container {target}.", capabilities=["containers"],
                 steps=[Step(action, params, why)])


@rule(r"\b(connect|pair|disconnect|unpair)\b.*\b(bluetooth|headphones?|headset|earbuds|speaker|airpods|keyboard|mouse|controller)\b|"
      r"\bbluetooth\b.*\b(connect|disconnect|pair)\b")
def bluetooth(text, _m, ctx):
    disconnect = bool(re.search(r"\b(disconnect|unpair)\b", text, re.I))
    understood = "Disconnect a Bluetooth device." if disconnect else "Connect your Bluetooth device."
    devices = ctx.probe.read("bluetooth.devices", {}, "Lists the Bluetooth devices this computer knows.")
    if devices is None:
        return Draft(understood=understood, capabilities=["bluetooth"],
                     answer=f"I couldn't read the Bluetooth devices: {ctx.probe.failure('bluetooth.devices')}")
    known = [d for d in explain.items(devices, ("devices", "items")) if isinstance(d, dict) and (d.get("address") or d.get("mac"))]
    for device in known:
        device.setdefault("address", device.get("mac"))
    words = set(re.findall(r"[a-z0-9]{3,}", text.lower())) - {"connect", "disconnect", "bluetooth", "device", "pair", "unpair", "please", "the", "and"}
    named = [d for d in known if words & set(re.findall(r"[a-z0-9]{3,}", _device_name(d).lower()))]
    if disconnect:
        pool = named or [d for d in known if d.get("connected")]
    else:
        pool = named or [d for d in known if d.get("paired") and not d.get("connected")]
    if len(pool) != 1:
        listing = ", ".join(f"{_device_name(d)} ({d['address']})" for d in known[:8]) or "none"
        reason = "more than one device matches" if pool else ("no paired device is waiting to connect" if not disconnect else "no device is connected")
        return Draft(understood=understood, capabilities=["bluetooth"],
                     notes=[f"I didn't pick a device because {reason}. Known devices: {listing}. Ask again with the device's name."
                            + ("" if disconnect or known else " Pair it first in Settings, then ask again.")])
    device = pool[0]
    if not disconnect and device.get("connected"):
        return Draft(understood=understood, capabilities=["bluetooth"], answer=f"{_device_name(device)} is already connected.")
    action = "bluetooth.disconnect" if disconnect else "bluetooth.connect"
    return Draft(understood=f"{'Disconnect' if disconnect else 'Connect'} {_device_name(device)} over Bluetooth.", capabilities=["bluetooth"],
                 steps=[Step(action, {"address": device["address"]}, f"{'Disconnects' if disconnect else 'Connects'} {_device_name(device)} ({device['address']}).")])


# --- files --------------------------------------------------------------------

@rule(r"\b(create|make|new)\b.*\b(folder|directory)\b|\b(organi[sz]e|sort|tidy|clean up)\b.*\b(files|folder|downloads|desktop|documents|directory)\b")
def files(text, _m, ctx):
    lower = text.lower()
    steps, notes = [], []
    where = re.search(r"\b(?:in|from|inside|under)\s+((?:~|/)[^\s,]*|(?:my\s+)?(?:downloads|desktop|documents|home)(?:\s+folder)?)", text, re.I)
    base = ctx.cwd or ctx.home
    if where:
        raw = where.group(1).lower().replace("my ", "").replace(" folder", "").strip()
        base = {"downloads": os.path.join(ctx.home, "Downloads"), "desktop": os.path.join(ctx.home, "Desktop"),
                "documents": os.path.join(ctx.home, "Documents"), "home": ctx.home}.get(raw, ctx.path(where.group(1)))
    wants_folder = re.search(r"\b(create|make|new)\b.*\b(folder|directory)\b", lower)
    wants_organize = re.search(r"\b(organi[sz]e|sort|tidy|clean up)\b", lower)
    folder = None
    if wants_folder:
        name = re.search(r"\b(?:called|named)\s+[\"“']?([\w .-]{1,80}?)[\"”']?(?=\s+(?:and|in|from|then)\b|[,.]|$)", text, re.I)
        folder_name = name.group(1).strip() if name else "Project"
        if not name:
            notes.append("You didn't name the folder, so it's called “Project”. Ask with “called …” for another name.")
        folder = ctx.path(os.path.join(base, folder_name))
        steps.append(Step("files.mkdir", {"path": folder}, f"Creates the folder {folder}."))
    if wants_organize:
        by = "date" if re.search(r"\bby (date|month|year|time)\b", lower) else "type"
        target = base
        steps.append(Step("files.organize", {"directory": target, "by": by},
                          f"Sorts the files in {target} into folders by {by}; nothing is deleted."))
        if folder:
            notes.append(f"The files in {target} are organized in place; the new folder is left as it is.")
    understood = " and ".join(filter(None, ["Create a project folder" if wants_folder else "", "organize the files" if wants_organize else ""]))
    return Draft(understood=(understood[:1].upper() + understood[1:] + f" in {base}.") if understood else "Work with files.",
                 capabilities=["files"], steps=steps, notes=notes)


# --- wifi ---------------------------------------------------------------------

@rule(r"\bwi-?fi\b|\bwireless\b|\b(join|connect to) (the )?network\b")
def wifi(text, _m, ctx):
    lower = text.lower()
    if re.search(r"\b(saved|known|remembered|profiles?)\b", lower):
        result = ctx.probe.read("network.connections", {}, "Lists the saved network connections.")
        return Draft(understood="List the saved network connections.", capabilities=["network"],
                     answer=explain.describe("network.connections", result) if result is not None
                     else f"I couldn't list them: {ctx.probe.failure('network.connections')}")
    if re.search(r"\b(disconnect|turn off|leave)\b", lower):
        return Draft(understood="Disconnect from Wi-Fi.", capabilities=["wifi"], steps=[Step("wifi.disconnect", {}, "Leaves the current Wi-Fi network.")])
    if re.search(r"\b(connect|join)\b", lower):
        ssid = re.search(r"\b(?:network|wi-?fi|to)\s+(?:called\s+|named\s+)?[\"“']([^\"”']{1,32})[\"”']", text, re.I) or \
            re.search(r"\b(?:network|wi-?fi)\s+(?:called\s+|named\s+)?(?!network\b|with\b|using\b)([^\s\"“”']{1,32})", text, re.I)
        password = re.search(r"\b(?:password|passphrase|key)\s+(?:is\s+)?[\"“']?([^\s\"”']{1,63})", text, re.I)
        if not ssid or ssid.group(1).lower() in ("network", "with", "using", "please"):
            scan = ctx.probe.read("wifi.scan", {}, "Lists the Wi-Fi networks in range.")
            return Draft(understood="Connect to a Wi-Fi network.", capabilities=["wifi"],
                         notes=["Which network? " + (explain.describe("wifi.scan", scan) if scan is not None else "")])
        params = {"ssid": ssid.group(1)}
        entry = ctx.probe.catalog.get("wifi.connect")
        required = (entry.params.get("required") if entry else []) or []
        if password:
            params["password"] = password.group(1)
        elif "password" in required:
            return Draft(understood=f"Connect to the Wi-Fi network {params['ssid']}.", capabilities=["wifi"],
                         notes=["What's the network's password? Ask again with “… password <the password>”."])
        return Draft(understood=f"Connect to the Wi-Fi network {params['ssid']}.", capabilities=["wifi"],
                     steps=[Step("wifi.connect", params, f"Joins {params['ssid']}; the password is used once and not remembered by HANNAH.")])
    if re.search(r"\b(scan|available|nearby|list)\b", lower):
        result = ctx.probe.read("wifi.scan", {}, "Lists the Wi-Fi networks in range.")
        return Draft(understood="List the Wi-Fi networks in range.", capabilities=["wifi"],
                     answer=explain.describe("wifi.scan", result) if result is not None else f"I couldn't scan: {ctx.probe.failure('wifi.scan')}")
    result = ctx.probe.read("network.status", {}, "Reads the network connections.")
    return Draft(understood="Show the network status.", capabilities=["network"],
                 answer=explain.compact(result) if result is not None else f"I couldn't read the network: {ctx.probe.failure('network.status')}")


# --- volume -------------------------------------------------------------------

@rule(r"\b(volume|mute|unmute|louder|quieter|softer|sound)\b")
def volume(text, _m, ctx):
    lower = text.lower()
    number = re.search(r"\b(\d{1,3})\s*(%|percent)?", lower)
    percent = None
    if re.search(r"\bunmute\b", lower):
        percent = 50
    elif re.search(r"\bmute\b", lower):
        percent = 0
    elif number:
        percent = max(0, min(100, int(number.group(1))))
    elif re.search(r"\b(louder|up|raise|increase|quieter|softer|down|lower|decrease)\b", lower):
        status = ctx.probe.read("audio.status", {}, "Reads the current volume.")
        current = explain._number(explain._first(status or {}, ("percent", "volume", "level")))
        if current is None:
            return Draft(understood="Change the volume.", capabilities=["audio"],
                         notes=["I couldn't read the current volume; say the level you want, for example “set the volume to 40%”."])
        step = 10 if re.search(r"\b(louder|up|raise|increase)\b", lower) else -10
        percent = int(max(0, min(100, current + step)))
    if percent is None:
        status = ctx.probe.read("audio.status", {}, "Reads the volume and output device.")
        return Draft(understood="Show the sound settings.", capabilities=["audio"],
                     answer=explain.compact(status) if status is not None else f"I couldn't read the sound settings: {ctx.probe.failure('audio.status')}")
    return Draft(understood=f"Set the volume to {percent}%.", capabilities=["audio"],
                 steps=[Step("audio.set_volume", {"percent": percent}, f"Sets the output volume to {percent}%.")])


# --- updates ------------------------------------------------------------------

@rule(r"\b(update|upgrade)\b.*\b(system|computer|os|everything|hannah|software|packages|apps|laptop|pc)\b|\b(install|check for|any) updates\b|^\s*(update|upgrade)\s*$")
def updates(text, _m, ctx):
    lower = text.lower()
    if re.search(r"\bapps?\b", lower) and not re.search(r"\b(system|os|everything)\b", lower):
        source = next((s for s in ("apt", "snap", "flatpak") if re.search(rf"\b{s}\b", lower)), None)
        params = {"source": source} if source else {}
        return Draft(understood="Update your apps.", capabilities=["apps"], steps=[Step("apps.update", params, "Updates installed apps to their latest versions.")])
    check = ctx.probe.read("updates.check", {}, "Checks which updates are available.")
    summary = explain.compact(check) if check is not None else f"I couldn't check for updates: {ctx.probe.failure('updates.check')}"
    if re.search(r"\b(check|any|are there|available)\b", lower) and not re.search(r"\b(install|apply)\b", lower):
        return Draft(understood="Check for system updates.", capabilities=["updates"], answer=summary)
    draft = Draft(understood="Update the system.", capabilities=["updates"],
                  steps=[Step("updates.apply", {}, "Installs the available updates; the system keeps the previous version to roll back to.")])
    draft.notes.append(f"Available updates: {summary}")
    return draft


# --- apps and skills ----------------------------------------------------------


@rule(r"\b(install|uninstall|remove|delete|add)\b\s+(?:the\s+)?(?:an?\s+)?(?:app\s+|application\s+|program\s+|skill\s+)?(?:called\s+|named\s+)?([\w.+-][\w .+-]{0,60}?)(?:\s+(?:from|with|using|via)\s+(apt|snap|flatpak))?\s*$")
def apps(text, m, ctx):
    verb, name, source = m.group(1).lower(), m.group(2).strip(), m.group(3)
    lower = text.lower()
    if verb in ("delete", "add") and not re.search(r"\b(app|application|program|skill)\b", lower):
        return None
    if re.search(r"\bskill\b", lower):
        if verb in ("install", "add"):
            path = re.search(r"((?:~|/|\./)[^\s]+)", text)
            if not path:
                return Draft(understood="Install a HANNAH skill.", capabilities=["skills"], notes=["Which skill package? Give its path, for example ~/Downloads/weather.hskill."])
            return Draft(understood="Install a HANNAH skill.", capabilities=["skills"],
                         steps=[Step("skills.install", {"path": ctx.path(path.group(1))}, "Checks the skill's signature and permissions and installs it for you.")])
        listing = ctx.probe.read("skills.list", {}, "Finds the installed skill.")
        found = [s for s in explain.items(listing, ("skills", "items")) if isinstance(s, dict) and name.lower() in str(s.get("name", "") + " " + str(s.get("id", ""))).lower()]
        if len(found) != 1:
            return Draft(understood=f"Remove the skill {name}.", capabilities=["skills"], notes=[f"I found {len(found)} installed skills matching “{name}”; name it exactly."])
        return Draft(understood=f"Remove the skill {found[0].get('name', found[0]['id'])}.", capabilities=["skills"],
                     steps=[Step("skills.remove", {"id": found[0]["id"]}, "Removes the skill and its permissions.")])
    if verb in ("install", "add"):
        if source:
            return Draft(understood=f"Install {name} from {source}.", capabilities=["apps"],
                         steps=[Step("apps.install", {"source": source, "id": name}, f"Installs {name} from {source}.")])
        results = ctx.probe.read("apps.search", {"query": name}, f"Searches the app sources for {name}.")
        found = [r for r in explain.items(results, ("results", "apps", "items")) if isinstance(r, dict) and r.get("source") in _SOURCES and r.get("id")]
        if not found:
            why = ctx.probe.failure("apps.search")
            return Draft(understood=f"Install {name}.", capabilities=["apps"],
                         notes=[f"I couldn't search for {name}: {why}" if why else f"No app called {name} was found in apt, snap or flatpak."])
        exact = [r for r in found if str(r.get("id")).lower() == name.lower() or str(r.get("name", "")).lower() == name.lower()]
        pick = (exact or found)[0]
        draft = Draft(understood=f"Install {pick.get('name') or pick['id']}.", capabilities=["apps"],
                      steps=[Step("apps.install", {"source": pick["source"], "id": pick["id"]}, f"Installs {pick['id']} from {pick['source']}.")])
        if len(found) > 1:
            draft.notes.append("Other matches: " + ", ".join(f"{r['id']} ({r['source']})" for r in found[1:5] if r is not pick) + ".")
        return draft
    listing = ctx.probe.read("apps.list", {}, f"Finds {name} among the installed apps.")
    candidates = [a for a in _installed(listing) if not source or a["source"] == source]
    pool = _pick(name, candidates, lambda a: a["names"])
    if len(pool) != 1:
        return Draft(understood=f"Remove {name}.", capabilities=["apps"],
                     notes=[f"I found {len(pool)} installed apps matching “{name}”" + (": " + ", ".join(f"{a['id']} ({a['source']})" for a in pool[:6]) if pool else "") + ". Name it exactly."])
    pick = pool[0]
    return Draft(understood=f"Remove {pick.get('name') or pick['id']}.", capabilities=["apps"],
                 steps=[Step("apps.remove", {"source": pick["source"], "id": pick["id"]}, f"Removes {pick['id']} ({pick['source']}); your files are kept.")])


# --- stopping an app ----------------------------------------------------------

@rule(r"\b(kill|force quit|quit|close|stop)\s+(?:the\s+)?(?:app\s+|process\s+|program\s+)?([\w.+-]{2,60})\b")
def stop_process(text, m, ctx):
    name = m.group(2)
    if name.lower() in ("the", "my", "it", "this", "that"):
        return None
    listing = ctx.probe.read("process.top", {"sort": "memory", "limit": 50}, f"Finds {name} among the running processes.")
    procs = [p for p in explain.items(listing, ("processes", "items", "top")) if isinstance(p, dict) and p.get("pid") is not None
             and name.lower() in str(explain._first(p, ("name", "command", "comm")) or "").lower()]
    if not procs:
        return Draft(understood=f"Stop {name}.", capabilities=["process"], notes=[f"No running process called {name} was found among the busiest 50."])
    force = bool(re.search(r"\b(kill|force)\b", text, re.I))
    steps = [Step("process.stop", {"pid": int(p["pid"]), "force": force}, f"{'Force-stops' if force else 'Asks to stop'} {explain.describe_process(p)}.")
             for p in procs[:5]]
    return Draft(understood=f"Stop {name}.", capabilities=["process"], steps=steps,
                 notes=["Processes owned by other users or the system can't be stopped this way."] if procs else [])


# --- simple status questions --------------------------------------------------

_STATUS = [
    (r"\b(disk|storage|space)\b", "disk.usage", "Show disk usage.", "disk"),
    (r"\bbattery|power status|charging\b", "power.status", "Show the battery and power state.", "power"),
    (r"\b(devices|hardware|usb|serial ports?|gpio)\b", "devices.list", "List the connected hardware.", "devices"),
    (r"\b(logged|signed) (in|on)\b|\b(login )?sessions\b", "sessions.list", "List who is signed in.", "sessions"),
    (r"\b(users|accounts)\b", "users.list", "List the user accounts.", "users"),
    (r"\b(containers?|toolbox(es)?|distrobox(es)?)\b", "containers.list", "List your containers.", "containers"),
    (r"\b(monitors?|displays?|screens?|resolutions?)\b", "display.list", "List the displays.", "display"),
    (r"\b(saved|known) (networks|connections)\b|\bnetwork (profiles|connections)\b", "network.connections",
     "List the saved network connections.", "network"),
    (r"\b(network|internet|ip address|online)\b", "network.status", "Show the network status.", "network"),
    (r"\b(rollback|recovery|restore point|snapshot)\b", "recovery.status", "Show the recovery state.", "recovery"),
    (r"\b(skills)\b", "skills.list", "List installed HANNAH skills.", "skills"),
    (r"\b(apps|applications|installed)\b", "apps.list", "List installed apps.", "apps"),
    (r"\b(time|clock|timezone|date)\b", "time.status", "Show the time settings.", "time"),
    (r"\b(status|summary|how is|how's|health|memory|ram|cpu|load)\b", "system.summary", "Summarize the system's state.", "system"),
]


@rule(r".")
def status_question(text, _m, ctx):
    for pattern, action, understood, category in _STATUS:
        if re.search(pattern, text, re.I):
            result = ctx.probe.read(action, {}, understood)
            answer = explain.describe(action, result) if result is not None else f"I couldn't read it: {ctx.probe.failure(action)}"
            return Draft(understood=understood, capabilities=[category], answer=answer)
    return None
