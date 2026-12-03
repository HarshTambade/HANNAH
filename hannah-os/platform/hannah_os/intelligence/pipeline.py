"""The Intelligence pipeline: from a request in plain words to a verified report.

ask (steps 1-7)
    1 understand the request and 2 identify the capabilities it needs (the
      model planner when one is configured and reachable, otherwise the rules);
    3 inspect the current state with READ actions through the broker;
    4 produce a plan.Plan;
    5 check every step with the broker (broker.check);
    6 take each step's risk from the broker's catalog, never from a planner;
    7 mark what needs approval. A plan that only reads is run and reported
      straight away.
approve (steps 8-10)
    8 with the plan's hash, send each approved step to the broker as this user
      (confirmed, with the plan hash; polkit asks for the password itself);
    9 verify: the broker's own verification and, where useful, a read back;
   10 report in plain words what happened, step by step.

Safety-critical steps (robot motion) are never sent to the broker; they are
handed off to the Robots screen.

Around the steps:
- a desktop notification (notify.py) when a plan needs approval and when an
  approved or scheduled plan finishes (done, failed, or not verified);
- a recurring request ("... every morning") becomes a plan to schedule it
  (schedule.py), allowed only when every step is a read or a user-risk change;
- a request made for an agent or a workflow may only run the skills assigned
  to it (skills/assign.py);
- installing or removing an app: the step carries the package's source (and
  whether it is verified) and, for a Flatpak, its permissions, read with
  apps.info while planning, so the approval shows them; an install from an
  unverified source is refused before anyone is asked;
- opening an app (apps.launch) is the one step not sent to the broker: this
  service runs it in the person's own session after the same approval
  (apps/launch.py says why), and audits it;
- plan_app makes the same kind of plan from the Apps screen (launch, install,
  remove or update a named package) without going through words.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

from .. import __version__, api, models
from ..actions import REGISTRY
from ..apps import info as app_info
from ..apps import sources as app_sources
from ..apps.launch import Launcher, id_problem as desktop_id_problem
from ..memory import Memory, SecretRejected, find_secret
from ..memory_sync import MemoryStorage
from ..notify import Notifier
from ..plan import Plan, Step
from ..rpc import RpcError
from ..skills import assign as skill_assign
from . import config as configuration
from . import explain, rules
from . import schedule as scheduling
from .draft import ROBOTS_LINK, Draft, Probe
from .link import BrokerLink, Catalog
from .modelplan import ModelError, ModelPlanner, reachable
from .redact import Redactor
from .voice import Voice

log = logging.getLogger("hannah_os.intelligence")
ASSIGNEE = r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"

MAX_LIVE_PLANS = 50

# Steps this service runs itself, in the person's session, instead of sending them to the broker.
SESSION_ACTIONS = ("apps.launch",)
SESSION_DECISION = {"allowed": True, "needsConfirmation": True, "polkitAction": None,
                    "reason": "Opens an app in your own session, as you (run by your Intelligence Service, not the broker); "
                              "confirm it first."}
PACKAGE_STEPS = ("apps.install", "apps.remove")
APP_OPS = {"launch": "apps.launch", "install": "apps.install", "remove": "apps.remove", "update": "apps.update"}

# A read that shows whether a change took effect: action -> (read action, params from the step's params).
FOLLOW_UP = {
    "service.restart": ("service.status", lambda p: {"unit": p["unit"]}),
    "service.start": ("service.status", lambda p: {"unit": p["unit"]}),
    "service.stop": ("service.status", lambda p: {"unit": p["unit"]}),
    "bluetooth.connect": ("bluetooth.devices", lambda p: {}),
    "bluetooth.disconnect": ("bluetooth.devices", lambda p: {}),
    "wifi.connect": ("network.status", lambda p: {}),
    "wifi.disconnect": ("network.status", lambda p: {}),
    "audio.set_volume": ("audio.status", lambda p: {}),
    "updates.apply": ("updates.status", lambda p: {}),
    "apps.install": ("apps.list", lambda p: {}),
    "apps.remove": ("apps.list", lambda p: {}),
    "skills.install": ("skills.list", lambda p: {}),
    "skills.remove": ("skills.list", lambda p: {}),
    "skills.update": ("skills.list", lambda p: {}),
    "skills.assign": ("skills.list", lambda p: {}),
    "skills.unassign": ("skills.list", lambda p: {}),
    "skills.allow_unattended": ("skills.list", lambda p: {}),
    "timers.create": ("timers.list", lambda p: {}),
    "timers.remove": ("timers.list", lambda p: {}),
}


def state_home() -> str:
    return os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")


def default_history_path() -> str:
    return os.path.join(state_home(), "hannah", "intelligence-plans.json")


class Intelligence:
    def __init__(self, broker: Optional[BrokerLink] = None, config: Optional[dict] = None, memory: Optional[Memory] = None,
                 redactor: Optional[Redactor] = None, history_path: Optional[str] = None, home: Optional[str] = None,
                 resources=None, servers=None, notifier: Optional[Notifier] = None, storage: Optional[MemoryStorage] = None,
                 voice: Optional[Voice] = None, launcher: Optional[Launcher] = None):
        self.broker = broker or BrokerLink()
        self.config = config if config is not None else configuration.load()
        self.memory = memory
        self.redactor = redactor or Redactor.for_this_machine()
        self.notifier = notifier or Notifier(self.redactor, enabled=self.config.get("notifications", True) is not False)
        self.storage = storage if storage is not None else (MemoryStorage(memory, self.config, self.redactor) if memory is not None else None)
        self.voice = voice or Voice(self.config)
        self.history_path = history_path or default_history_path()
        self.home = home or os.path.expanduser("~")
        self.launcher = launcher or Launcher(home=self.home)
        self._resources = resources      # for tests: a models.Resources, or a callable returning one
        self._servers = servers          # for tests: detect_servers() replacement
        self._lock = threading.RLock()
        self._live: Dict[str, dict] = {}  # plan id -> {"plan": Plan, "answer": str|None, "secret": {step index: [names]}}

    # --- configuration and model choice -------------------------------------

    @property
    def privacy(self) -> str:
        return self.config.get("privacy", "local")

    def _endpoint(self, role: str, notes: List[str]):
        try:
            return configuration.endpoint(self.config, role)
        except configuration.ConfigError as error:
            notes.append(str(error))
            return None

    def choose_planner(self, text: str, workspace: str, catalog: Catalog, notes: List[str]) -> Optional[ModelPlanner]:
        """The model planner allowed for this request under the privacy mode, or None for the rules."""
        mode = self.privacy
        candidates = []
        if mode == "local":
            candidates.append(("local", self._endpoint("local", notes)))
        elif mode == "private":
            candidates.append(("private", self._endpoint("private", notes)))
        elif mode == "cloud":
            candidates.append(("cloud", self._endpoint("cloud", notes)))
        elif mode == "hybrid":
            candidates.append(("local", self._endpoint("local", notes)))
            cloud = self._endpoint("cloud", notes)
            if cloud is not None:
                if self.redactor.contains_system_data(text):
                    notes.append("This request mentions data about this computer, so in hybrid mode it isn't sent to the cloud model.")
                else:
                    candidates.append(("cloud", cloud))
        for role, endpoint in candidates:
            if endpoint is None:
                continue
            if not reachable(endpoint, timeout=min(3.0, endpoint.timeout)):
                notes.append(f"The {role} model ({endpoint.label}) isn't reachable, so it wasn't used.")
                continue
            remote = role == "cloud" or (mode in ("cloud", "hybrid") and endpoint.leaves_machine)
            memories: List[str] = []
            if role in ("local", "private") and self.memory is not None and self.config.get("memoryContext", True):
                memories = [m["text"] for m in self.memory.relevant(text, workspace)]
            return ModelPlanner(endpoint, catalog, self.redactor, redact_request=remote, memories=memories)
        return None

    # --- running reads ------------------------------------------------------

    def _run_read(self, action: str, params: dict) -> dict:
        return self.broker.run(action, params, confirmed=False)

    # --- ask ----------------------------------------------------------------

    def ask(self, text: str, workspace: str = "default", cwd: Optional[str] = None, agent: Optional[str] = None,
            workflow: Optional[str] = None, notify: Optional[bool] = False, allow_schedule: bool = True) -> dict:
        """Steps 1-7. `agent`/`workflow`: the request is made for one (only its assigned skills may run).
        `notify`: False shows a notification only when the plan needs approval; True also when it finishes
        here (reads only); None never (the caller notifies)."""
        text = (text or "").strip()
        if not text:
            raise RpcError("bad-request", "Say what you'd like done.")
        if len(text) > 4000:
            raise RpcError("bad-request", "The request is too long (4000 characters at most).")
        for label, value in (("agent", agent), ("workflow", workflow)):
            if value is not None and not (isinstance(value, str) and re.fullmatch(ASSIGNEE, value)):
                raise RpcError("bad-request", f"{label} must be a name of letters, digits, dots, dashes or underscores.")
        if agent and workflow:
            raise RpcError("bad-request", "A request is made for an agent or for a workflow, not both.")
        catalog = self.broker.catalog()
        notes: List[str] = []
        if catalog.source != "broker":
            notes.append("The HANNAH OS broker isn't reachable, so nothing can be inspected or run; this plan is a preview.")
        probe = Probe(self._run_read, catalog)
        assignee = {"agent": agent, "workflow": workflow} if (agent or workflow) else None
        recurrence = scheduling.parse_recurrence(text) if allow_schedule else None
        if recurrence is not None:
            plan, answer, refused = self._schedule_plan(text, recurrence, workspace, cwd, catalog, notes, probe, assignee)
        else:
            draft, source = self._draft(text, workspace, cwd, catalog, notes, probe)
            plan = Plan(request=text, understood=draft.understood, capabilities=list(draft.capabilities), inspected=probe.inspected,
                        steps=[], source=source, workspace=workspace, notes=notes + list(draft.notes))
            for step in draft.steps:
                self._admit(plan, step, catalog, assignee)
            answer, refused = draft.answer, False
        packages = self._describe_packages(plan, probe, catalog) if recurrence is None else {}
        return self._open(plan, {"answer": answer, "assignee": assignee, "refused": refused, "packages": packages}, notify)

    def _open(self, plan: Plan, extra: dict, notify: Optional[bool]) -> dict:
        """Keep the plan for approval, run its reads now, notify, save, and return its view."""
        record = {"plan": plan, **extra}
        with self._lock:
            self._live[plan.id] = record
            while len(self._live) > MAX_LIVE_PLANS:
                self._live.pop(next(iter(self._live)))
        # Reads run now: they need no approval.
        for index, step in enumerate(plan.steps):
            if step.status == "proposed" and step.risk == "read" and step.decision and step.decision.get("allowed") \
                    and not step.decision.get("needsConfirmation"):
                self._execute(plan, index, step, confirmed=False)
        if not any(s.status == "proposed" for s in plan.steps):
            self._finish(record)
            if notify:
                self._notify_finished(plan)
        elif notify is not None:
            self._notify_approval(plan)
        self._save_history()
        return self.view(record)

    # --- packages and apps -------------------------------------------------------

    def _describe_packages(self, plan: Plan, probe: Probe, catalog: Catalog) -> Dict[int, dict]:
        """apps.info for each install or remove step: its source, whether that is verified, its permissions.
        An install from an unverified source is refused here, before anyone is asked to approve it."""
        out: Dict[int, dict] = {}
        for index, step in enumerate(plan.steps):
            if step.action not in PACKAGE_STEPS or step.status != "proposed":
                continue
            source, package_id = step.params.get("source"), step.params.get("id")
            if not isinstance(source, str) or not isinstance(package_id, str):
                continue
            found = probe.read("apps.info", {"source": source, "id": package_id},
                               f"Looks up where {package_id} comes from and what it may do.") if "apps.info" in catalog else None
            if not isinstance(found, dict) or found.get("error"):
                why = found.get("error") if isinstance(found, dict) else (probe.failure("apps.info") or "this broker has no apps.info")
                out[index] = {"source": source, "id": package_id, "verified": None, "permissions": None,
                              "unavailable": f"Its source and permissions couldn't be read: {why}"}
                step.why += f" Source: {source} (not checked: {why})."
                continue
            details = app_info.summary(found)
            out[index] = details
            origin = details.get("origin") or details.get("originUrl") or source
            verdict = "verified" if details.get("verified") else "NOT verified" if details.get("verified") is False else "unchecked"
            step.why += f" Source: {source}, {origin} ({verdict})."
            if details.get("permissions"):
                step.why += " Permissions: " + " ".join(details["permissions"][:8])
            elif details.get("permissionsNote"):
                step.why += " " + details["permissionsNote"]
            if step.action == "apps.install" and details.get("verified") is False:
                step.status = "refused"
                step.error = {"code": "refused", "message": details.get("sourceProblem") or "That source isn't verified."}
        return out

    def _admit_session(self, plan: Plan, step: Step, catalog: Catalog) -> None:
        """A step this service runs itself (apps.launch): risk from the catalog, the check and the decision from here."""
        entry = catalog.get(step.action)
        local = REGISTRY.get(step.action)
        if entry is None and local is None:
            plan.notes.append(f"“{step.action}” isn't an action this computer has, so that step was left out.")
            return
        step.risk = entry.risk if entry is not None else local.risk.value
        errors = self.launcher.check(step.params)
        if errors:
            step.status = "refused"
            step.decision = {"allowed": False, "needsConfirmation": False, "polkitAction": None, "reason": errors[0]}
            step.error = {"code": "invalid-params", "message": errors[0]}
        else:
            step.decision = dict(SESSION_DECISION)
        plan.steps.append(step)

    def plan_app(self, op: str, params: Optional[dict], workspace: str = "default") -> dict:
        """A plan for one app operation from the Apps screen: launch {desktop_id}, install or remove {source, id},
        update {source?}. The same checks, package details and approval as a request in words; nothing runs here."""
        action = APP_OPS.get(op) if isinstance(op, str) else None
        if action is None:
            raise RpcError("bad-request", f"op must be one of {', '.join(APP_OPS)}.")
        params = dict(params or {})
        if op == "launch":
            problem = desktop_id_problem(params.get("desktop_id"))
            if set(params) != {"desktop_id"} or problem:
                raise RpcError("invalid-params", problem or "launch takes {desktop_id}.")
            what = params["desktop_id"]
            understood, why = f"Open {what}.", f"Opens {what} in your session."
        elif op in ("install", "remove"):
            source = "apt" if params.get("source") == "deb" else params.get("source")
            if set(params) != {"source", "id"} or source not in ("apt", "snap", "flatpak"):
                raise RpcError("invalid-params", f"{op} takes {{source: apt|snap|flatpak, id}}.")
            problem = app_sources.id_problem(source, params["id"])
            if problem:
                raise RpcError("invalid-params", problem)
            params = {"source": source, "id": params["id"]}
            understood = f"{'Install' if op == 'install' else 'Remove'} {params['id']} ({source})."
            why = f"Installs {params['id']} from {source}." if op == "install" else f"Removes {params['id']} ({source}); your files are kept."
        else:
            if set(params) - {"source"} or params.get("source") not in (None, "apt", "snap", "flatpak"):
                raise RpcError("invalid-params", "update takes {source?: apt|snap|flatpak}.")
            params = {"source": params["source"]} if params.get("source") else {}
            understood = f"Update your {params['source'] + ' ' if params.get('source') else ''}apps."
            why = "Updates installed apps to their latest versions."
        if not self._valid_workspace(workspace):
            raise RpcError("bad-request", "workspace must be letters, digits, dots, dashes or underscores.")
        catalog = self.broker.catalog()
        notes: List[str] = []
        if catalog.source != "broker":
            notes.append("The HANNAH OS broker isn't reachable, so nothing can be inspected or run; this plan is a preview.")
        probe = Probe(self._run_read, catalog)
        plan = Plan(request=f"apps {op} " + " ".join(str(v) for v in params.values()), understood=understood,
                    capabilities=["apps"], inspected=probe.inspected, steps=[], source="app", workspace=workspace, notes=notes)
        self._admit(plan, Step(action=action, params=params, why=why), catalog)
        packages = self._describe_packages(plan, probe, catalog)
        return self._open(plan, {"answer": None, "assignee": None, "refused": False, "packages": packages}, None)

    def _draft(self, text: str, workspace: str, cwd: Optional[str], catalog: Catalog, notes: List[str],
               probe: Probe) -> Tuple[Draft, str]:
        """Steps 1-3: the model planner when allowed and reachable, else the rules."""
        draft: Optional[Draft] = None
        source = "rules"
        planner = self.choose_planner(text, workspace, catalog, notes)
        if planner is not None:
            try:
                draft, removed = planner.plan(text)
                source = planner.name
                if planner.redact_request:
                    host = planner.endpoint.label
                    notes.append(f"Your request was sent to {host} to plan it" +
                                 (f", after removing {', '.join(removed)}." if removed else ".") +
                                 " Only the request and the action list were sent; nothing read from this computer.")
                if not draft.steps and not draft.matched:
                    draft = None
            except ModelError as error:
                notes.append(f"The model couldn't plan this ({error}); the built-in rules were used instead.")
                draft = None
        if draft is None or (not draft.steps and source != "rules" and self._rules_match(text)):
            if draft is not None:
                notes.append("The model proposed no steps; the built-in rules were used instead.")
            draft = rules.plan(text, rules.RuleContext(probe=probe, home=self.home, cwd=cwd))
            source = "rules"
        return draft, source

    def _schedule_plan(self, text: str, recurrence: Tuple[str, str], workspace: str, cwd: Optional[str], catalog: Catalog,
                       notes: List[str], probe: Probe, assignee: Optional[dict]) -> Tuple[Plan, Optional[str], bool]:
        """A recurring request: plan the request itself as a preview (nothing is run but reads), and if every
        step may run unattended, propose one step, timers.create, recording exactly which actions it may use."""
        inner, calendar = recurrence
        when = scheduling.describe(calendar)
        draft, source = self._draft(inner, workspace, cwd, catalog, notes, probe)
        preview = Plan(request=inner, understood=draft.understood, capabilities=[], inspected=[], steps=[], source=source,
                       workspace=workspace)
        for step in draft.steps:
            self._admit(preview, step, catalog, assignee)
        plan = Plan(request=text, understood=f"Run “{inner}” {when}, as you, without asking each time.",
                    capabilities=sorted(set(draft.capabilities) | {"timers"}), inspected=probe.inspected, steps=[],
                    source=source, workspace=workspace, notes=notes + list(draft.notes) + preview.notes)
        problems: List[str] = []
        actions: List[str] = []
        for step in preview.steps:
            entry = catalog.get(step.action)
            title = entry.title if entry else step.action
            if step.risk not in scheduling.SCHEDULABLE_RISKS:
                problems.append(f"{title} ({step.action}) is {step.risk}: it needs a person at the computer"
                                f"{' and an administrator' if step.risk in ('privileged', 'destructive', 'hardware') else ''},"
                                " so it can't run unattended.")
            elif step.status == "refused":
                problems.append(f"{title} ({step.action}) can't run: {(step.error or {}).get('message') or 'refused'}")
            else:
                actions.append(step.action)
        actions += [item["action"] for item in probe.inspected if not item.get("error")]
        if not preview.steps and not (draft.matched and (draft.answer or probe.inspected)):
            problems.append(f"I couldn't work out what to do for “{inner}”, so there's nothing to schedule.")
        if problems:
            plan.understood = f"Schedule “{inner}” {when}: not possible."
            plan.notes += ["Nothing was scheduled. " + problems[0]] + problems[1:]
            return plan, None, True
        params = {"name": scheduling.job_name(inner, calendar), "schedule": calendar, "request": inner,
                  "actions": sorted(set(actions)), "workspace": workspace if self._valid_workspace(workspace) else "default"}
        why = (f"Each run plans “{inner}” again and only goes ahead if it needs nothing beyond: "
               f"{', '.join(params['actions']) or 'reading the system'}.")
        self._admit(plan, Step(action="timers.create", params=params, why=why), catalog, assignee)
        return plan, None, False

    def _rules_match(self, text: str) -> bool:
        return any(pattern.search(" ".join(text.split())) for name, pattern, _fn in rules.RULES if name != "status_question")

    def _admit(self, plan: Plan, step: Step, catalog: Catalog, assignee: Optional[dict] = None) -> None:
        """Steps 5 and 6: risk from the catalog, the decision from the broker; drop what can't be a step."""
        if step.action in SESSION_ACTIONS:
            self._admit_session(plan, step, catalog)
            return
        entry = catalog.get(step.action)
        if entry is None:
            plan.notes.append(f"“{step.action}” isn't an action this computer's broker has, so that step was left out.")
            return
        if assignee and step.action == "skills.run" and isinstance(step.params.get("id"), str) \
                and not skill_assign.allowed(step.params["id"], assignee.get("agent"), assignee.get("workflow"), self.home):
            who = f"the agent {assignee['agent']}" if assignee.get("agent") else f"the workflow {assignee['workflow']}"
            plan.notes.append(f"The skill {step.params['id']} isn't assigned to {who}, so that step was left out "
                              f"(assign it with skills.assign).")
            return
        # Safety-critical steps are handed off before their parameters matter: which robot and which
        # mission are chosen on the Robots screen, and nothing about them is ever run here.
        if not entry.is_safety_critical:
            errors = entry.check(step.params)
            if errors:
                plan.notes.append(f"The step {step.action} was left out because its parameters are invalid: {'; '.join(errors[:3])}.")
                return
        step.risk = entry.risk
        if entry.is_safety_critical:
            step.decision = {"allowed": False, "needsConfirmation": False, "polkitAction": None,
                             "reason": "Robot and machine motion is never run here; it goes through the robot's safety chain."}
            step.status = "refused"
            step.result = {"handedOffTo": ROBOTS_LINK, "screen": "Robots"}
            if not any(ROBOTS_LINK in n for n in plan.notes):
                plan.notes.append(f"{entry.title} is safety-critical, so it was handed to the Robots screen ({ROBOTS_LINK}); nothing was run here.")
            plan.steps.append(step)
            return
        step.decision = self.broker.check(step.action, step.params)
        if not step.decision.get("allowed"):
            step.status = "refused"
            step.error = {"code": step.decision.get("code", "not-authorized"), "message": step.decision.get("reason", "")}
        elif not entry.available:
            step.status = "refused"
            step.error = {"code": "unavailable", "message": f"It can't run on this computer: {', '.join(entry.missing) or 'a tool is missing'} isn't installed."}
        plan.steps.append(step)

    # --- approve ------------------------------------------------------------

    def approve(self, plan_id: str, plan_hash: str, steps: Optional[List[int]] = None) -> dict:
        with self._lock:
            record = self._live.get(plan_id)
            if record is None:
                raise RpcError("bad-request", "There's no plan with that id waiting for approval (it may have expired).")
            plan: Plan = record["plan"]
            if plan.hash != plan_hash:
                raise RpcError("not-authorized", "The approval doesn't match this plan (its hash differs), so nothing was run.")
            if plan.status != "proposed":
                raise RpcError("bad-request", f"This plan is already {plan.status}.")
            pending = [i for i, s in enumerate(plan.steps) if s.status == "proposed"]
            if steps is None:
                chosen = pending
            else:
                if not isinstance(steps, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in steps):
                    raise RpcError("bad-request", "steps must be a list of step numbers (0-based).")
                bad = [i for i in steps if i not in pending]
                if bad:
                    raise RpcError("bad-request", f"Step(s) {', '.join(map(str, bad))} aren't waiting for approval.")
                chosen = sorted(set(steps))
            plan.status = "running"
        stop_reason = None
        for index in pending:
            step = plan.steps[index]
            if index not in chosen:
                step.status = "skipped"
                step.error = {"code": "not-approved", "message": "You didn't approve this step."}
                continue
            if stop_reason:
                step.status = "skipped"
                step.error = {"code": "not-run", "message": stop_reason}
                continue
            self._execute(plan, index, step, confirmed=True)
            if step.status in ("failed", "refused", "not-verified"):
                stop_reason = f"Not run because step {index + 1} ({step.action}) didn't succeed."
        self._finish(record)
        self._save_history()
        self._notify_finished(plan)
        return self.view(record)

    # --- notifications ------------------------------------------------------

    def _notify_approval(self, plan: Plan) -> None:
        waiting = [s for s in plan.steps if s.status == "proposed"]
        if not waiting:
            return
        catalog = self.broker.catalog()
        titles = [(catalog.get(s.action).title if catalog.get(s.action) else s.action) for s in waiting[:3]]
        body = f"{plan.understood}\nWaiting for you: {', '.join(titles)}" + (f" and {len(waiting) - 3} more" if len(waiting) > 3 else "") + "."
        self._notify("HANNAH needs your approval", body, "normal")

    def _notify_finished(self, plan: Plan) -> None:
        done = [s for s in plan.steps if s.status not in ("skipped",)]
        if plan.status == "done":
            summary, urgency = "HANNAH: done", "low"
        elif any(s.status == "failed" for s in done) or not any(s.status == "not-verified" for s in done):
            summary, urgency = "HANNAH: it didn't work", "normal"
        else:
            summary, urgency = "HANNAH: done, but not confirmed", "normal"
        lines = (plan.report or plan.understood or "").splitlines()
        self._notify(summary, "\n".join(lines[:4]), urgency)

    def _notify(self, summary: str, body: str, urgency: str) -> None:
        try:
            self.notifier.send(summary, body, urgency)
        except Exception as error:  # a notification must never break a plan
            log.info("notification failed: %s", error)

    # --- scheduled requests --------------------------------------------------

    def run_scheduled(self, name: str) -> dict:
        """What a timer runs (hannah-os ask --scheduled NAME): plan the job's request again and run it only when every
        step waiting for approval is one the person approved when scheduling it, and only reads and user changes."""
        try:
            job = scheduling.load_job(name, self.home)
        except scheduling.ScheduleError as error:
            self._notify("HANNAH: a scheduled request didn't run", str(error), "normal")
            raise RpcError("bad-request", str(error))
        allowed = set(job["actions"])
        view = self.ask(job["request"], job["workspace"], notify=None, allow_schedule=False)
        with self._lock:
            record = self._live.get(view["id"])
        plan: Plan = record["plan"]
        plan.notes.append(f"Scheduled request {name} ({scheduling.describe(job['schedule'])}).")
        waiting = [s for s in plan.steps if s.status == "proposed"]
        blocked = [s for s in waiting if s.risk not in scheduling.SCHEDULABLE_RISKS or s.action not in allowed]
        if blocked:
            reasons = [f"{s.action} ({s.risk})" for s in blocked]
            self.cancel(plan.id)
            plan.status = "failed"
            plan.report = (f"The scheduled request “{job['request']}” now needs {', '.join(reasons)}, which wasn't approved "
                           "for running unattended, so nothing was run. Ask for it yourself to see the plan.")
            self._save_history()
            self._notify("HANNAH: a scheduled request didn't run", plan.report, "normal")
            return self.view(record)
        if waiting:
            return self.approve(plan.id, plan.hash)   # notifies when it finishes
        self._notify_finished(plan)
        return self.view(record)

    def _execute(self, plan: Plan, index: int, step: Step, confirmed: bool) -> None:
        if step.risk == "safety-critical":  # never, whatever the decision says
            step.status = "refused"
            return
        step.status = "running"
        if step.action in SESSION_ACTIONS:
            if not confirmed:   # a user-risk step never runs without the approval
                step.status, step.error = "refused", {"code": "needs-confirmation", "message": "Approve it first."}
                return
            outcome = self.launcher.run(step.params, plan_hash=plan.hash, request_id=f"{plan.id}:{index}")
        else:
            outcome = self.broker.run(step.action, step.params, confirmed=confirmed, plan_hash=plan.hash if confirmed else None,
                                      request_id=f"{plan.id}:{index}")
        if not outcome.get("ok"):
            error = outcome.get("error") or {"code": "failed", "message": "It failed."}
            step.error = {"code": error.get("code"), "message": error.get("message")}
            step.status = {"refused": "refused", "not-authorized": "refused", "needs-confirmation": "refused",
                           "not-verified": "not-verified"}.get(error.get("code"), "failed")
            if error.get("code") == "not-verified" and isinstance(error.get("data"), dict):
                step.verification = error["data"].get("verification") or error["data"]
            return
        step.result = outcome.get("result")
        verification = outcome.get("verification")
        step.verification = dict(verification) if isinstance(verification, dict) else None
        if step.verification is not None and step.verification.get("verified") is False:
            step.status = "not-verified"
        else:
            step.status = "done"
        follow = FOLLOW_UP.get(step.action) if step.risk != "read" else None
        if follow:
            read_action, make = follow
            try:
                params = make(step.params)
            except (KeyError, TypeError):
                params = None
            if params is not None and read_action in self.broker.catalog():
                back = self._run_read(read_action, params)
                follow_up = {"action": read_action, "params": params}
                if back.get("ok"):
                    follow_up["result"] = back.get("result")
                    follow_up["summary"] = explain.describe(read_action, back.get("result"))
                else:
                    follow_up["error"] = back.get("error")
                step.verification = dict(step.verification or {})
                step.verification["followUp"] = follow_up

    # --- report -------------------------------------------------------------

    def _finish(self, record: dict) -> None:
        plan: Plan = record["plan"]
        handed = lambda s: isinstance(s.result, dict) and bool(s.result.get("handedOffTo"))
        executed = [s for s in plan.steps if s.status != "skipped" and not handed(s)]
        bad = [s for s in executed if s.status in ("failed", "not-verified", "refused")]
        plan.status = "failed" if bad or record.get("refused") else "done"
        if bad and len(bad) < len(executed):
            plan.notes.append(f"{len(executed) - len(bad)} of {len(executed)} steps succeeded.")
        plan.report = self.report(plan, record.get("answer"))
        self._remember(plan, record)

    def report(self, plan: Plan, answer: Optional[str]) -> str:
        lines = [plan.understood]
        if answer:
            lines.append(answer)
        for number, step in enumerate(plan.steps, 1):
            entry = self.broker.catalog().get(step.action)
            title = entry.title if entry else step.action
            lines.append(f"{number}. {title} — {self._step_words(step)}")
        if plan.inspected and not answer:
            looked = ", ".join(sorted({i["action"] for i in plan.inspected}))
            lines.append(f"Looked at: {looked}.")
        lines += plan.notes
        return "\n".join(line for line in lines if line)

    @staticmethod
    def _step_words(step: Step) -> str:
        if isinstance(step.result, dict) and step.result.get("handedOffTo"):
            return f"handed to the Robots screen ({step.result['handedOffTo']}); nothing was run here."
        error = (step.error or {}).get("message") or ""
        if step.status == "done":
            detail = (step.verification or {}).get("detail")
            follow = (step.verification or {}).get("followUp") or {}
            words = "done" + (f" and checked: {detail}" if detail else "")
            if follow.get("summary"):
                words += f" Read back: {follow['summary']}"
            if step.risk == "read" and step.result is not None:
                words += f": {explain.describe(step.action, step.result)}"
            return words
        if step.status == "not-verified":
            detail = (step.verification or {}).get("detail") or error
            return f"ran, but the result couldn't be confirmed{': ' + detail if detail else ''}."
        if step.status == "failed":
            return f"failed: {error or 'no reason given'}."
        if step.status == "refused":
            return f"not run: {error or (step.decision or {}).get('reason', 'refused')}"
        if step.status == "skipped":
            return f"skipped: {error}" if error else "skipped."
        return step.status

    # --- memory -------------------------------------------------------------

    def _remember(self, plan: Plan, record: dict) -> None:
        if self.memory is None or record.get("remembered"):
            return
        record["remembered"] = True
        request = self._mask_request(plan)
        done = [s.action for s in plan.steps if s.status == "done"]
        other = [f"{s.action} {s.status}" for s in plan.steps if s.status != "done"]
        outcome = ("did " + ", ".join(done) if done else "answered" if record.get("answer") else "no action") + \
            (f"; {', '.join(other)}" if other else "")
        text = f"Asked: {request} -> {plan.status}: {outcome}"
        if find_secret(text):
            text = f"Asked: {plan.understood} -> {plan.status}: {outcome}"
        try:
            self.memory.remember(text[:1000], "activity", plan.workspace if self._valid_workspace(plan.workspace) else "default",
                                 source="intelligence", meta={"plan": plan.id, "source": plan.source})
            self.memory.apply_retention(self.config.get("retention"))
        except (SecretRejected, ValueError):
            return
        self.memory_changed()

    def memory_changed(self) -> None:
        """Keep the private copy or the encrypted server copy current (memory_sync.py); never for local storage."""
        if self.storage is not None:
            try:
                self.storage.changed()
            except Exception as error:  # the copy failing never loses the memory itself
                log.warning("memory storage update failed: %s", error)

    @staticmethod
    def _valid_workspace(workspace: str) -> bool:
        return bool(re.fullmatch(r"[A-Za-z0-9._-]{1,64}", workspace or ""))

    def _secret_values(self, plan: Plan) -> List[str]:
        catalog = self.broker.catalog()
        values = []
        for step in plan.steps:
            entry = catalog.get(step.action)
            for name in (entry.secret_params() if entry else []):
                if isinstance(step.params.get(name), str) and step.params[name]:
                    values.append(step.params[name])
        return values

    def _mask_request(self, plan: Plan) -> str:
        text = plan.request
        for value in self._secret_values(plan):
            text = text.replace(value, "•••")
        return text

    # --- views and history --------------------------------------------------

    def view(self, record: dict, masked: bool = False) -> dict:
        plan: Plan = record["plan"]
        data = plan.to_json()
        data["answer"] = record.get("answer")
        data["approvable"] = plan.status == "proposed" and any(s.status == "proposed" for s in plan.steps)
        data["handoff"] = ROBOTS_LINK if any(isinstance(s.result, dict) and s.result.get("handedOffTo") for s in plan.steps) else None
        catalog = self.broker.catalog()
        for index, step in enumerate(data["steps"]):
            entry = catalog.get(step["action"])
            step["index"] = index
            step["title"] = entry.title if entry else step["action"]
            step["needsApproval"] = step["status"] == "proposed" and bool((step.get("decision") or {}).get("needsConfirmation"))
            package = (record.get("packages") or {}).get(index)
            if package is not None:
                step["package"] = package
            if masked and entry:
                for name in entry.secret_params():
                    if name in step["params"]:
                        step["params"][name] = "•••"
        if masked:
            data["request"] = self._mask_request(plan)
        return data

    def cancel(self, plan_id: str) -> dict:
        with self._lock:
            record = self._live.get(plan_id)
            if record is None:
                raise RpcError("bad-request", "There's no plan with that id.")
            plan = record["plan"]
            if plan.status != "proposed":
                raise RpcError("bad-request", f"This plan is already {plan.status}.")
            plan.status = "cancelled"
            for step in plan.steps:
                if step.status == "proposed":
                    step.status = "skipped"
            plan.report = "Cancelled; nothing was run."
        self._save_history()
        return self.view(record)

    def plans(self, limit: int = 20) -> List[dict]:
        with self._lock:
            live = {pid: self.view(rec) for pid, rec in self._live.items()}
        history = [p for p in self._load_history() if p.get("id") not in live]
        merged = list(live.values()) + history
        merged.sort(key=lambda p: p.get("created", 0), reverse=True)
        return merged[:limit]

    def _load_history(self) -> List[dict]:
        try:
            with open(self.history_path, encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save_history(self) -> None:
        with self._lock:
            current = {pid: self.view(rec, masked=True) for pid, rec in self._live.items()}
        for item in current.values():
            item["approvable"] = False  # a saved copy is history; approval needs the live plan
        old = [p for p in self._load_history() if p.get("id") not in current]
        items = sorted(old + list(current.values()), key=lambda p: p.get("created", 0), reverse=True)[:MAX_LIVE_PLANS]
        directory = os.path.dirname(self.history_path)
        try:
            os.makedirs(directory, mode=0o700, exist_ok=True)
            tmp = self.history_path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(items, handle, default=str)
            os.replace(tmp, self.history_path)
        except OSError:
            pass

    # --- the other methods ------------------------------------------------------

    def hello(self) -> dict:
        notes: List[str] = []
        roles = {"local": ["local"], "private": ["private"], "cloud": ["cloud"], "hybrid": ["local", "cloud"]}[self.privacy]
        model_info = []
        for role in roles:
            endpoint = self._endpoint(role, notes)
            if endpoint is not None:
                model_info.append({"role": role, "model": endpoint.model, "endpoint": endpoint.endpoint,
                                   "leavesMachine": endpoint.leaves_machine, "reachable": reachable(endpoint, timeout=2.0)})
        return {"protocol": api.PROTOCOL_VERSION, "version": __version__, "service": "hannah-intelligence",
                "privacy": self.privacy, "models": model_info, "modelReachable": any(m["reachable"] for m in model_info),
                "planner": "model" if any(m["reachable"] for m in model_info) else "rules",
                "broker": {"socket": self.broker.path, "reachable": self.broker.reachable()},
                "memoryStorage": self.storage.status() if self.storage is not None else None,
                "notifications": self.notifier.enabled, "voice": self.voice.status(),
                "config": configuration.public_view(self.config), "notes": notes}

    def read(self, action: str, params: Optional[dict] = None) -> Any:
        outcome = self._run_read(action, params or {})
        if not outcome.get("ok"):
            error = outcome.get("error") or {}
            raise RpcError(error.get("code") or "failed", error.get("message") or f"{action} failed.")
        return outcome.get("result")

    def apps(self) -> dict:
        out: Dict[str, Any] = {}
        for key, action in (("apps", "apps.list"), ("skills", "skills.list")):
            try:
                out[key] = self.read(action)
            except RpcError as error:
                out[key] = None
                out.setdefault("errors", {})[key] = error.message
        return out

    def models_recommend(self, preferences: Optional[dict] = None) -> dict:
        resources = self._resources() if callable(self._resources) else self._resources
        if resources is None:
            resources = models.read_resources()
        servers = self._servers() if callable(self._servers) else self._servers
        if servers is None:
            servers = models.detect_servers()
        prefs = dict(self.config.get("preferences") or {})
        prefs.setdefault("privacy", self.privacy)
        prefs.update(preferences or {})
        return models.recommend(resources, prefs, servers)
