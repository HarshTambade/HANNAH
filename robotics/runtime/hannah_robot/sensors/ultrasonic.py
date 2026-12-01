"""Ultrasonic range finders: serial MaxBotix-style frames, and echo timing through a pluggable reader.

Serial: MaxBotix MaxSonar sensors send `R` + digits + CR, continuously, at
9600 baud (TTL or RS-232 levels: an inverted RS-232 line needs the matching
adapter, which is wiring, not software). The digits are the range in a unit
that depends on the model family, so it is configured, never guessed from
the data alone:

  "in"  LV-MaxSonar:  R### inches
  "cm"  XL-MaxSonar:  R### centimetres
  "mm"  HRLV/HRXL:    R#### millimetres

A frame that isn't exactly that is garbage and is dropped. A reading at or
past the model's maximum is "no echo" (nothing within range), which is
reported as such: it is not a distance and not a fault.

Echo timing (HC-SR04 and the like on GPIO): this module doesn't touch GPIO.
A reader object does, with whatever the board offers (libgpiod, a
microcontroller), and returns the echo pulse width in seconds, None when
no echo came back in time, or raises when it can't measure at all.
"""
from __future__ import annotations

import time
from typing import Protocol

from .base import SensorChannel, finite
from .serial_line import LineFed, LineSplitter, SerialLine

UNITS = {"in": 0.0254, "cm": 0.01, "mm": 0.001}
DIGITS = {"in": 3, "cm": 3, "mm": 4}
SPEED_OF_SOUND = 343.0   # m/s in dry air at 20 C


class UltrasonicError(ValueError):
    pass


def parse_maxbotix(frame, unit: str = "mm") -> float:
    """One frame (`R1234`, with or without the CR) as metres. Raises UltrasonicError."""
    if unit not in UNITS:
        raise UltrasonicError(f"unknown unit {unit!r}")
    if isinstance(frame, (bytes, bytearray)):
        try:
            frame = bytes(frame).decode("ascii")
        except UnicodeDecodeError:
            raise UltrasonicError("not ASCII") from None
    frame = frame.strip("\r\n")
    digits = frame[1:]
    if not frame.startswith("R") or len(digits) != DIGITS[unit] or not digits.isdigit():
        raise UltrasonicError(f"not an R{'#' * DIGITS[unit]} frame")
    return int(digits) * UNITS[unit]


class EchoReader(Protocol):
    def echo_seconds(self) -> float | None:
        """Trigger one ping and return the echo pulse width (s); None when no echo returned in time."""


class UltrasonicSensor(SensorChannel):
    """A range finder pointing in one direction from the robot. Reports nearestAheadM when it faces ahead.

    `bearing_deg` is where it points in the robot's frame (0 ahead, +90 left).
    A sensor within `ahead_deg` of straight ahead feeds the obstacle logic.
    """

    kind = "ultrasonic"
    proximity = True

    def __init__(self, sensor_id: str, *, min_range: float = 0.2, max_range: float = 5.0, bearing_deg: float = 0.0, ahead_deg: float = 30.0, stale_after_s: float = 0.5, clock=time.time, source: str = "hardware", frame: str = "sonar_link", description: str = "ultrasonic range finder"):
        super().__init__(sensor_id, stale_after_s=stale_after_s, clock=clock, frame=frame, source=source, description=description)
        if not (finite(min_range) and finite(max_range) and 0 <= min_range < max_range):
            raise ValueError("min_range and max_range must be numbers with min_range < max_range")
        self.min_range, self.max_range = float(min_range), float(max_range)
        self.bearing_deg = float(bearing_deg)
        self.ahead = abs(((self.bearing_deg + 180.0) % 360.0) - 180.0) <= ahead_deg

    def take_range(self, metres: float | None, measured_at: float | None = None) -> None:
        """A measured range in metres, or None for no echo. Below min_range the sensor can't see: that is reported at min_range."""
        if metres is None or metres >= self.max_range:
            self.accept({"rangeM": None, "noEcho": True, "bearingDeg": self.bearing_deg, "maxRange": self.max_range, "nearestAheadM": None}, measured_at)
            return
        if not finite(metres) or metres < 0:
            self.reject("not a distance")
            return
        distance = max(self.min_range, float(metres))
        self.accept({"rangeM": round(distance, 3), "noEcho": False, "bearingDeg": self.bearing_deg, "maxRange": self.max_range, "nearestAheadM": round(distance, 3) if self.ahead else None}, measured_at)

    def describe(self) -> dict:
        return {**super().describe(), "messageType": "sensor_msgs/msg/Range", "resolution": f"{self.min_range:.2f}-{self.max_range:.2f} m, bearing {self.bearing_deg:.0f} degrees"}


class MaxbotixSerial(LineFed, UltrasonicSensor):
    """A MaxBotix range finder's serial output."""

    def __init__(self, sensor_id: str, line: SerialLine | None = None, *, unit: str = "mm", **options):
        if unit not in UNITS:
            raise ValueError(f"unknown unit {unit!r}")
        options.setdefault("description", f"MaxBotix-style serial range finder (R{'#' * DIGITS[unit]}, {unit})")
        super().__init__(sensor_id, **options)
        self.line = line
        self.unit = unit
        self.splitter = LineSplitter(b"\r\n", max_length=8)
        self.counters["garbage"] = 0

    def on_line(self, text) -> None:
        # A sensor powering up sends its name and copyright first; anything that isn't a frame is skipped.
        try:
            metres = parse_maxbotix(text, self.unit)
        except UltrasonicError as error:
            self.counters["garbage"] += 1
            self.reject(str(error))
            return
        self.take_range(metres)


class EchoTimingUltrasonic(UltrasonicSensor):
    """An echo-timing range finder (HC-SR04 style) behind a reader; poll() pings once."""

    def __init__(self, sensor_id: str, reader: EchoReader, *, speed_of_sound: float = SPEED_OF_SOUND, **options):
        options.setdefault("description", "ultrasonic range finder, echo timing")
        super().__init__(sensor_id, **options)
        self.reader = reader
        self.speed_of_sound = float(speed_of_sound)

    def poll(self) -> None:
        try:
            width = self.reader.echo_seconds()
        except Exception as error:  # noqa: BLE001 - whatever the reader raises means the sensor can't measure
            self.fault(f"the echo reader failed ({type(error).__name__}: {error})"[:160])
            return
        if width is None:
            self.take_range(None)
            return
        if not finite(width) or width < 0:
            self.reject("not a pulse width")
            return
        self.take_range(width * self.speed_of_sound / 2.0)
