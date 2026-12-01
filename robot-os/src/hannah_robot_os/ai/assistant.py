"""The operator's assistant: interpreted requests, routed through the existing paths.

  stop        the existing stop path at once (`stop_all`, e.g. every motor
              controller's stop through the motor manager). No approval: a stop
              only reduces what is happening.
  estop       the safety gateway's Safety Stop (its latched software stop),
              then the stop path.
  query       answered from the robot's own state (`read_state`); no motion.
  mission     held as a proposal until a named operator approves it. On
              approval the safety gateway is asked again (emergency stop,
              latch, fault, and whether the operating mode allows autonomous
              motion); only then is the mission, as written in the robot's own
              list, handed to `submit_mission` (the mission path, which runs
              its own checks). Proposals expire.

Nothing here sends a motor command. Every step is audited ("ai-assistant").
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from ..common import AuditLog, now_ms
from ..safety import modes
from .interpreter import Interpreter, Proposal

MISSION_SOURCE = "mission"   # the command source an approved mission runs under (not manual control)
PROPOSAL_TTL_MS = 120_000
MAX_PENDING = 20


@dataclass
class OperatorAssistant:
    interpreter: Interpreter
    gateway: Any                      # safety.gateway.SafetyGateway
    audit: AuditLog
    stop_all: Callable[[str], Any]    # the existing stop path
    submit_mission: Callable[[dict], Any] | None = None
    read_state: Callable[[], dict] = field(default_factory=lambda: dict)
    now: Callable[[], int] = now_ms
    proposal_ttl_ms: int = PROPOSAL_TTL_MS
    _pending: dict = field(default_factory=dict)

    def _emit(self, event: str, severity: str = "info", **data: Any) -> None:
        self.audit.emit("ai-assistant", event, severity=severity, **data)

    def request(self, text: Any, operator: str = "") -> dict:
        proposal = self.interpreter.interpret(text)
        self._emit("request_interpreted", operator=operator, proposal=proposal.id, kind=proposal.kind, intent=proposal.intent, matched_by=proposal.matched_by)
        result = proposal.to_dict()
        if proposal.kind == "stop":
            self.stop_all("operator asked the assistant to stop")
            self._emit("stop_sent", "warning", operator=operator, proposal=proposal.id)
            return {**result, "status": "stopped"}
        if proposal.kind == "estop":
            decision = self.gateway.set_mode("safety_stop", operator or "assistant")
            if not decision.allowed and self.gateway.operating_mode != "safety_stop":
                # Never leave an emergency stop request unanswered: engage the stop directly.
                self.gateway.set_estop(True)
            self.stop_all("operator asked the assistant for an emergency stop")
            self._emit("estop_sent", "warning", operator=operator, proposal=proposal.id)
            return {**result, "status": "emergency_stop_engaged"}
        if proposal.kind == "query":
            return {**result, "status": "answered", "answer": self._answer(proposal.intent or "")}
        if proposal.kind == "mission":
            self._expire()
            if len(self._pending) >= MAX_PENDING:
                oldest = min(self._pending, key=lambda key: self._pending[key][1])
                del self._pending[oldest]
            self._pending[proposal.id] = (proposal, int(self.now()))
            self._emit("mission_proposed", operator=operator, proposal=proposal.id, mission=proposal.mission_id)
            return {**result, "status": "pending_approval", "expiresAtMs": int(self.now()) + self.proposal_ttl_ms}
        self._emit("request_not_understood" if proposal.kind == "unknown" else "request_refused", "warning", operator=operator, proposal=proposal.id, reason=proposal.reason)
        return {**result, "status": proposal.kind}

    def _answer(self, intent: str) -> dict:
        try:
            state = self.read_state() or {}
        except Exception:  # noqa: BLE001 - a broken reader is an unknown answer, not a crash
            state = {}
        if intent == "query:battery":
            battery = state.get("battery")
            return {"battery": battery if isinstance(battery, dict) else {"percent": battery} if battery is not None else None, "known": battery is not None}
        return {
            "operatingMode": self.gateway.operating_mode,
            "safetyState": getattr(self.gateway.state, "value", str(self.gateway.state)),
            "estopActive": bool(self.gateway.estop_active),
            "estopLatched": bool(self.gateway.estop_latched),
            "fault": self.gateway.fault,
            **{key: state[key] for key in ("mission", "pose", "battery") if key in state},
        }

    def _expire(self) -> None:
        cutoff = int(self.now()) - self.proposal_ttl_ms
        for key in [key for key, (_, at) in self._pending.items() if at < cutoff]:
            del self._pending[key]
            self._emit("proposal_expired", proposal=key)

    def pending(self) -> list[dict]:
        self._expire()
        return [proposal.to_dict() for proposal, _ in self._pending.values()]

    def _gateway_refusal(self) -> str:
        gateway = self.gateway
        if gateway.estop_active:
            return "emergency stop active"
        if gateway.estop_latched:
            return "emergency stop latched; an operator must reset it"
        if gateway.fault:
            return f"fault active: {gateway.fault}"
        if not gateway.required_sensors_ok:
            return "required sensors not healthy"
        return modes.motion_refusal(gateway.operating_mode, MISSION_SOURCE)

    def approve(self, proposal_id: str, operator: str) -> dict:
        self._expire()
        if not isinstance(operator, str) or not operator.strip():
            self._emit("approval_refused", "warning", proposal=proposal_id, reason="operator required")
            return {"ok": False, "reason": "operator required"}
        entry = self._pending.pop(proposal_id, None)
        if entry is None:
            self._emit("approval_refused", "warning", proposal=proposal_id, operator=operator, reason="no such pending proposal")
            return {"ok": False, "reason": "no such pending proposal (it may have expired)"}
        proposal: Proposal = entry[0]
        refusal = self._gateway_refusal()
        if refusal:
            self._emit("approval_refused", "warning", proposal=proposal_id, operator=operator, reason=f"safety gateway: {refusal}")
            return {"ok": False, "reason": f"safety gateway: {refusal}"}
        if self.submit_mission is None:
            self._emit("approval_refused", "warning", proposal=proposal_id, operator=operator, reason="no mission path on this robot")
            return {"ok": False, "reason": "no mission path on this robot"}
        mission = {
            "missionId": proposal.mission_id,
            "capability": proposal.capability,
            "params": json.loads(json.dumps(proposal.params)),
            "origin": "operator-assistant",
            "approvedBy": operator,
            "proposal": proposal.id,
        }
        try:
            outcome = self.submit_mission(mission)
        except Exception as error:  # noqa: BLE001 - the mission path refused or failed
            self._emit("mission_submit_failed", "warning", proposal=proposal_id, operator=operator, error=type(error).__name__)
            return {"ok": False, "reason": f"the mission path refused it ({type(error).__name__})"}
        self._emit("mission_approved", proposal=proposal_id, operator=operator, mission=proposal.mission_id)
        return {"ok": True, "mission": mission, "outcome": outcome}

    def reject(self, proposal_id: str, operator: str) -> dict:
        entry = self._pending.pop(proposal_id, None)
        self._emit("proposal_rejected", proposal=proposal_id, operator=operator, existed=entry is not None)
        return {"ok": entry is not None}
