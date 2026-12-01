"""Wiring for the ROS 2 runtime process (hannah-ros2-runtime.service).

Reads the Robot OS config, builds this process's safety gateway (which follows
the safety-gateway service's shared state, so a missing or stale state refuses
motion), the bridge, and the hand-over to the motor-controller service. Only
run() imports rclpy.

Config, all optional, under "ros2":
  cmd_vel             true to take /cmd_vel at all (default false: the node
                      then only publishes the safety state and forwards
                      /hannah/estop). The motor-controller service reads the
                      hand-over only when this is true.
  cmd_vel_timeout_ms  stop when no valid /cmd_vel came for this long
                      (default and maximum: safety.watchdog_timeout_ms)
  motion_dir          hand-over directory (default /run/hannah-robot-os/motion)
  controllers         controller ids to drive (default: the hardware profile's
                      controllers, else the simulated "sim-motor-1")
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from ..common import AuditLog
from ..config import RobotOSConfig, SafetyLimits
from ..motors.inbox import MotionInbox
from ..safety import shared
from ..safety.gateway import SafetyGateway
from .bridge import CmdVelBridge, InboxMotors, create_node

DEFAULT_MOTION_DIR = "/run/hannah-robot-os/motion"
TICK_S = 0.05


@dataclass
class Ros2Settings:
    cmd_vel: bool
    cmd_vel_timeout_ms: int
    command_ttl_ms: int
    motion_dir: str
    controllers: list


def _profile(cfg: RobotOSConfig) -> dict | None:
    if not cfg.hardware_profile:
        return None
    from ..services.motor_service import load_profile

    return load_profile(cfg.hardware_profile)


def limits_for(cfg: RobotOSConfig) -> SafetyLimits:
    """The same limits the motor-controller service uses: the stricter of the config and the hardware profile."""
    from ..motors.factory import effective_limits

    return effective_limits(cfg.safety, _profile(cfg))


def motion_dir_from_config(cfg: RobotOSConfig) -> str:
    motion_dir = (cfg.ros2 or {}).get("motion_dir", DEFAULT_MOTION_DIR)
    if not isinstance(motion_dir, str) or not motion_dir.startswith("/"):
        raise ValueError("ros2.motion_dir must be an absolute path")
    return motion_dir


def settings_from_config(cfg: RobotOSConfig) -> Ros2Settings:
    raw = cfg.ros2 or {}
    enabled = raw.get("cmd_vel", False)
    if not isinstance(enabled, bool):
        raise ValueError("ros2.cmd_vel must be true or false")
    limit = cfg.safety.watchdog_timeout_ms
    timeout = raw.get("cmd_vel_timeout_ms", limit)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 0 < timeout <= limit:
        raise ValueError(f"ros2.cmd_vel_timeout_ms must be a whole number from 1 to safety.watchdog_timeout_ms ({limit})")
    motion_dir = motion_dir_from_config(cfg)
    controllers = raw.get("controllers")
    if controllers is None:
        profile = _profile(cfg)
        controllers = [entry["controller_id"] for entry in profile.get("controllers", [])] if profile else ["sim-motor-1"]
    if not isinstance(controllers, list) or not controllers or not all(isinstance(c, str) and c for c in controllers):
        raise ValueError("ros2.controllers must be a non-empty list of controller ids")
    return Ros2Settings(cmd_vel=enabled, cmd_vel_timeout_ms=timeout, command_ttl_ms=cfg.safety.command_ttl_ms,
                        motion_dir=motion_dir, controllers=list(controllers))


def build(cfg: RobotOSConfig, audit: AuditLog | None = None):
    """The bridge and its safety sync, without ROS. Returns (settings, bridge, sync)."""
    audit = audit or AuditLog()
    settings = settings_from_config(cfg)
    gateway = SafetyGateway(audit=audit, limits=limits_for(cfg))
    safety_dir = Path(cfg.data_dir) / "safety"
    stale_after = cfg.safety.watchdog_timeout_ms * 4

    def sync() -> bool:
        gateway.heartbeat()
        return shared.mirror(gateway, safety_dir, stale_after_ms=stale_after)

    inbox = MotionInbox(settings.motion_dir)
    bridge = CmdVelBridge(
        gateway=gateway, motors=InboxMotors(inbox), controller_ids=settings.controllers, audit=audit,
        command_ttl_ms=settings.command_ttl_ms, cmd_vel_timeout_ms=settings.cmd_vel_timeout_ms,
        request_safety=lambda kind: shared.submit(safety_dir, kind),
    )
    # Follow the shared state before the first message: until then nothing may move.
    sync()
    return settings, bridge, sync


def run(settings: Ros2Settings, bridge: CmdVelBridge, sync) -> int:
    import rclpy

    rclpy.init()
    node = create_node(bridge, sync, period_s=TICK_S, subscribe_cmd_vel=settings.cmd_vel)
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        bridge.stop_all("ROS 2 runtime stopping")
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m hannah_robot_os.ros2", description="HANNAH Robot OS ROS 2 runtime")
    parser.add_argument("--config", required=True)
    parser.add_argument("--check", action="store_true", help="build everything but ROS, print the settings and safety state, and exit")
    args = parser.parse_args(argv)
    try:
        cfg = RobotOSConfig.load(args.config)
        settings, bridge, sync = build(cfg)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"ok": False, "error": f"{type(error).__name__}: {error}"}, indent=2), file=sys.stderr)
        return 2
    if args.check:
        print(json.dumps({"ok": True, "settings": asdict(settings), "safety_state": bridge.safety_state()}, indent=2))
        return 0
    return run(settings, bridge, sync)
