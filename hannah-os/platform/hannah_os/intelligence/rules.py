"""The deterministic planner: request patterns mapped to plan templates.

It needs no model, so it always works. Each rule recognises one kind of
request, reads whatever it needs to decide (through the Probe, read actions
only) and proposes steps that use only catalog actions. When a request is
ambiguous (which development environment? which Bluetooth device?) the rule
says what it needs to know instead of guessing.
"""
from __future__ import annotations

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
    if re.search(r"\b(wi-?fi|bluetooth|volume|sound)\b", text, re.I):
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

_SOURCES = ("apt", "snap", "flatpak")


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
                         steps=[Step("skills.install", {"package_path": ctx.path(path.group(1))}, "Checks the skill's signature and permissions and installs it for you.")])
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
    found = [a for a in explain.items(listing, ("apps", "items")) if isinstance(a, dict) and a.get("source") in _SOURCES
             and name.lower() in (str(a.get("id", "")) + " " + str(a.get("name", ""))).lower() and (not source or a.get("source") == source)]
    exact = [a for a in found if name.lower() in (str(a.get("id", "")).lower(), str(a.get("name", "")).lower())]
    pool = exact or found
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
    (r"\b(users|accounts)\b", "users.list", "List the user accounts.", "users"),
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
