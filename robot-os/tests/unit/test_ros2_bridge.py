"""The ROS 2 runtime's decisions, without ROS: a fake clock and fake motors stand in for rclpy and the hardware."""
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hannah_robot_os.common import AuditLog
from hannah_robot_os.config import RobotOSConfig, SafetyLimits
from hannah_robot_os.motors.inbox import MotionInbox
from hannah_robot_os.motors.manager import MotorControllerManager
from hannah_robot_os.motors.sim import SimMotorController
from hannah_robot_os.ros2 import bridge as bridge_module
from hannah_robot_os.ros2.bridge import CmdVelBridge, InboxMotors
from hannah_robot_os.ros2.runtime import build, settings_from_config
from hannah_robot_os.safety import shared
from hannah_robot_os.safety.gateway import SafetyGateway
from hannah_robot_os.services.motor_service import MotorService
from hannah_robot_os.hardware.registry import HardwareRegistry

ROBOT_OS = Path(__file__).resolve().parents[2]
SCRIPT = ROBOT_OS / "scripts/start-ros2.sh"


class Clock:
    def __init__(self, t=1_000_000):
        self.t = t

    def __call__(self):
        return self.t


class FakeMotors:
    def __init__(self):
        self.sent = []
        self.stops = []
        self.reading = None

    def send_command(self, cmd, now=None):
        self.sent.append(cmd)

    def stop(self, controller_id, reason="stop"):
        self.stops.append((controller_id, reason))

    def status(self, controller_id):
        return self.reading


def make(limits=None, motors=None, requests=None):
    clock = Clock()
    audit = AuditLog()
    gateway = SafetyGateway(audit=audit, limits=limits or SafetyLimits())
    motors = motors or FakeMotors()
    bridge = CmdVelBridge(gateway=gateway, motors=motors, controller_ids=["left", "right"], audit=audit,
                          command_ttl_ms=500, cmd_vel_timeout_ms=500, clock=clock,
                          request_safety=(requests.append if requests is not None else None))
    return bridge, motors, clock


def test_module_imports_without_rclpy():
    assert "rclpy" not in sys.modules
    assert callable(bridge_module.create_node)


def test_allowed_command_reaches_every_controller():
    bridge, motors, _ = make()
    assert bridge.on_cmd_vel(0.2, 0.3) is True
    assert [(c.controller_id, c.linear_x_mps, c.angular_z_rps, c.source) for c in motors.sent] == [
        ("left", 0.2, 0.3, "ros2_nav"), ("right", 0.2, 0.3, "ros2_nav")]
    assert motors.stops == []


def test_denied_command_never_reaches_motors():
    bridge, motors, _ = make()
    assert bridge.on_cmd_vel(5.0, 0.0) is False  # over max_linear_speed_mps: refused, not clamped
    assert motors.sent == []
    bridge.gateway.set_fault("lidar lost")
    assert bridge.on_cmd_vel(0.1, 0.0) is False
    assert motors.sent == []
    assert bridge.safety_state()["last_decision"].startswith("fault active")


def test_denial_after_motion_stops_the_motors():
    bridge, motors, _ = make()
    assert bridge.on_cmd_vel(0.2, 0.0)
    assert bridge.on_cmd_vel(0.2, 9.0) is False
    assert len(motors.sent) == 2  # only the first command
    assert {cid for cid, _ in motors.stops} == {"left", "right"}


@pytest.mark.parametrize("values", [(math.nan, 0.0, ()), (0.1, math.inf, ()), (0.1, 0.0, (0.0, -math.inf, 0.0, 0.0)), ("0.1", 0.0, ()), (True, 0.0, ())])
def test_non_finite_or_non_number_is_dropped(values):
    bridge, motors, _ = make()
    linear, angular, other = values
    assert bridge.on_cmd_vel(linear, angular, other=other) is False
    assert motors.sent == []
    assert bridge.counters["dropped"] == 1


def test_stale_command_is_dropped():
    bridge, motors, clock = make()
    assert bridge.on_cmd_vel(0.1, 0.0, received_ms=clock.t - 501) is False
    assert bridge.on_cmd_vel(0.1, 0.0, received_ms=clock.t + 5) is False  # from the future
    assert motors.sent == []
    assert bridge.on_cmd_vel(0.1, 0.0, received_ms=clock.t - 100) is True


def test_watchdog_stops_once_when_cmd_vel_stops():
    bridge, motors, clock = make()
    assert bridge.watchdog_tick() is False  # nothing to stop before any motion
    bridge.on_cmd_vel(0.2, 0.0)
    clock.t += 500
    assert bridge.watchdog_tick() is False
    clock.t += 1
    assert bridge.watchdog_tick() is True
    assert {cid for cid, _ in motors.stops} == {"left", "right"}
    assert bridge.watchdog_tick() is False  # stopped once, not every tick


def test_invalid_messages_do_not_feed_the_watchdog():
    bridge, motors, clock = make()
    bridge.on_cmd_vel(0.2, 0.0)
    clock.t += 300
    bridge.on_cmd_vel(math.nan, 0.0)
    clock.t += 300
    assert bridge.watchdog_tick() is True


def test_estop_latches_and_blocks_later_commands():
    requests = []
    bridge, motors, clock = make(requests=requests)
    bridge.on_cmd_vel(0.2, 0.0)
    bridge.on_estop(True)
    assert requests == ["engage"]
    assert {cid for cid, _ in motors.stops} == {"left", "right"}
    assert bridge.gateway.estop_latched is True
    sent = len(motors.sent)
    bridge.on_estop(False)  # releasing the topic releases nothing
    assert bridge.on_cmd_vel(0.1, 0.0) is False
    # Even a gateway that has (wrongly or not yet) heard nothing of the stop doesn't unlatch it here.
    bridge.gateway.mirror(estop_active=False, estop_latched=False, fault=None)
    bridge.after_safety_sync()
    assert bridge.on_cmd_vel(0.1, 0.0) is False
    assert len(motors.sent) == sent
    assert bridge.safety_state()["ros_estop_latched"] is True
    # The safety gateway takes the stop over, then an operator resets it: only then may motion resume.
    bridge.gateway.mirror(estop_active=True, estop_latched=True, fault=None)
    bridge.after_safety_sync()
    assert bridge.on_cmd_vel(0.1, 0.0) is False
    bridge.gateway.mirror(estop_active=False, estop_latched=False, fault=None)
    bridge.after_safety_sync()
    assert bridge.on_cmd_vel(0.1, 0.0) is True


def test_safety_state_is_json():
    bridge, _, _ = make()
    data = json.loads(bridge.safety_state_json())
    assert data["state"] == "normal" and data["operating_mode"] == "supervised" and data["estop_latched"] is False


def test_wheel_status_only_from_real_readings():
    bridge, motors, _ = make()
    assert bridge.wheel_status() is None
    motors.reading = {"controller_id": "left", "velocity_left_mps": None, "velocity_right_mps": None}
    assert bridge.wheel_status() is None
    motors.reading = {"velocity_left_mps": 0.1, "velocity_right_mps": 0.12, "encoder_left": math.nan}
    assert bridge.wheel_status() == [{"controller_id": "left", "velocity_left_mps": 0.1, "velocity_right_mps": 0.12},
                                     {"controller_id": "right", "velocity_left_mps": 0.1, "velocity_right_mps": 0.12}]


def test_bridge_with_the_real_manager():
    audit = AuditLog()
    limits = SafetyLimits()
    manager = MotorControllerManager(audit=audit, limits=limits)
    ctrl = SimMotorController(controller_id="sim-motor-1")
    manager.register_controller(ctrl)
    manager.connect("sim-motor-1")
    manager.enable("sim-motor-1", True)
    bridge = CmdVelBridge(gateway=SafetyGateway(audit=audit, limits=limits), motors=manager, controller_ids=["sim-motor-1"], audit=audit)
    assert bridge.on_cmd_vel(0.05, 0.1) is True
    assert manager.status("sim-motor-1").velocity_left_mps is not None
    assert bridge.wheel_status()[0]["controller_id"] == "sim-motor-1"


# --- hand-over to the motor-controller service ------------------------------------------

def test_inbox_round_trip_and_motor_service_rechecks(tmp_path):
    inbox = MotionInbox(tmp_path / "motion")
    audit = AuditLog()
    service = MotorService(audit=audit, cfg=RobotOSConfig(), hw=HardwareRegistry(audit=audit))
    service.setup()
    service.motion = inbox
    gateway = SafetyGateway(audit=audit, limits=SafetyLimits())
    bridge = CmdVelBridge(gateway=SafetyGateway(audit=audit, limits=SafetyLimits()), motors=InboxMotors(inbox),
                          controller_ids=["sim-motor-1"], audit=audit)
    assert bridge.on_cmd_vel(0.05, 0.0)
    service.apply_motion(gateway, safe=True)
    assert service.motors.status("sim-motor-1").velocity_left_mps > 0
    assert inbox.take("sim-motor-1") is None  # taken once
    assert bridge.wheel_status()[0]["controller_id"] == "sim-motor-1"  # the status the service wrote back
    # The motor-controller's own gateway refuses: the command is not applied, the motors are stopped.
    bridge.on_cmd_vel(0.05, 0.0)
    gateway.set_estop(True)
    service.apply_motion(gateway, safe=True)
    assert service.motors.status("sim-motor-1").velocity_left_mps == 0
    # While unsafe the request is thrown away.
    gateway.mirror(False, False, None)
    bridge.on_cmd_vel(0.05, 0.0)
    service.apply_motion(gateway, safe=False)
    assert inbox.take("sim-motor-1") is None


def test_inbox_refuses_tampered_or_odd_files(tmp_path):
    inbox = MotionInbox(tmp_path)
    (tmp_path / "m1.json").write_text(json.dumps({"kind": "velocity", "controller_id": "other"}))
    assert inbox.take("m1") is None
    (tmp_path / "m1.json").write_text("not json")
    assert inbox.take("m1") is None
    with pytest.raises(ValueError):
        inbox.post_stop("../escape", "x")
    (tmp_path / "m1.json").write_text(json.dumps({"kind": "velocity", "controller_id": "m1", "command_id": "c", "source": "ros2_nav",
                                                  "linear_x_mps": "NaN", "angular_z_rps": 0, "issued_at_ms": 1, "ttl_ms": 500}))
    cmd = inbox.take("m1")
    assert SafetyGateway(audit=AuditLog(), limits=SafetyLimits()).evaluate_motion(cmd).allowed is False


# --- runtime wiring -------------------------------------------------------------------

def _config(tmp_path, **ros2):
    data = RobotOSConfig(data_dir=str(tmp_path / "data")).to_dict()
    data["ros2"] = {"motion_dir": str(tmp_path / "motion"), **ros2}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data))
    return path


def test_runtime_refuses_motion_without_the_safety_gateway_service(tmp_path):
    cfg = RobotOSConfig.load(_config(tmp_path, cmd_vel=True))
    settings, bridge, sync = build(cfg)
    assert settings.cmd_vel is True and settings.controllers == ["sim-motor-1"]
    assert bridge.on_cmd_vel(0.1, 0.0) is False  # no shared safety state: "safety gateway not reporting"
    gateway = SafetyGateway(audit=AuditLog(), limits=cfg.safety)
    shared.publish(gateway, Path(cfg.data_dir) / "safety")
    sync()
    assert bridge.on_cmd_vel(0.1, 0.0) is True
    bridge.on_estop(True)
    assert list((Path(cfg.data_dir) / "safety/requests").glob("*.json")), "engage was asked of the safety gateway"


def test_settings_validation(tmp_path):
    assert settings_from_config(RobotOSConfig()).cmd_vel is False
    for bad in ({"cmd_vel": "yes"}, {"cmd_vel_timeout_ms": 0}, {"cmd_vel_timeout_ms": 10_000}, {"motion_dir": "relative"}, {"controllers": []}):
        with pytest.raises(ValueError):
            settings_from_config(RobotOSConfig(ros2=bad))


def _env():
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROBOT_OS / "src")
    return env


def test_module_check_runs_without_ros(tmp_path):
    r = subprocess.run([sys.executable, "-m", "hannah_robot_os.ros2", "--config", str(_config(tmp_path)), "--check"],
                       env=_env(), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["settings"]["cmd_vel"] is False
    assert out["safety_state"]["fault"] == shared.NOT_REPORTING


def test_start_script_refuses_clearly(tmp_path):
    assert os.access(SCRIPT, os.X_OK)
    assert SCRIPT.read_text().splitlines()[0] == "#!/usr/bin/env bash"
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0
    env = {**_env(), "HANNAH_ROS_SETUP": str(tmp_path / "missing/setup.bash")}
    r = subprocess.run([str(SCRIPT)], env=env, capture_output=True, text=True)
    assert r.returncode == 2 and "usage" in r.stderr
    r = subprocess.run([str(SCRIPT), str(tmp_path / "nope.json")], env=env, capture_output=True, text=True)
    assert r.returncode == 2 and "config file" in r.stderr
    r = subprocess.run([str(SCRIPT), str(_config(tmp_path))], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "ROS 2 Lyrical isn't installed" in r.stderr


def test_start_script_sources_ros_then_runs_the_bridge(tmp_path):
    # A stand-in setup.bash that, like ROS's, reads an unset variable, and a python3 that records its arguments.
    setup = tmp_path / "setup.bash"
    setup.write_text('export HANNAH_TEST_ROS_SOURCED="${AMENT_TRACE_SETUP_FILES}x"\n')
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "python3"
    fake.write_text('#!/bin/sh\necho "$HANNAH_TEST_ROS_SOURCED $*"\n')
    fake.chmod(0o755)
    env = {**_env(), "HANNAH_ROS_SETUP": str(setup), "PATH": f"{bindir}:{os.environ['PATH']}"}
    env.pop("AMENT_TRACE_SETUP_FILES", None)
    config = _config(tmp_path)
    r = subprocess.run([str(SCRIPT), str(config)], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"x -m hannah_robot_os.ros2 --config {config}"
