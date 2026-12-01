"""A barometric pressure sensor: readings, a plausibility check and altitude.

The chip's bus (I2C, SPI) stays behind a source whose read() returns
(pressure in pascals, temperature in C or None), None when it has nothing
new, or raises. Altitude uses the international standard atmosphere:

    h = 44330.77 * (1 - (p / p0) ** 0.190263)

with p0 the sea-level pressure (101325 Pa by default) or a reference taken
where the robot stands (set_reference), which gives height above that point.
Barometric altitude drifts with the weather; it is a relative height over
minutes, not a survey.
"""
from __future__ import annotations

import time
from typing import Protocol

from .base import SensorChannel, finite

STANDARD_PA = 101325.0
# What a pressure sensor on a ground robot can honestly read: below 30 kPa is higher than Everest, above 110 kPa deeper than any mine air.
PLAUSIBLE_PA = (30000.0, 110000.0)


def altitude_m(pressure_pa: float, reference_pa: float = STANDARD_PA) -> float:
    if not (finite(pressure_pa) and finite(reference_pa)) or pressure_pa <= 0 or reference_pa <= 0:
        raise ValueError("pressures must be positive numbers")
    return 44330.77 * (1.0 - (pressure_pa / reference_pa) ** 0.190263)


class PressureSource(Protocol):
    def read(self) -> tuple[float, float | None] | None: ...


class PressureSensor(SensorChannel):
    kind = "barometric-pressure"

    def __init__(self, sensor_id: str = "barometer", source: PressureSource | None = None, *, reference_pa: float = STANDARD_PA, stale_after_s: float = 2.0, clock=time.time, frame: str = "base_link", source_name: str = "hardware"):
        super().__init__(sensor_id, stale_after_s=stale_after_s, clock=clock, frame=frame, source=source_name, description="barometric pressure sensor")
        self.source_obj = source
        self.reference_pa = float(reference_pa)

    def take(self, pressure_pa, temperature_c=None, measured_at: float | None = None) -> None:
        if not finite(pressure_pa):
            self.reject("not a number")
            return
        if not PLAUSIBLE_PA[0] <= pressure_pa <= PLAUSIBLE_PA[1]:
            self.fault(f"{pressure_pa:.0f} Pa is outside what the sensor can be reading")
            return
        temperature = round(float(temperature_c), 2) if finite(temperature_c) else None
        self.accept({"pressurePa": round(float(pressure_pa), 1), "temperatureC": temperature, "altitudeM": round(altitude_m(pressure_pa, self.reference_pa), 2), "referencePa": self.reference_pa}, measured_at)

    def set_reference(self, reference_pa: float | None = None) -> str:
        """Altitude from here on is relative to this pressure; with no value, to the current reading. Returns a refusal or ""."""
        if reference_pa is None:
            values = self.values()
            if values is None:
                return "no fresh reading to take as the reference"
            reference_pa = values["pressurePa"]
        if not finite(reference_pa) or not PLAUSIBLE_PA[0] <= reference_pa <= PLAUSIBLE_PA[1]:
            return "not a plausible reference pressure"
        self.reference_pa = float(reference_pa)
        if self._values is not None:
            self._values.update({"referencePa": self.reference_pa, "altitudeM": round(altitude_m(self._values["pressurePa"], self.reference_pa), 2)})
        return ""

    def poll(self) -> None:
        if self.source_obj is None:
            return
        try:
            reading = self.source_obj.read()
        except Exception as error:  # noqa: BLE001
            self.fault(f"the pressure source failed ({type(error).__name__})")
            return
        if reading is None:
            return
        if not isinstance(reading, (list, tuple)) or not reading:
            self.reject("not a reading")
            return
        self.take(reading[0], reading[1] if len(reading) > 1 else None)

    def describe(self) -> dict:
        return {**super().describe(), "messageType": "sensor_msgs/msg/FluidPressure", "resolution": "Pa; altitude by the standard atmosphere"}
