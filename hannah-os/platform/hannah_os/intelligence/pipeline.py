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
"""
from __future__ import annotations

import json
import os
import re
import threading
from typing import Any, Dict, List, Optional

from .. import __version__, api, models
from ..memory import Memory, SecretRejected, find_secret
from ..plan import Plan, Step
from ..rpc import RpcError
from . import config as configuration
from . import explain, rules
from .draft import ROBOTS_LINK, Draft, Probe
from .link import BrokerLink, Catalog
from .modelplan import ModelError, ModelPlanner, reachable
from .redact import Redactor

MAX_LIVE_PLANS = 50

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
}


def state_home() -> str:
    return os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")


def default_history_path() -> str:
    return os.path.join(state_home(), "hannah", "intelligence-plans.json")


class Intelligence:
    def __init__(self, broker: Optional[BrokerLink] = None, config: Optional[dict] = None, memory: Optional[Memory] = None,
                 redactor: Optional[Redactor] = None, history_path: Optional[str] = None, home: Optional[str] = None,
                 resources=None, servers=None):
        self.broker = broker or BrokerLink()
        self.config = config if config is not None else configuration.load()
        self.memory = memory
        self.redactor = redactor or Redactor.for_this_machine()
        self.history_path = history_path or default_history_path()
        self.home = home or os.path.expanduser("~")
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

    def ask(self, text: str, workspace: str = "default", cwd: Optional[str] = None) -> dict:
        text = (text or "").strip()
        if not text:
            raise RpcError("bad-request", "Say what you'd like done.")
        if len(text) > 4000:
            raise RpcError("bad-request", "The request is too long (4000 characters at most).")
        catalog = self.broker.catalog()
        notes: List[str] = []
        if catalog.source != "broker":
            notes.append("The HANNAH OS broker isn't reachable, so nothing can be inspected or run; this plan is a preview.")
        probe = Probe(self._run_read, catalog)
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
        plan = Plan(request=text, understood=draft.understood, capabilities=list(draft.capabilities), inspected=probe.inspected,
                    steps=[], source=source, workspace=workspace, notes=notes + list(draft.notes))
        for step in draft.steps:
            self._admit(plan, step, catalog)
        record = {"plan": plan, "answer": draft.answer}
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
        self._save_history()
        return self.view(record)

    def _rules_match(self, text: str) -> bool:
        return any(pattern.search(" ".join(text.split())) for name, pattern, _fn in rules.RULES if name != "status_question")

    def _admit(self, plan: Plan, step: Step, catalog: Catalog) -> None:
        """Steps 5 and 6: risk from the catalog, the decision from the broker; drop what can't be a step."""
        entry = catalog.get(step.action)
        if entry is None:
            plan.notes.append(f"“{step.action}” isn't an action this computer's broker has, so that step was left out.")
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
        return self.view(record)

    def _execute(self, plan: Plan, index: int, step: Step, confirmed: bool) -> None:
        if step.risk == "safety-critical":  # never, whatever the decision says
            step.status = "refused"
            return
        step.status = "running"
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
        plan.status = "failed" if bad else "done"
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
            pass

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
