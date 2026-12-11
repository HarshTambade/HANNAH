"""A robot's profile: the file on the robot that says what it is and what its limits are.

The limits in this file are the ones the runtime enforces. HANNAH's server
receives a copy and may be stricter; it can't change this file.
"""
from __future__ import annotations

import json
import os
import platform
import socket

from . import PROTOCOL, __version__
from .hal.base import RobotAdapter
from .safety import LocalSafety

DEFAULT_PROFILE = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "profiles", "sim-diffdrive.json"))


class ProfileError(Exception):
    pass


def load_profile(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            profile = json.load(handle)
    except OSError as error:
        raise ProfileError(f"The profile {path} can't be read ({type(error).__name__}).") from None
    except ValueError:
        raise ProfileError(f"The profile {path} isn't valid JSON.") from None
    if not isinstance(profile, dict):
        raise ProfileError(f"The profile {path} must be a JSON object.")
    if profile.get("adapter") not in ("kinematic", "arm-kinematic", "ros2"):
        raise ProfileError("The profile's adapter must be 'kinematic', 'arm-kinematic' or 'ros2'.")
    profile["_dir"] = os.path.dirname(os.path.abspath(path))
    return profile


def _world(profile: dict) -> dict:
    reference = profile.get("world")
    if isinstance(reference, dict):
        return reference
    if not reference:
        raise ProfileError("The profile names no world file.")
    path = reference if os.path.isabs(reference) else os.path.join(profile["_dir"], reference)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        raise ProfileError(f"The world file {path} can't be read.") from None


def build_adapter(profile: dict, sim_speed: float = 1.0, state_dir: str | None = None) -> RobotAdapter:
    if profile["adapter"] == "kinematic":
        from .hal.kinematic import KinematicSimAdapter
        world = _world(profile)
        limits = dict(profile.get("limits") or {})
        limits.setdefault("keepOut", world.get("keepOut", []))
        return KinematicSimAdapter(world, limits, profile.get("robot"), profile.get("simulation"), time_factor=sim_speed, inputs_path=os.path.join(state_dir, "sim-inputs.json") if state_dir else None)
    if profile["adapter"] == "arm-kinematic":
        from .hal.arm import ArmSimAdapter
        return ArmSimAdapter(_world(profile), dict(profile.get("limits") or {}), profile.get("simulation"), time_factor=sim_speed, inputs_path=os.path.join(state_dir, "sim-inputs.json") if state_dir else None)
    from .hal.ros2 import Ros2Adapter  # needs a sourced ROS 2 environment
    return Ros2Adapter(profile)


def sensor_suite(profile: dict):
    """The serial sensors the profile names beside the adapter's own (sensors/suite.py), or None."""
    if not profile.get("sensors"):
        return None
    from .sensors.suite import from_profile
    try:
        return from_profile(profile["sensors"])
    except (ValueError, TypeError) as error:
        raise ProfileError(f"The profile's sensors can't be set up: {error}") from None


def descriptor(profile: dict, adapter: RobotAdapter, suite=None) -> dict:
    """What the robot tells HANNAH about itself at enrollment."""
    described = adapter.describe()
    if suite is not None:
        described = {**described, "sensors": [*(described.get("sensors") or []), *suite.describe()]}
    identity = profile.get("identity") or {}
    return {
        "manufacturer": identity.get("manufacturer", ""), "model": identity.get("model", ""),
        "os": identity.get("os") or f"{platform.system()} {platform.release()}", "compute": identity.get("compute") or platform.machine(),
        "softwareVersion": identity.get("softwareVersion", ""), "firmwareVersion": identity.get("firmwareVersion", ""),
        "rosDistro": described.get("rosDistro") or identity.get("rosDistro", ""),
        "runtimeVersion": __version__, "adapter": adapter.name, "hostname": socket.gethostname()[:80],
        **{key: described.get(key) for key in ("robotType", "protocols", "sensors", "actuators", "devices", "capabilities", "places", "dock", "world", "limits", "simulation")},
        "protocols": described.get("protocols") or [PROTOCOL],
    }


PROXIMITY_TYPES = {"ultrasonic", "depth", "stereo-depth", "3d-lidar"}


def local_safety(adapter: RobotAdapter, suite=None) -> LocalSafety:
    described = adapter.describe()
    sensors = [*(described.get("sensors") or []), *(suite.describe() if suite is not None else [])]
    cameras = [sensor["id"] for sensor in sensors if "camera" in str(sensor.get("type", ""))]
    # Every proximity sensor is required for motion; every force/torque sensor for arm motion.
    proximity = [sensor["id"] for sensor in sensors if sensor.get("type") in PROXIMITY_TYPES]
    force = [sensor["id"] for sensor in sensors if sensor.get("type") == "force-torque"]
    return LocalSafety(described["limits"], described["capabilities"], described.get("world"), described["limits"].get("robotRadius", 0.2), described.get("devices"), described.get("dock"), cameras, required_sensors=proximity, force_sensors=force)
