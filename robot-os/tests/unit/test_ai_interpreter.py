"""The on-robot assistant: plain language to approved missions only, through approval and the safety gateway."""
import json

import pytest

from hannah_robot_os.ai import CatalogError, Interpreter, OperatorAssistant, parse_missions
from hannah_robot_os.ai.local_model import LocalModelChooser, LocalModelError
from hannah_robot_os.common import AuditLog, SafetyState
from hannah_robot_os.config import SafetyLimits
from hannah_robot_os.safety.gateway import SafetyGateway

MISSIONS = [
    {"id": "return-to-dock", "title": "Return to the charging dock", "capability": "return_to_dock", "phrases": ["go to the charging dock", "go charge", "charging dock", "dock"]},
    {"id": "inspection-route", "title": "Inspection route", "capability": "inspect_area", "phrases": ["start the inspection route", "inspection", "patrol"],
     "params": {"waypoints": [{"x": 1.0, "y": 0.0}, {"x": 2.0, "y": 1.5}], "tolerance": 0.25}},
    {"id": "loading-bay", "title": "Go to the loading bay", "capability": "navigate_to", "phrases": ["loading bay"], "params": {"x": 4.0, "y": -2.0}},
]


def interpreter(chooser=None) -> Interpreter:
    return Interpreter(parse_missions(MISSIONS), chooser=chooser)


class Robot:
    def __init__(self, mode: str = "mission") -> None:
        self.audit = AuditLog()
        self.gateway = SafetyGateway(audit=self.audit, limits=SafetyLimits())
        self.gateway.operating_mode = mode
        self.stops: list = []
        self.submitted: list = []
        self.assistant = OperatorAssistant(interpreter(), self.gateway, self.audit, stop_all=self.stops.append,
                                           submit_mission=self.submitted.append, read_state=lambda: {"battery": {"percent": 81, "charging": False}})

    def events(self) -> list[str]:
        return [event.event for event in self.audit.list() if event.source == "ai-assistant"]


@pytest.mark.parametrize("text, mission", [
    ("go to the charging dock", "return-to-dock"),
    ("Hannah, please go charge", "return-to-dock"),
    ("start the inspection route", "inspection-route"),
    ("can you run the patrol?", "inspection-route"),
    ("head over to the loading bay", "loading-bay"),
])
def test_requests_map_to_approved_missions(text, mission):
    proposal = interpreter().interpret(text)
    assert proposal.kind == "mission" and proposal.mission_id == mission and proposal.requires_approval
    assert proposal.params == next(item.get("params", {}) for item in MISSIONS if item["id"] == mission)


@pytest.mark.parametrize("text, kind", [
    ("stop", "stop"), ("STOP!", "stop"), ("halt right now", "stop"), ("go to the dock — no wait, stop", "stop"),
    ("e-stop", "estop"), ("emergency stop!", "estop"), ("estop", "estop"),
    ("what's your battery", "query"), ("how much charge do you have", "query"),
])
def test_stop_and_questions(text, kind):
    assert interpreter().interpret(text).kind == kind


@pytest.mark.parametrize("text", [
    "go to the charging dock at 3 m/s",
    "drive forward 2 meters",
    "start the inspection route at full speed",
    "set linear_x to 0.8",
    "publish cmd_vel 1.0 0.0",
    "move 5",
    "spin at 2 rad/s",
    "go faster",
])
def test_a_request_that_sneaks_in_a_raw_velocity_is_refused(text):
    proposal = interpreter().interpret(text)
    assert proposal.kind == "refused" and proposal.mission_id is None and proposal.params == {}


@pytest.mark.parametrize("text", ["make me a sandwich", "open the pod bay doors", "", "   ", None, 42])
def test_unknown_requests_are_not_guessed(text):
    proposal = interpreter().interpret(text)
    assert proposal.kind == "unknown" and proposal.mission_id is None


def test_a_proposal_never_carries_motion_values():
    for text in ("go to the charging dock", "start the inspection route", "head over to the loading bay"):
        flat = json.dumps(interpreter().interpret(text).to_dict()).lower()
        for word in ("speed", "velocity", "linear", "angular", "cmd_vel"):
            assert word not in flat


def test_the_mission_list_refuses_speeds_and_non_mission_capabilities():
    with pytest.raises(CatalogError, match="speed or motion"):
        parse_missions([{"id": "fast", "capability": "navigate_to", "params": {"x": 1, "y": 1, "maxLinearSpeed": 3}}])
    with pytest.raises(CatalogError, match="speed or motion"):
        parse_missions([{"id": "fast", "capability": "inspect_area", "params": {"waypoints": [{"x": 1, "y": 1, "velocity": 3}]}}])
    with pytest.raises(CatalogError, match="isn't a mission capability"):
        parse_missions([{"id": "arm", "capability": "move_robot_arm"}])
    with pytest.raises(CatalogError, match="repeated"):
        parse_missions([{"id": "a", "capability": "return_to_dock"}, {"id": "a", "capability": "return_to_dock"}])


def test_stop_goes_to_the_stop_path_at_once_without_approval():
    robot = Robot()
    result = robot.assistant.request("stop", "dana")
    assert result["status"] == "stopped" and len(robot.stops) == 1
    assert robot.submitted == [] and robot.assistant.pending() == []


def test_estop_engages_the_gateway_safety_stop():
    robot = Robot()
    result = robot.assistant.request("emergency stop", "dana")
    assert result["status"] == "emergency_stop_engaged"
    assert robot.gateway.operating_mode == "safety_stop" and robot.gateway.state == SafetyState.ESTOP
    assert len(robot.stops) == 1
    # Asked again while already stopped: still answered, still stopped.
    assert robot.assistant.request("e-stop")["status"] == "emergency_stop_engaged"
    assert robot.gateway.state == SafetyState.ESTOP


def test_questions_are_answered_from_the_robots_state_without_motion():
    robot = Robot()
    answer = robot.assistant.request("what's your battery")
    assert answer["status"] == "answered" and answer["answer"]["battery"]["percent"] == 81
    status = robot.assistant.request("what's your status")["answer"]
    assert status["operatingMode"] == "mission" and status["estopActive"] is False
    assert robot.submitted == [] and robot.stops == []


def test_a_mission_waits_for_approval_then_goes_through_the_gateway():
    robot = Robot()
    proposal = robot.assistant.request("go to the charging dock", "dana")
    assert proposal["status"] == "pending_approval" and robot.submitted == []
    assert not robot.assistant.approve(proposal["id"], "")["ok"]  # an operator must approve
    outcome = robot.assistant.approve(proposal["id"], "dana")
    assert outcome["ok"]
    assert robot.submitted == [{"missionId": "return-to-dock", "capability": "return_to_dock", "params": {}, "origin": "operator-assistant", "approvedBy": "dana", "proposal": proposal["id"]}]
    # Approved once only.
    assert not robot.assistant.approve(proposal["id"], "dana")["ok"]
    assert "mission_proposed" in robot.events() and "mission_approved" in robot.events()


@pytest.mark.parametrize("setup, reason", [
    (lambda gateway: gateway.set_estop(True), "emergency stop active"),
    (lambda gateway: gateway.set_fault("lidar offline"), "fault active"),
    (lambda gateway: setattr(gateway, "operating_mode", "manual"), "manual mode"),
    (lambda gateway: setattr(gateway, "operating_mode", "maintenance"), "maintenance mode"),
    (lambda gateway: gateway.set_mode("safety_stop"), "emergency stop"),
])
def test_the_gateway_can_refuse_an_approved_mission(setup, reason):
    robot = Robot()
    proposal = robot.assistant.request("start the inspection route", "dana")
    setup(robot.gateway)
    outcome = robot.assistant.approve(proposal["id"], "dana")
    assert not outcome["ok"] and reason in outcome["reason"]
    assert robot.submitted == []


def test_proposals_expire():
    clock = [1_000_000]
    robot = Robot()
    robot.assistant.now = lambda: clock[0]
    proposal = robot.assistant.request("go to the loading bay", "dana")
    clock[0] += 121_000
    assert not robot.assistant.approve(proposal["id"], "dana")["ok"]
    assert robot.submitted == []


def test_refused_and_unknown_requests_are_audited_and_do_nothing():
    robot = Robot()
    assert robot.assistant.request("go to the charging dock at 3 m/s")["status"] == "refused"
    assert robot.assistant.request("make me a sandwich")["status"] == "unknown"
    assert robot.events().count("request_refused") == 1 and robot.events().count("request_not_understood") == 1
    assert robot.submitted == [] and robot.stops == [] and robot.assistant.pending() == []


class FakeModel:
    def __init__(self, answer):
        self.answer = answer
        self.bodies = []

    def __call__(self, url, body, timeout):
        self.bodies.append((url, body))
        if isinstance(self.answer, Exception):
            raise self.answer
        return {"choices": [{"message": {"content": self.answer}}]}


def test_local_model_picks_only_allowlisted_intents():
    model = FakeModel("mission:inspection-route")
    chooser = LocalModelChooser("http://127.0.0.1:8080/v1", "small", post=model)
    proposal = interpreter(chooser).interpret("could you have a look around the warehouse")
    assert proposal.kind == "mission" and proposal.mission_id == "inspection-route" and proposal.matched_by == "model"
    assert model.bodies[0][0] == "http://127.0.0.1:8080/v1/chat/completions"
    assert "mission:return-to-dock" in model.bodies[0][1]["messages"][0]["content"]


@pytest.mark.parametrize("answer", ["mission:self-destruct", "cmd_vel 3.0", '{"linear_x": 2}', "none", OSError("refused")])
def test_a_model_answer_outside_the_allowlist_falls_back_to_the_rules(answer):
    chooser = LocalModelChooser("http://localhost:11434/v1", "small", post=FakeModel(answer))
    assert interpreter(chooser).interpret("go to the charging dock").mission_id == "return-to-dock"
    assert interpreter(chooser).interpret("open the pod bay doors").kind == "unknown"


def test_the_model_is_not_asked_about_stops_or_speeds():
    model = FakeModel("mission:inspection-route")
    chooser = LocalModelChooser("http://localhost:11434/v1", "small", post=model)
    assert interpreter(chooser).interpret("stop").kind == "stop"
    assert interpreter(chooser).interpret("start the inspection route at 2 m/s").kind == "refused"
    assert model.bodies == []


@pytest.mark.parametrize("url", ["http://10.0.0.5:8080/v1", "https://api.example.com/v1", "http://localhost.example.com/v1", "file:///etc/passwd", "http://user:pw@localhost/v1"])
def test_the_model_endpoint_must_be_on_this_machine(url):
    with pytest.raises(LocalModelError):
        LocalModelChooser(url, "small")
