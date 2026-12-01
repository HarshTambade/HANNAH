"""Offline interpretation of an operator's plain-language request.

The interpreter maps what a person says ("go to the charging dock", "start the
inspection route", "stop", "what's your battery") to one of a closed set of
intents:

  stop            stop motion now (the existing stop path; no approval needed)
  estop           emergency stop (the gateway's latched Safety Stop)
  query:battery   read-only answers from the robot's own state
  query:status
  mission:<id>    one of the missions on this robot's own approved list

It never produces a motion command: a proposal carries a mission id, that
mission's capability and the parameters written in the robot's own mission
list, never a speed or a velocity. A request that tries to name a speed,
velocity, distance-per-second or a raw topic ("cmd_vel") is refused, even when
it also names an approved mission. Words that mean stop always win, so "stop"
inside any sentence stops (stopping when it wasn't meant is the safe mistake).

A local model can be given (local_model.py). It is asked only after the
stop and refusal rules have run, it may only pick an intent id from the
allowlist, and an answer outside the list is ignored in favour of the rules.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

# The mission capabilities a proposal may carry (the robot runtime's MOTION set).
MISSION_CAPABILITIES = frozenset({"navigate_to", "return_to_dock", "inspect_area"})
QUERIES = {
    "query:battery": ("battery", "charge level", "how much charge", "charged", "power level", "how much power", "percent"),
    "query:status": ("status", "what are you doing", "how are you", "state", "are you ok", "report"),
}
ESTOP_PHRASES = ("emergency stop", "e stop", "estop", "e-stop", "kill switch", "emergency")
STOP_WORDS = ("stop", "halt", "freeze", "abort", "cancel", "hold position", "stand still", "don't move", "do not move")
# What a request may not contain: anything that is a speed or a raw motion command.
_VELOCITY = re.compile(
    r"(\d+(\.\d+)?\s*(m/s|mps|km/h|kph|mph|rpm|rad/s|deg/s|meters? per|metres? per|miles? per|feet per|degrees? per|radians? per))"
    r"|\b(velocity|velocities|speed|speeds|fast|faster|fastest|accelerate|acceleration|throttle|cmd_vel|cmd vel|twist|linear_x|angular_z|linear x|angular z|pwm|duty cycle)\b"
    r"|\b(full|max|maximum|top)\s+(speed|power|throttle)\b"
    r"|\b(drive|move|go|turn|rotate|spin|reverse|back up|forward|backward)\s+(-?\d+(\.\d+)?)\b"
)
# Parameter names a mission on the approved list may never carry: speeds come from the robot's limits.
_FORBIDDEN_PARAM = re.compile(r"(speed|velocity|vel|accel|linear|angular|throttle|pwm|duty|rpm|cmd)", re.I)
_STOPWORDS = {"the", "a", "an", "to", "please", "can", "you", "could", "would", "go", "start", "run", "do", "begin", "now", "your", "my", "me", "on", "of", "and", "is", "it", "what", "s", "hannah", "robot", "hey", "ok", "okay", "for", "with", "at"}
MAX_TEXT = 500
MATCH_THRESHOLD = 0.75
TOKEN_MATCH_WEIGHT = 0.85


class CatalogError(ValueError):
    pass


@dataclass(frozen=True)
class ApprovedMission:
    id: str
    title: str
    capability: str
    phrases: tuple
    params: dict = field(default_factory=dict)


def _forbidden_keys(value: Any, path: str = "") -> list[str]:
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            where = f"{path}.{key}" if path else str(key)
            if _FORBIDDEN_PARAM.search(str(key)):
                found.append(where)
            found += _forbidden_keys(item, where)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found += _forbidden_keys(item, f"{path}[{index}]")
    return found


def parse_missions(data: Any) -> list[ApprovedMission]:
    """The robot's own approved mission list. Refuses anything that could carry a speed."""
    if not isinstance(data, list):
        raise CatalogError("the mission list must be a JSON list")
    missions, seen = [], set()
    for item in data:
        if not isinstance(item, dict):
            raise CatalogError("each mission must be an object")
        mission_id = str(item.get("id", ""))
        if not re.match(r"^[a-z0-9][a-z0-9_-]{0,63}$", mission_id) or mission_id in seen:
            raise CatalogError(f"bad or repeated mission id {mission_id!r}")
        seen.add(mission_id)
        capability = item.get("capability")
        if capability not in MISSION_CAPABILITIES:
            raise CatalogError(f"{mission_id}: capability {capability!r} isn't a mission capability")
        params = item.get("params") or {}
        if not isinstance(params, dict):
            raise CatalogError(f"{mission_id}: params must be an object")
        bad = _forbidden_keys(params)
        if bad:
            raise CatalogError(f"{mission_id}: a mission never carries a speed or motion setting ({', '.join(bad)})")
        phrases = item.get("phrases") or []
        if not isinstance(phrases, list) or not all(isinstance(phrase, str) and phrase.strip() for phrase in phrases):
            raise CatalogError(f"{mission_id}: phrases must be a list of text")
        title = str(item.get("title") or mission_id)
        missions.append(ApprovedMission(mission_id, title, capability, tuple([title, mission_id.replace("-", " ").replace("_", " "), *phrases]), json.loads(json.dumps(params))))
    return missions


def load_missions(path: str | Path) -> list[ApprovedMission]:
    return parse_missions(json.loads(Path(path).read_text(encoding="utf-8")))


@dataclass
class Proposal:
    id: str
    kind: str                       # stop | estop | query | mission | unknown | refused
    text: str
    intent: str | None = None
    mission_id: str | None = None
    title: str | None = None
    capability: str | None = None
    params: dict = field(default_factory=dict)
    requires_approval: bool = False
    matched_by: str = "rules"       # rules | model
    confidence: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def normalize(text: str) -> str:
    text = str(text or "")[:MAX_TEXT].lower().replace("’", "'")
    text = text.replace("e-stop", "e stop")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9'/._ -]", " ", text)).strip()


def _tokens(text: str) -> set[str]:
    return {token for token in re.split(r"[^a-z0-9]+", text.replace("'s", "")) if token and token not in _STOPWORDS}


def _phrase_score(phrase: str, text: str, words: set[str]) -> float:
    phrase = normalize(phrase)
    if not phrase:
        return 0.0
    if re.search(rf"(^|\s){re.escape(phrase)}($|\s)", text):
        return 1.0
    wanted = _tokens(phrase)
    if not wanted:
        return 0.0
    # Words without the exact phrase count for less, so an exact phrase elsewhere wins.
    return TOKEN_MATCH_WEIGHT * len(wanted & words) / len(wanted)


def _has(text: str, phrases: tuple) -> bool:
    return any(re.search(rf"(^|[^a-z]){re.escape(phrase)}($|[^a-z])", text) for phrase in phrases)


class Interpreter:
    """Rule-based, offline. `chooser` is an optional local model (LocalModelChooser)."""

    def __init__(self, missions: list[ApprovedMission], chooser: Any = None, new_id: Callable[[], str] | None = None) -> None:
        self.missions = {mission.id: mission for mission in missions}
        self.chooser = chooser
        self._new_id = new_id or (lambda: f"prop_{uuid.uuid4().hex[:12]}")

    def allowlist(self) -> dict[str, str]:
        """Every intent id this robot can propose, with a short description (what a model may pick from)."""
        intents = {"query:battery": "report the battery level", "query:status": "report the robot's state"}
        intents.update({f"mission:{mission.id}": mission.title for mission in self.missions.values()})
        return intents

    def _proposal(self, kind: str, text: str, **fields: Any) -> Proposal:
        return Proposal(id=self._new_id(), kind=kind, text=str(text or "")[:MAX_TEXT], **fields)

    def _from_intent(self, intent: str, text: str, matched_by: str, confidence: float) -> Proposal:
        if intent.startswith("query:"):
            return self._proposal("query", text, intent=intent, matched_by=matched_by, confidence=confidence)
        mission = self.missions[intent.split(":", 1)[1]]
        return self._proposal("mission", text, intent=intent, mission_id=mission.id, title=mission.title, capability=mission.capability,
                              params=json.loads(json.dumps(mission.params)), requires_approval=True, matched_by=matched_by, confidence=confidence)

    def _rules(self, text: str) -> tuple[str | None, float, str]:
        words = _tokens(text)
        scored = []
        for mission in self.missions.values():
            score = max(_phrase_score(phrase, text, words) for phrase in mission.phrases)
            scored.append((score, f"mission:{mission.id}"))
        for intent, phrases in QUERIES.items():
            scored.append((1.0 if _has(text, phrases) else 0.0, intent))
        scored.sort(key=lambda item: -item[0])
        if not scored or scored[0][0] < MATCH_THRESHOLD:
            return None, scored[0][0] if scored else 0.0, "no approved mission or question matches"
        if len(scored) > 1 and scored[1][0] >= MATCH_THRESHOLD and scored[0][0] - scored[1][0] < 0.1:
            return None, scored[0][0], f"ambiguous: {scored[0][1]} or {scored[1][1]}"
        return scored[0][1], scored[0][0], ""

    def interpret(self, request: Any) -> Proposal:
        if not isinstance(request, str) or not request.strip():
            return self._proposal("unknown", "", reason="empty request")
        text = normalize(request)
        # 1. Stop always wins, before anything else is considered.
        if _has(text, ESTOP_PHRASES):
            return self._proposal("estop", request, intent="estop", confidence=1.0, reason="emergency stop requested")
        if _has(text, STOP_WORDS):
            return self._proposal("stop", request, intent="stop", confidence=1.0, reason="stop requested")
        # 2. No speeds, velocities or raw motion, whatever else the sentence asks for.
        if _VELOCITY.search(text):
            return self._proposal("refused", request, reason="speeds and raw motion aren't accepted; the robot's own limits set them. Ask for an approved mission.")
        # 3. A local model may pick an allowlisted intent; the allowlist is the hard limit.
        allowed = self.allowlist()
        if self.chooser is not None:
            try:
                picked = self.chooser.choose(request[:MAX_TEXT], allowed)
            except Exception:  # noqa: BLE001 - a broken model falls back to the rules
                picked = None
            if isinstance(picked, str) and picked in allowed:
                return self._from_intent(picked, request, "model", 0.9)
        # 4. The rules.
        intent, score, why = self._rules(text)
        if intent is None:
            return self._proposal("unknown", request, confidence=round(score, 2), reason=why)
        return self._from_intent(intent, request, "rules", round(score, 2))
