"""Motion handed from the ROS 2 runtime to the motor-controller service.

The motor-controller service is the only process that opens the motor
controllers. The ROS 2 runtime (ros2/bridge.py) is another process, so the
commands its safety gateway allowed are passed over in files:

- `<controller_id>.json` holds the newest command or stop for that
  controller (written atomically; a newer one replaces an older one). The
  motor-controller service claims it by renaming it, so a command written
  while it is being read is never lost or applied twice;
- `<controller_id>.status.json` is the controller status the motor-controller
  service last read from the hardware, for the ROS 2 runtime to publish.

The motor-controller service checks every command again with its own safety
gateway (which follows the shared safety state) and its motor manager (limits,
time to live, ramp, watchdog). A file here is a request, never permission.
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict
from pathlib import Path

from ..common import now_ms
from .base import ControllerStatus, MotorCommand

COMMAND_FIELDS = ("command_id", "controller_id", "linear_x_mps", "angular_z_rps", "issued_at_ms", "ttl_ms", "source")


def _safe_name(controller_id: str) -> str:
    if not controller_id or "/" in controller_id or "\\" in controller_id or controller_id.startswith("."):
        raise ValueError(f"unusable controller id for a file name: {controller_id!r}")
    return controller_id


def _write_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(data, default=str), encoding="utf-8")
    os.replace(temporary, path)


class MotionInbox:
    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    # --- written by the ROS 2 runtime -------------------------------------------------

    def post(self, cmd: MotorCommand) -> None:
        data = {name: getattr(cmd, name) for name in COMMAND_FIELDS}
        _write_atomic(self.directory / f"{_safe_name(cmd.controller_id)}.json", {"kind": "velocity", **data})

    def post_stop(self, controller_id: str, reason: str) -> None:
        _write_atomic(self.directory / f"{_safe_name(controller_id)}.json",
                      {"kind": "stop", "controller_id": controller_id, "reason": reason, "at_ms": now_ms()})

    def read_status(self, controller_id: str, max_age_ms: int, now: int | None = None) -> dict | None:
        """The status the motor-controller service last wrote, or None when missing or older than max_age_ms."""
        now = now_ms() if now is None else now
        try:
            data = json.loads((self.directory / f"{_safe_name(controller_id)}.status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        written = data.get("written_at_ms")
        if not isinstance(written, int) or abs(now - written) > max_age_ms:
            return None
        return data

    # --- read by the motor-controller service -----------------------------------------

    def take(self, controller_id: str) -> MotorCommand | dict | None:
        """The newest request for this controller (a MotorCommand, or a {"kind": "stop"} dict), removed from the inbox."""
        path = self.directory / f"{_safe_name(controller_id)}.json"
        claimed = path.with_name(f".{path.name}.{uuid.uuid4().hex}.claimed")
        try:
            os.replace(path, claimed)
        except OSError:
            return None
        try:
            data = json.loads(claimed.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        finally:
            claimed.unlink(missing_ok=True)
        if not isinstance(data, dict) or data.get("controller_id") != controller_id:
            return None
        if data.get("kind") == "stop":
            return {"kind": "stop", "reason": str(data.get("reason") or "stop")}
        if data.get("kind") != "velocity":
            return None
        fields = {name: data.get(name) for name in COMMAND_FIELDS}
        if not isinstance(fields["command_id"], str) or not isinstance(fields["source"], str):
            return None
        # Numbers are passed as they came: the gateway and the manager refuse anything not finite.
        return MotorCommand(**fields)

    def write_status(self, status: ControllerStatus, now: int | None = None) -> None:
        data = asdict(status)
        data["written_at_ms"] = now_ms() if now is None else now
        _write_atomic(self.directory / f"{_safe_name(status.controller_id)}.status.json", data)
