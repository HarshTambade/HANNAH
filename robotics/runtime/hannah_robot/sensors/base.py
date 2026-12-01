"""What every sensor driver here has in common: a last reading, when it was measured, and its health.

Health is one of three words, so the safety layer can require a sensor without
knowing what kind it is:

  fresh   a reading arrived within the sensor's staleness limit and it is valid
  stale   the last reading is older than that limit, or none has arrived yet
  fault   the sensor or its line reported an error (a port that can't be read,
          a reading out of the device's physical range, a reader that raised)

A report is the dict the runtime puts under state["sensors"][id], in the shape
the existing sensors use: "ok" is True only for a fresh reading, and a sensor
that isn't fresh says why ("problem") and carries no value, so nothing
downstream can mistake an old number for a current one.
"""
from __future__ import annotations

import math
import time

FRESH, STALE, FAULT = "fresh", "stale", "fault"


def finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class SensorChannel:
    """One sensor: its identity, its last good reading and its health."""

    #: The type shown in the robot's description ("gnss", "ultrasonic", ...).
    kind = "sensor"
    #: True for a sensor whose report carries "nearestAheadM": the obstacle logic reads it.
    proximity = False

    def __init__(self, sensor_id: str, *, stale_after_s: float = 1.0, clock=time.time, frame: str = "base_link", source: str = "hardware", description: str = ""):
        if not sensor_id or not isinstance(sensor_id, str):
            raise ValueError("a sensor needs an id")
        if not finite(stale_after_s) or stale_after_s <= 0:
            raise ValueError("stale_after_s must be a positive number")
        self.id = sensor_id
        self.stale_after_s = float(stale_after_s)
        self.clock = clock
        self.frame = frame
        self.source = source
        self.description = description
        self._values: dict | None = None
        self._measured_at: float | None = None
        self._fault: str = ""
        self.counters = {"readings": 0, "rejected": 0}

    # ---- what drivers call ----
    def accept(self, values: dict, measured_at: float | None = None) -> None:
        """A valid reading. Clears a fault: the sensor is talking sensibly again."""
        self._values = dict(values)
        self._measured_at = self.clock() if measured_at is None else float(measured_at)
        self._fault = ""
        self.counters["readings"] += 1

    def reject(self, why: str = "") -> None:
        """Input that wasn't a reading (garbage, a bad checksum). Counted; it changes nothing else."""
        self.counters["rejected"] += 1

    def fault(self, problem: str) -> None:
        """The sensor or its line is broken. The last reading is dropped with it."""
        self._fault = problem or "fault"
        self._values = None

    def poll(self) -> None:
        """Read whatever the device has sent. A driver with a line or a reader overrides this."""

    # ---- what the runtime and safety read ----
    def health(self, now: float | None = None) -> str:
        if self._fault:
            return FAULT
        now = self.clock() if now is None else now
        if self._values is None or self._measured_at is None:
            return STALE
        age = now - self._measured_at
        # A reading from the future is as untrustworthy as an old one.
        return FRESH if -0.5 <= age <= self.stale_after_s else STALE

    def values(self, now: float | None = None) -> dict | None:
        """The last reading, only while it is fresh."""
        return dict(self._values) if self.health(now) == FRESH else None

    def extra_ok(self, values: dict) -> str:
        """A sensor-specific reason a fresh reading still isn't good enough (a GNSS with no fix). Empty when fine."""
        return ""

    def report(self, now: float | None = None) -> dict:
        now = self.clock() if now is None else now
        health = self.health(now)
        base = {"health": health, "source": self.source}
        if self._measured_at is not None:
            base["measuredAt"] = int(self._measured_at * 1000)
        if health == FAULT:
            return {"ok": False, **base, "problem": self._fault}
        if health == STALE:
            if self._measured_at is None:
                problem = "no reading yet"
            else:
                problem = f"no fresh reading for {max(0.0, now - self._measured_at):.1f} s"
            return {"ok": False, **base, "problem": problem}
        values = dict(self._values or {})
        problem = self.extra_ok(values)
        return {"ok": not problem, **base, **({"problem": problem} if problem else {}), **values}

    def describe(self) -> dict:
        return {"id": self.id, "type": self.kind, "description": self.description, "frame": self.frame, "rateHz": None, "staleAfterS": self.stale_after_s}


def nearest_ahead(sensors: dict) -> tuple[float, str] | None:
    """The closest obstacle ahead any proximity sensor reports, as (metres, sensor id).

    Only sensors that are "ok" count: a stale or faulted sensor tells nothing
    about what is ahead, and LocalSafety refuses motion when a required one
    is in that state. None when no proximity sensor reports.
    """
    best: tuple[float, str] | None = None
    for sensor_id, reading in (sensors or {}).items():
        if not isinstance(reading, dict) or reading.get("ok") is not True:
            continue
        distance = reading.get("nearestAheadM")
        if finite(distance) and (best is None or distance < best[0]):
            best = (float(distance), sensor_id)
    return best
