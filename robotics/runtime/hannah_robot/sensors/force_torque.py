"""A 6-axis force/torque sensor: readings, bias (tare) and limit checks.

The vendor's interface (EtherCAT, CAN, a serial or UDP stream) stays behind a
source object whose read() returns six numbers (Fx, Fy, Fz in newtons,
Tx, Ty, Tz in newton-metres) or None when it has nothing new; it raises when
it can't read. No vendor SDK is assumed.

Tare: an unloaded sensor rarely reads zero. tare() takes the current raw
reading as the bias and subtracts it from every reading after; it is refused
unless the reading is fresh, because a bias from an old reading is worse than
none.

Limits: per-axis absolute limits and limits on the force and torque
magnitudes. A reading over a limit is still a fresh reading (the sensor is
working); it says "limitExceeded" with the axes, and LocalSafety refuses arm
motion while it does.
"""
from __future__ import annotations

import math
import time
from typing import Protocol

from .base import FRESH, SensorChannel, finite

AXES = ("fx", "fy", "fz", "tx", "ty", "tz")


class WrenchSource(Protocol):
    def read(self) -> tuple[float, float, float, float, float, float] | None: ...


class ForceTorqueSensor(SensorChannel):
    kind = "force-torque"

    def __init__(self, sensor_id: str, source: WrenchSource | None = None, *, limits: dict | None = None, max_force_n: float | None = None, max_torque_nm: float | None = None, saturation: float | None = None, stale_after_s: float = 0.2, clock=time.time, frame: str = "ft_link", source_name: str = "hardware"):
        super().__init__(sensor_id, stale_after_s=stale_after_s, clock=clock, frame=frame, source=source_name, description="6-axis force/torque sensor")
        self.source_obj = source
        self.limits = {axis: float(value) for axis, value in (limits or {}).items() if axis in AXES and finite(value) and value > 0}
        self.max_force = float(max_force_n) if finite(max_force_n) else None
        self.max_torque = float(max_torque_nm) if finite(max_torque_nm) else None
        # The sensor's own measuring range: a raw value at or past it is clipped, not a measurement.
        self.saturation = float(saturation) if finite(saturation) else None
        self.bias = [0.0] * 6
        self._raw: list[float] | None = None

    def take(self, wrench, measured_at: float | None = None) -> None:
        if not isinstance(wrench, (list, tuple)) or len(wrench) != 6 or not all(finite(value) for value in wrench):
            self.reject("not six finite numbers")
            return
        raw = [float(value) for value in wrench]
        if self.saturation is not None and any(abs(value) >= self.saturation for value in raw):
            self.fault("a reading at the sensor's measuring range (saturated or overloaded)")
            return
        self._raw = raw
        values = [value - bias for value, bias in zip(raw, self.bias)]
        named = {axis: round(value, 4) for axis, value in zip(AXES, values)}
        force = math.sqrt(sum(value * value for value in values[:3]))
        torque = math.sqrt(sum(value * value for value in values[3:]))
        exceeded = sorted(axis for axis, limit in self.limits.items() if abs(named[axis]) > limit)
        if self.max_force is not None and force > self.max_force:
            exceeded.append("force")
        if self.max_torque is not None and torque > self.max_torque:
            exceeded.append("torque")
        self.accept({**named, "forceN": round(force, 4), "torqueNm": round(torque, 4), "tared": any(self.bias), "limitExceeded": exceeded}, measured_at)

    def poll(self) -> None:
        if self.source_obj is None:
            return
        try:
            wrench = self.source_obj.read()
        except Exception as error:  # noqa: BLE001 - a source that raises can't measure
            self.fault(f"the force/torque source failed ({type(error).__name__})")
            return
        if wrench is not None:
            self.take(wrench)

    def tare(self) -> str:
        """Take the current raw reading as the bias. Returns a refusal, or "" when done."""
        if self.health() != FRESH or self._raw is None:
            return "the sensor has no fresh reading to tare against"
        self.bias = list(self._raw)
        self.take(self._raw, self._measured_at)
        return ""

    def clear_tare(self) -> None:
        self.bias = [0.0] * 6

    def within_limits(self) -> bool:
        values = self.values()
        return values is not None and not values["limitExceeded"]

    def describe(self) -> dict:
        return {**super().describe(), "messageType": "geometry_msgs/msg/WrenchStamped", "resolution": "Fx Fy Fz (N), Tx Ty Tz (N m)"}
