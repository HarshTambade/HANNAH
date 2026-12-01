"""3.1c: sensor health (fresh, stale, fault) for the new sensor kinds, and proximity sensors feeding the safety gateway.

Unit level only: readings are handed in; no physical sensor is involved.
"""
import pytest

from hannah_robot_os.common import AuditLog, SafetyState
from hannah_robot_os.config import SafetyLimits
from hannah_robot_os.hardware.models import HardwareDevice
from hannah_robot_os.hardware.registry import HardwareRegistry
from hannah_robot_os.motors.base import MotorCommand
from hannah_robot_os.safety.gateway import SafetyGateway
from hannah_robot_os.sensors.manager import SensorManager, SensorReading

NOW = 10_000_000


def manager(required=()):
    audit = AuditLog()
    sm = SensorManager(audit=audit, registry=HardwareRegistry(audit=audit), required_sensor_ids=list(required), stale_after_ms=500)
    for device_id, kind in (("sonar", "ultrasonic"), ("depth", "stereo_depth"), ("lidar3d", "lidar_3d"), ("gnss", "gnss"), ("ft", "force_torque"), ("baro", "pressure")):
        sm.register_sensor(HardwareDevice(device_id=device_id, kind=kind))
    return sm


def command(linear, now=NOW):
    return MotorCommand(command_id="c", controller_id="m1", linear_x_mps=linear, issued_at_ms=now, ttl_ms=500, source="nav")


def test_new_kinds_register_and_others_are_refused():
    sm = manager()
    with pytest.raises(ValueError):
        sm.register_sensor(HardwareDevice(device_id="x", kind="motor_controller"))
    assert {item["kind"] for item in sm.status(now=NOW)["sensors"]} == {"ultrasonic", "stereo_depth", "lidar_3d", "gnss", "force_torque", "pressure"}


def test_fresh_stale_and_fault():
    sm = manager(required=["gnss"])
    assert sm.health("gnss", NOW) == "stale"
    sm.ingest(SensorReading("gnss", NOW, data={"fix": True}), now=NOW)
    assert sm.health("gnss", NOW + 100) == "fresh"
    assert sm.required_sensors_ok(NOW + 100)
    assert sm.health("gnss", NOW + 600) == "stale"
    assert not sm.required_sensors_ok(NOW + 600)
    sm.ingest(SensorReading("gnss", NOW + 700, fault="port closed"), now=NOW + 700)
    assert sm.health("gnss", NOW + 700) == "fault"
    assert not sm.required_sensors_ok(NOW + 700)
    assert sm.status(now=NOW + 700)["sensors"][3]["fault"] == "port closed"
    # A reading stamped in the future is not trusted.
    sm.ingest(SensorReading("gnss", NOW + 5_000), now=NOW + 800)
    assert sm.health("gnss", NOW + 800) == "stale"


def test_nearest_obstacle_uses_only_fresh_proximity_sensors():
    sm = manager()
    sm.ingest(SensorReading("sonar", NOW, data={"nearest_ahead_m": 0.9}), now=NOW)
    sm.ingest(SensorReading("depth", NOW, data={"nearest_ahead_m": 0.4}), now=NOW)
    sm.ingest(SensorReading("gnss", NOW, data={"nearest_ahead_m": 0.01}), now=NOW)   # not a proximity sensor
    sm.ingest(SensorReading("lidar3d", NOW, data={"nearest_ahead_m": float("nan")}), now=NOW)
    assert sm.nearest_obstacle_m(NOW) == 0.4
    sm.ingest(SensorReading("depth", NOW, data={"nearest_ahead_m": 0.1}, fault="usb reset"), now=NOW)
    assert sm.nearest_obstacle_m(NOW) == 0.9
    assert sm.nearest_obstacle_m(NOW + 1_000) is None


def gateway():
    return SafetyGateway(audit=AuditLog(), limits=SafetyLimits(max_linear_speed_mps=1.0, max_angular_speed_rps=1.0, command_ttl_ms=500))


def test_gateway_stops_and_slows_forward_motion_near_an_obstacle():
    gw = gateway()
    assert gw.evaluate_motion(command(0.5), now=NOW).allowed
    gw.set_obstacle_clearance(0.1)
    decision = gw.evaluate_motion(command(0.05), now=NOW)
    assert not decision.allowed and "stop distance" in decision.reason
    assert decision.state == SafetyState.SAFE_STOP
    assert gw.evaluate_motion(command(-0.2), now=NOW).allowed, "backing away is allowed"
    assert gw.evaluate_motion(command(0.0), now=NOW).allowed
    gw.set_obstacle_clearance(0.5)
    assert not gw.evaluate_motion(command(0.5), now=NOW).allowed
    assert gw.evaluate_motion(command(0.1), now=NOW).allowed
    gw.set_obstacle_clearance(float("inf"))
    assert gw.obstacle_clearance_m is None
    assert gw.evaluate_motion(command(0.5), now=NOW).allowed


def test_sensor_manager_feeds_the_gateway_and_a_dead_required_sensor_stops_everything():
    sm = manager(required=["sonar"])
    gw = gateway()
    sm.ingest(SensorReading("sonar", NOW, data={"nearest_ahead_m": 0.2}), now=NOW)
    gw.set_required_sensors_ok(sm.required_sensors_ok(NOW))
    gw.set_obstacle_clearance(sm.nearest_obstacle_m(NOW))
    assert "stop distance" in gw.evaluate_motion(command(0.3), now=NOW).reason
    # The sonar goes quiet: its last distance is no longer used, and its staleness stops the robot instead.
    gw.set_required_sensors_ok(sm.required_sensors_ok(NOW + 1_000))
    gw.set_obstacle_clearance(sm.nearest_obstacle_m(NOW + 1_000))
    assert gw.evaluate_motion(command(0.3, NOW + 1_000), now=NOW + 1_000).reason == "required sensors not healthy"
