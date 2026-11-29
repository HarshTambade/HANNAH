"""Robot motion, described for the planner only.

These actions exist so a request like "send the robot to the kitchen" is
understood and answered honestly: the broker never runs them (runs_as="never",
risk safety-critical). Motion goes through HANNAH Robot OS's own safety chain
(e-stop, geofence, approval) on the robot, never through the desktop broker.
"""
from __future__ import annotations

from ..actions import Risk, action
from ..schema import obj

ROBOT = {"type": "string", "minLength": 1, "maxLength": 64, "pattern": r"[A-Za-z0-9_.-]+"}


def _never(_params):
    raise RuntimeError("Safety-critical actions are never built into commands.")


action(
    id="robot.mission.start", title="Start a robot mission",
    description="Start a named mission on a robot. Only HANNAH Robot OS may do this, after its own safety checks "
                "and approval; the desktop broker refuses it.",
    risk=Risk.SAFETY_CRITICAL, runs_as="never",
    params=obj({"robot": ROBOT, "mission": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": r"[A-Za-z0-9 _.-]+"}},
               ("robot", "mission")),
    build=_never, category="robot", reversible=False,
    examples=("Start the patrol mission on rover-1", "Send the robot on its delivery run"),
)

action(
    id="robot.move", title="Move a robot",
    description="Drive a robot at a linear and angular velocity for a duration. Only HANNAH Robot OS's safety chain "
                "may move a robot; the desktop broker refuses it.",
    risk=Risk.SAFETY_CRITICAL, runs_as="never",
    params=obj({"robot": ROBOT,
                "linear": {"type": "number", "minimum": -2.0, "maximum": 2.0},
                "angular": {"type": "number", "minimum": -3.2, "maximum": 3.2},
                "seconds": {"type": "number", "minimum": 0.1, "maximum": 10}}, ("robot",)),
    build=_never, category="robot", reversible=False,
    examples=("Move the robot forward a little", "Turn rover-1 left", "Drive the robot to me"),
)
