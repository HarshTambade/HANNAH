"""ROS 2 runtime: /cmd_vel through the safety gateway to the motors.

Every decision is in CmdVelBridge, plain Python that imports and tests without
ROS. create_node() is the thin rclpy layer; it imports rclpy only when called.

- /cmd_vel (geometry_msgs/Twist): each message becomes a MotorCommand per
  controller with source "ros2_nav". A message with a value that isn't a
  finite number is dropped. The safety gateway decides (estop, latch, fault,
  operating mode, time to live, speed limits); a refused command never reaches
  the motors, and the motors are told to stop instead. Nothing is clamped.
- Watchdog: once a command has been allowed, if no valid /cmd_vel follows
  within cmd_vel_timeout_ms the motors are told to stop (once).
- /hannah/estop (std_msgs/Bool): true latches a stop here and in the gateway,
  stops the motors and asks the safety-gateway service to engage its latched
  stop. false never releases anything: the stop is released and reset through
  the safety gateway (`hannah-robot-os safety release` / `reset --operator`).
  The local latch clears only after the shared safety state has shown the
  stop and then shown it cleared.
- /hannah/safety_state (std_msgs/String, JSON) every tick.
- /hannah/wheel_status (std_msgs/String, JSON) only with wheel readings the
  motors actually reported; nothing is estimated or integrated into a pose.

This is software on a general-purpose computer, not a safety function: the
hardware emergency stop circuit and the motor controllers' own watchdogs stay
independent of it. It has not been run with ROS 2 or on a robot.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from ..common import AuditLog, new_id, now_ms
from ..motors.base import MotorCommand
from ..safety.gateway import SafetyGateway

SOURCE = "ros2_nav"
WHEEL_FIELDS = ("velocity_left_mps", "velocity_right_mps", "encoder_left", "encoder_right", "last_feedback_ms")


class MotorSink(Protocol):
    """What the bridge needs from the motors: a MotorControllerManager, or the motion inbox client."""

    def send_command(self, cmd: MotorCommand, now: int | None = None) -> Any: ...
    def stop(self, controller_id: str, reason: str = "stop") -> Any: ...


@dataclass
class CmdVelBridge:
    gateway: SafetyGateway
    motors: MotorSink
    controller_ids: list[str]
    audit: AuditLog
    command_ttl_ms: int = 500
    cmd_vel_timeout_ms: int = 500
    clock: Callable[[], int] = now_ms
    # Called with "engage" when /hannah/estop is true: asks the safety-gateway service to latch its stop.
    request_safety: Callable[[str], Any] | None = None
    # Wheel readings by controller id, or None when there are none (motors.status() is used when this is unset).
    wheel_reader: Callable[[str], dict | None] | None = None
    _last_valid_ms: int | None = None
    _estop_latched: bool = False
    _estop_seen_shared: bool = False
    _last_reason: str = ""
    counters: dict[str, int] = field(default_factory=lambda: {"received": 0, "allowed": 0, "dropped": 0, "denied": 0, "watchdog_stops": 0})

    def __post_init__(self) -> None:
        if not self.controller_ids:
            raise ValueError("the ROS 2 bridge needs at least one motor controller id")

    # --- /cmd_vel ---------------------------------------------------------------------

    def on_cmd_vel(self, linear_x: Any, angular_z: Any, other: tuple = (), received_ms: int | None = None) -> bool:
        """Handle one Twist. `other` is linear.y, linear.z, angular.x, angular.y (unused by a differential drive,
        but a non-finite one still drops the message). Returns True when the motors were sent the command."""
        now = self.clock()
        received = now if received_ms is None else received_ms
        self.counters["received"] += 1
        values = (linear_x, angular_z, *other)
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values):
            return self._drop("cmd_vel has a value that isn't a finite number")
        if now - received > self.command_ttl_ms or received > now:
            return self._drop(f"cmd_vel is stale: {now - received} ms old")
        if self._estop_latched:
            return self._deny("ROS emergency stop latched; reset through the safety gateway")
        commands = [
            MotorCommand(command_id=new_id("ros2"), controller_id=cid, linear_x_mps=float(linear_x), angular_z_rps=float(angular_z),
                         issued_at_ms=received, ttl_ms=self.command_ttl_ms, source=SOURCE)
            for cid in self.controller_ids
        ]
        for cmd in commands:
            decision = self.gateway.evaluate_motion(cmd, now=now)
            if not decision.allowed:
                return self._deny(decision.reason)
        for cmd in commands:
            try:
                self.motors.send_command(cmd, now=now)
            except (ValueError, RuntimeError, KeyError, OSError) as error:
                self.audit.emit("ros2-runtime", "command_failed", severity="error", controller_id=cmd.controller_id, error=str(error))
                self.stop_all(f"command failed: {error}")
                self._last_reason = f"command failed: {error}"
                return False
        self.counters["allowed"] += 1
        self._last_valid_ms = now
        self._last_reason = "allowed"
        return True

    def _drop(self, reason: str) -> bool:
        # A malformed or stale message is ignored; the watchdog stops the motors if nothing valid follows.
        self.counters["dropped"] += 1
        self._last_reason = reason
        self.audit.emit("ros2-runtime", "cmd_vel_dropped", severity="warning", reason=reason)
        return False

    def _deny(self, reason: str) -> bool:
        self.counters["denied"] += 1
        self._last_reason = reason
        self.audit.emit("ros2-runtime", "cmd_vel_denied", severity="warning", reason=reason)
        if self._last_valid_ms is not None:
            self.stop_all(f"denied: {reason}")
        return False

    # --- watchdog ---------------------------------------------------------------------

    def watchdog_tick(self) -> bool:
        """Stop the motors once when no valid /cmd_vel came within the timeout. Returns True when it stopped them."""
        if self._last_valid_ms is None:
            return False
        age = self.clock() - self._last_valid_ms
        if age <= self.cmd_vel_timeout_ms:
            return False
        self.counters["watchdog_stops"] += 1
        self.audit.emit("ros2-runtime", "cmd_vel_watchdog_stop", severity="warning", age_ms=age)
        self.stop_all(f"no valid cmd_vel for {age} ms")
        return True

    def stop_all(self, reason: str) -> None:
        self._last_valid_ms = None
        for cid in self.controller_ids:
            try:
                self.motors.stop(cid, reason=reason)
            except Exception as error:  # noqa: BLE001 - try every controller
                self.audit.emit("ros2-runtime", "stop_failed", severity="error", controller_id=cid, error=str(error))

    # --- /hannah/estop ----------------------------------------------------------------

    def on_estop(self, active: bool) -> None:
        if not active:
            self.audit.emit("ros2-runtime", "estop_release_ignored", note="release and reset through the safety gateway")
            return
        first = not self._estop_latched
        self._estop_latched = True
        self._estop_seen_shared = False
        if first:
            self.gateway.set_estop(True)
        self.stop_all("ROS emergency stop")
        if self.request_safety is not None:
            try:
                self.request_safety("engage")
            except (OSError, ValueError) as error:
                self.audit.emit("ros2-runtime", "estop_forward_failed", severity="error", error=str(error))

    def after_safety_sync(self) -> None:
        """Call after the shared safety state was mirrored into the gateway. The ROS latch is
        handed over to the safety gateway: it clears once the gateway has shown the stop and then cleared it."""
        if not self._estop_latched:
            return
        if self.gateway.estop_active or self.gateway.estop_latched:
            self._estop_seen_shared = True
        elif self._estop_seen_shared:
            self._estop_latched = False
            self._estop_seen_shared = False
            self.audit.emit("ros2-runtime", "estop_latch_cleared", note="the safety gateway reset its stop")

    # --- published state --------------------------------------------------------------

    def safety_state(self) -> dict:
        age = None if self._last_valid_ms is None else self.clock() - self._last_valid_ms
        return {
            "state": self.gateway.state.value,
            "operating_mode": self.gateway.operating_mode,
            "estop_active": bool(self.gateway.estop_active),
            "estop_latched": bool(self.gateway.estop_latched or self._estop_latched),
            "ros_estop_latched": self._estop_latched,
            "fault": self.gateway.fault,
            "last_decision": self._last_reason,
            "last_valid_cmd_vel_age_ms": age,
            "counters": dict(self.counters),
        }

    def safety_state_json(self) -> str:
        return json.dumps(self.safety_state(), sort_keys=True)

    def wheel_status(self) -> list[dict] | None:
        """Wheel readings the motors reported, or None when there are none. Never estimated."""
        found = []
        for cid in self.controller_ids:
            raw = self._read_wheels(cid)
            if not raw:
                continue
            readings = {name: raw[name] for name in WHEEL_FIELDS
                        if isinstance(raw.get(name), (int, float)) and not isinstance(raw.get(name), bool) and math.isfinite(raw[name])}
            if any(name in readings for name in WHEEL_FIELDS[:4]):
                found.append({"controller_id": cid, **readings})
        return found or None

    def _read_wheels(self, cid: str) -> dict | None:
        if self.wheel_reader is not None:
            return self.wheel_reader(cid)
        status = getattr(self.motors, "status", None)
        if status is None:
            return None
        try:
            value = status(cid)
        except Exception:  # noqa: BLE001 - no reading is better than a made-up one
            return None
        return value if isinstance(value, dict) else getattr(value, "__dict__", None)


class InboxMotors:
    """MotorSink for the ROS 2 runtime process: hands commands to the motor-controller service (motors/inbox.py)."""

    def __init__(self, inbox, status_max_age_ms: int = 1000) -> None:
        self.inbox = inbox
        self.status_max_age_ms = status_max_age_ms

    def send_command(self, cmd: MotorCommand, now: int | None = None) -> None:
        self.inbox.post(cmd)

    def stop(self, controller_id: str, reason: str = "stop") -> None:
        self.inbox.post_stop(controller_id, reason)

    def status(self, controller_id: str) -> dict | None:
        return self.inbox.read_status(controller_id, self.status_max_age_ms)


def create_node(bridge: CmdVelBridge, sync: Callable[[], Any], period_s: float = 0.05, subscribe_cmd_vel: bool = True,
                node_name: str = "hannah_ros2_runtime"):
    """The rclpy adapter. Imports rclpy here so this module loads without ROS."""
    from geometry_msgs.msg import Twist
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
    from std_msgs.msg import Bool, String

    node = Node(node_name)
    if subscribe_cmd_vel:
        def on_twist(msg) -> None:
            bridge.on_cmd_vel(msg.linear.x, msg.angular.z, other=(msg.linear.y, msg.linear.z, msg.angular.x, msg.angular.y))

        node.create_subscription(Twist, "/cmd_vel", on_twist, 10)
    # Reliable and transient-local, so a latched stop published before this node started still arrives.
    estop_qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(Bool, "/hannah/estop", lambda msg: bridge.on_estop(bool(msg.data)), estop_qos)
    state_pub = node.create_publisher(String, "/hannah/safety_state", 10)
    wheel_pub = node.create_publisher(String, "/hannah/wheel_status", 10)

    def tick() -> None:
        sync()
        bridge.after_safety_sync()
        bridge.watchdog_tick()
        state_pub.publish(String(data=bridge.safety_state_json()))
        wheels = bridge.wheel_status()
        if wheels:
            wheel_pub.publish(String(data=json.dumps(wheels, sort_keys=True)))

    node.create_timer(period_s, tick)
    return node
