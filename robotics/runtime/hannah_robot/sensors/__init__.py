"""Sensor drivers beyond what a robot's adapter reports: GNSS, ultrasonic, force/torque, pressure, depth and 3-D lidar.

Standard library only. Each driver reports health (fresh, stale, fault) in
the shape the runtime's other sensors use, so LocalSafety can require any of
them, and the proximity sensors report the nearest obstacle ahead, which the
obstacle logic reads. None of this has been run against physical hardware.
"""
from .base import FAULT, FRESH, STALE, SensorChannel, nearest_ahead
from .force_torque import ForceTorqueSensor
from .nmea import GnssReceiver, NmeaError
from .pointcloud import PointCloudSensor, summarize
from .pressure import PressureSensor, altitude_m
from .serial_line import LineSplitter, SerialError, SerialLine
from .suite import SensorSuite, from_profile
from .ultrasonic import EchoTimingUltrasonic, MaxbotixSerial, UltrasonicSensor, parse_maxbotix

__all__ = [
    "FAULT", "FRESH", "STALE", "SensorChannel", "nearest_ahead", "ForceTorqueSensor", "GnssReceiver", "NmeaError",
    "PointCloudSensor", "summarize", "PressureSensor", "altitude_m", "LineSplitter", "SerialError", "SerialLine",
    "SensorSuite", "from_profile", "EchoTimingUltrasonic", "MaxbotixSerial", "UltrasonicSensor", "parse_maxbotix",
]
