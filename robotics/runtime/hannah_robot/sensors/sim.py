"""Simulated devices for HANNAH's built-in simulator, behind the same drivers real devices use.

Each one produces what the device would put on its wire or return from its
reader (NMEA sentences, echo pulse widths, points, pascals, a wrench), and the
real driver parses it. So the simulator exercises the parsing, health and
obstacle paths, not a shortcut around them. None of this is a model of a
particular product.
"""
from __future__ import annotations

import math
import random

from .force_torque import ForceTorqueSensor
from .nmea import GnssReceiver, with_checksum
from .pointcloud import PointCloudSensor
from .pressure import STANDARD_PA, PressureSensor
from .ultrasonic import SPEED_OF_SOUND, EchoTimingUltrasonic

# The simulated room's origin on the Earth: an arbitrary point, stated so nobody mistakes it for a survey.
DATUM = {"latitude": 51.5, "longitude": -0.12, "altitudeM": 35.0}
EARTH_M_PER_DEG = 111_320.0
NAMES = ("sonar_front", "depth", "gnss", "barometer", "force_torque")


class _EchoFromRay:
    """An EchoReader: the round-trip time to the nearest thing in a narrow cone, as an HC-SR04 would measure it."""

    def __init__(self, cast, bearing: float, max_range: float):
        self.cast, self.bearing, self.max_range = cast, bearing, max_range

    def echo_seconds(self):
        distance = min(self.cast(self.bearing + offset) for offset in (-0.13, 0.0, 0.13))   # about 15 degrees wide
        return None if distance >= self.max_range else 2.0 * distance / SPEED_OF_SOUND


class _PointsFromRays:
    """A forward depth sensor: rays across its field of view, each hit a column of points from floor to the obstacle's top."""

    def __init__(self, cast, fov_deg: float = 86.0, columns: int = 43, max_range: float = 6.0, rng: random.Random | None = None):
        self.cast, self.fov, self.columns, self.max_range = cast, math.radians(fov_deg), columns, max_range
        self.random = rng or random.Random(11)

    def read(self):
        points = []
        for column in range(self.columns):
            angle = self.fov * (0.5 - (column + 0.5) / self.columns)
            distance = self.cast(angle)
            if distance > self.max_range:
                points.append((math.nan, math.nan, math.nan))   # no depth: what a stereo camera gives for a far or textureless patch
                continue
            x, y = math.cos(angle) * distance, math.sin(angle) * distance
            points.append((x * 0.6, y * 0.6, 0.0))                 # the floor in front of the obstacle, filtered out by height
            for z in (0.15, 0.4, 0.7):
                points.append((x, y, z))
        if self.random.random() < 0.2:
            points.append((0.35, 0.0, 0.3))                         # one speckle point close ahead: must not stop the robot
        return points


class _Barometer:
    def __init__(self, altitude, rng: random.Random):
        self.altitude, self.random = altitude, rng

    def read(self):
        height = self.altitude() + self.random.gauss(0.0, 0.05)
        return STANDARD_PA * (1.0 - height / 44330.77) ** (1.0 / 0.190263), 21.0


class _Wrench:
    """An unloaded sensor on the robot's top plate: a bias the tare removes, and a little noise."""

    def __init__(self, rng: random.Random):
        self.random = rng
        self.load = [0.0] * 6

    def read(self):
        bias = (1.8, -0.9, 3.2, 0.04, -0.02, 0.01)
        return tuple(b + l + self.random.gauss(0.0, 0.02) for b, l in zip(bias, self.load))


def gnss_sentences(x: float, y: float, yaw: float, speed: float, sim_time: float, *, satellites: int = 9, hdop: float = 0.9) -> list[str]:
    """GGA, GSA and RMC for a position in the room, as a receiver would send them."""
    lat = DATUM["latitude"] + y / EARTH_M_PER_DEG
    lon = DATUM["longitude"] + x / (EARTH_M_PER_DEG * math.cos(math.radians(DATUM["latitude"])))

    def coordinate(value: float, digits: int, positive: str, negative: str) -> tuple[str, str]:
        whole = abs(value)
        degrees = int(whole)
        return f"{degrees:0{digits}d}{(whole - degrees) * 60.0:07.4f}", positive if value >= 0 else negative

    lat_text, ns = coordinate(lat, 2, "N", "S")
    lon_text, ew = coordinate(lon, 3, "E", "W")
    seconds = 12 * 3600 + sim_time
    utc = f"{int(seconds // 3600) % 24:02d}{int(seconds // 60) % 60:02d}{seconds % 60:05.2f}"
    course = (90.0 - math.degrees(yaw)) % 360.0
    return [
        with_checksum(f"GNGGA,{utc},{lat_text},{ns},{lon_text},{ew},1,{satellites:02d},{hdop:.1f},{DATUM['altitudeM']:.1f},M,47.0,M,,"),
        with_checksum(f"GNGSA,A,3,03,07,08,10,16,20,21,26,27,,,,{hdop + 0.6:.1f},{hdop:.1f},{hdop + 0.4:.1f}"),
        with_checksum(f"GNRMC,{utc},A,{lat_text},{ns},{lon_text},{ew},{abs(speed) / 0.514444:.2f},{course:.1f},010126,,,A"),
    ]


def build(names, cast, altitude, seed: int = 7) -> dict:
    """The simulated sensors named (a subset of NAMES), each a real driver fed by a simulated device."""
    rng = random.Random(seed + 101)
    made = {}
    for name in names:
        if name == "sonar_front":
            made[name] = EchoTimingUltrasonic(name, _EchoFromRay(cast, 0.0, 4.0), min_range=0.03, max_range=4.0, stale_after_s=1.0, source="simulated", description="Simulated forward ultrasonic range finder (echo timing), 4 m")
        elif name == "depth":
            made[name] = PointCloudSensor(name, _PointsFromRays(cast, rng=random.Random(seed + 7)), kind="stereo-depth", stale_after_s=1.0, source_name="simulated", description="Simulated forward stereo depth, 86 degrees, 6 m, summarized per sector", sectors=12, max_range=6.0, min_range=0.05, ahead_deg=25.0)
        elif name == "gnss":
            made[name] = GnssReceiver(name, stale_after_s=3.0, max_hdop=5.0, source="simulated")
        elif name == "barometer":
            made[name] = PressureSensor(name, _Barometer(altitude, rng), stale_after_s=3.0, source_name="simulated")
        elif name == "force_torque":
            made[name] = ForceTorqueSensor(name, _Wrench(rng), max_force_n=40.0, max_torque_nm=4.0, stale_after_s=1.0, source_name="simulated")
        else:
            raise ValueError(f"no simulated sensor called {name!r}; known: {', '.join(NAMES)}")
    return made

