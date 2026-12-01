"""The extra sensors a robot carries beside what its adapter reports, polled together.

The runtime polls a SensorSuite every tick and merges its reports into the
robot's state under "sensors", next to the adapter's own (lidar, odometry...).
From there they go to HANNAH with every state report and to LocalSafety,
exactly as the adapter's sensors do. A suite never moves anything: what it
reports reaches the motors only through the safety checks.

A profile can name serial sensors, which need nothing but a port:

    "sensors": [
      {"id": "gnss", "driver": "nmea", "port": "/dev/ttyUSB0", "baud": 9600},
      {"id": "sonar_front", "driver": "maxbotix", "port": "/dev/ttyS1", "unit": "mm", "maxRange": 5.0}
    ]

Sensors read through a board's GPIO, a bus or a vendor library need a reader
or source object, which is code for that robot: they are added with add().
"""
from __future__ import annotations

import time

from .base import SensorChannel
from .nmea import GnssReceiver
from .serial_line import SerialLine
from .ultrasonic import MaxbotixSerial


class SensorSuite:
    def __init__(self, channels: list[SensorChannel] | None = None, clock=time.time):
        self.clock = clock
        self.channels: dict[str, SensorChannel] = {}
        for channel in channels or []:
            self.add(channel)

    def add(self, channel: SensorChannel) -> None:
        if channel.id in self.channels:
            raise ValueError(f"two sensors called {channel.id}")
        self.channels[channel.id] = channel

    def poll(self) -> None:
        for channel in self.channels.values():
            try:
                channel.poll()
            except Exception as error:  # noqa: BLE001 - one broken driver must not stop the others or the control loop
                channel.fault(f"the driver failed ({type(error).__name__})")

    def reports(self, now: float | None = None) -> dict:
        now = self.clock() if now is None else now
        return {sensor_id: channel.report(now) for sensor_id, channel in self.channels.items()}

    def describe(self) -> list[dict]:
        return [channel.describe() for channel in self.channels.values()]

    def close(self) -> None:
        for channel in self.channels.values():
            close = getattr(channel, "close", None)
            if close is not None:
                close()


def from_profile(entries: list, clock=time.time) -> SensorSuite:
    """The serial sensors a profile names. Raises ValueError on an entry it can't build."""
    suite = SensorSuite(clock=clock)
    for entry in entries or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not isinstance(entry.get("port"), str):
            raise ValueError("each sensor entry needs an id and a port")
        line = SerialLine(entry["port"], int(entry.get("baud", 9600)))
        driver = entry.get("driver")
        stale = float(entry.get("staleAfterS", 2.0 if driver == "nmea" else 0.5))
        if driver == "nmea":
            suite.add(GnssReceiver(entry["id"], line, stale_after_s=stale, max_hdop=entry.get("maxHdop"), clock=clock, frame=entry.get("frame", "gps_link")))
        elif driver == "maxbotix":
            suite.add(MaxbotixSerial(entry["id"], line, unit=entry.get("unit", "mm"), min_range=float(entry.get("minRange", 0.3)), max_range=float(entry.get("maxRange", 5.0)), bearing_deg=float(entry.get("bearingDeg", 0.0)), stale_after_s=stale, clock=clock, frame=entry.get("frame", "sonar_link")))
        else:
            raise ValueError(f"sensor {entry['id']}: unknown driver {driver!r} (nmea or maxbotix)")
    return suite
