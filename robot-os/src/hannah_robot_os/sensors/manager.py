from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..common import AuditLog, now_ms
from ..hardware.models import HardwareDevice
from ..hardware.registry import HardwareRegistry

SENSOR_KINDS = {
    "sensor", "camera", "lidar", "imu", "gps", "battery", "depth",
    # 3.1c: GNSS, ultrasonic range, 6-axis force/torque, barometric pressure, stereo depth and 3-D lidar point clouds.
    "gnss", "ultrasonic", "force_torque", "pressure", "stereo_depth", "lidar_3d",
}
# Kinds whose readings carry data["nearest_ahead_m"]: the obstacle clearance the safety gateway reads.
PROXIMITY_KINDS = {"ultrasonic", "depth", "stereo_depth", "lidar_3d"}
FRESH, STALE, FAULT = "fresh", "stale", "fault"


@dataclass
class SensorReading:
    device_id: str
    ts_ms: int
    frame_id: str = ""
    data: dict = field(default_factory=dict)
    valid: bool = True
    # Set by a driver that knows the sensor is broken (a port that can't be read, a saturated reading).
    fault: str = ""


@dataclass
class SensorManager:
    audit: AuditLog
    registry: HardwareRegistry
    required_sensor_ids: list[str] = field(default_factory=list)
    stale_after_ms: int = 2000
    _last_readings: dict[str, SensorReading] = field(default_factory=dict)

    def register_sensor(self, device: HardwareDevice) -> HardwareDevice:
        if device.kind not in SENSOR_KINDS:
            raise ValueError(f"not a sensor kind: {device.kind}")
        return self.registry.register(device)

    def ingest(self, reading: SensorReading, now: int | None = None) -> SensorReading:
        now = now_ms() if now is None else now
        device = self.registry.get(reading.device_id)
        if not device:
            raise KeyError(f"unknown sensor: {reading.device_id}")
        age = now - reading.ts_ms
        reading.valid = reading.valid and not reading.fault and age >= 0 and age <= self.stale_after_ms
        self._last_readings[reading.device_id] = reading
        self.registry.mark_seen(reading.device_id, "fault" if reading.fault else "ok" if reading.valid else "stale")
        if not reading.valid:
            self.audit.emit("sensor-manager", "invalid_reading", severity="warning", device_id=reading.device_id, age_ms=age, fault=reading.fault or None)
        return reading

    def health(self, sensor_id: str, now: int | None = None) -> str:
        """fresh, stale or fault: the one word the safety layer needs about any sensor."""
        now = now_ms() if now is None else now
        r = self._last_readings.get(sensor_id)
        if r is not None and r.fault:
            return FAULT
        if r is None or not r.valid or now - r.ts_ms > self.stale_after_ms or now < r.ts_ms:
            return STALE
        return FRESH

    def required_sensors_ok(self, now: int | None = None) -> bool:
        now = now_ms() if now is None else now
        return all(self.health(sid, now) == FRESH for sid in self.required_sensor_ids)

    def nearest_obstacle_m(self, now: int | None = None) -> float | None:
        """The closest obstacle ahead any fresh proximity sensor reports, or None when none reports one.

        A proximity sensor that isn't fresh contributes nothing here; required_sensors_ok
        is what stops the robot when a required one goes stale or faults.
        """
        now = now_ms() if now is None else now
        best = None
        for device in self.registry.list():
            if device.kind not in PROXIMITY_KINDS or self.health(device.device_id, now) != FRESH:
                continue
            value = self._last_readings[device.device_id].data.get("nearest_ahead_m")
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
                best = float(value) if best is None else min(best, float(value))
        return best

    def status(self, now: int | None = None) -> dict:
        now = now_ms() if now is None else now
        sensors = [d for d in self.registry.list() if d.kind in SENSOR_KINDS]
        out = []
        for d in sensors:
            r = self._last_readings.get(d.device_id)
            out.append({
                "device_id": d.device_id,
                "kind": d.kind,
                "health": d.health,
                "state": self.health(d.device_id, now),
                "last_seen_ms": d.last_seen_ms,
                "reading_ts_ms": r.ts_ms if r else None,
                "valid": bool(r.valid) if r else False,
                "stale": (r is None) or (now - r.ts_ms > self.stale_after_ms),
                **({"fault": r.fault} if r is not None and r.fault else {}),
            })
        return {"required_ok": self.required_sensors_ok(now), "nearest_obstacle_m": self.nearest_obstacle_m(now), "sensors": out}
