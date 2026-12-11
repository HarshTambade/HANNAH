from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path


def write_json_atomic(path: str | Path, data: dict) -> None:
    """Write, flush to disk, then rename over the old file: a power cut leaves the old file or the new one, never half of one."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    temporary = p.with_name(f".{p.name}.tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(data, indent=2))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, p)


@dataclass
class UpdateState:
    current_slot: str = "a"  # a/b
    current_version: str = "0.1.0"
    pending_slot: str | None = None
    pending_version: str | None = None
    last_good_slot: str = "a"
    last_good_version: str = "0.1.0"
    status: str = "idle"  # idle, staged, verifying, healthy, rolled_back, failed
    staged_boot_id: str | None = None  # the boot during which the pending update was staged

    @staticmethod
    def load(path: str | Path) -> "UpdateState":
        p = Path(path)
        if not p.exists():
            return UpdateState()
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("update state must be a JSON object")
        # A field a newer or older version wrote is ignored rather than making the state unreadable.
        known = {item.name for item in fields(UpdateState)}
        return UpdateState(**{key: value for key, value in data.items() if key in known})

    def save(self, path: str | Path) -> None:
        write_json_atomic(path, asdict(self))

    def stage(self, version: str) -> None:
        self.pending_slot = "b" if self.current_slot == "a" else "a"
        self.pending_version = version
        self.status = "staged"

    def mark_verifying(self) -> None:
        if not self.pending_version:
            raise RuntimeError("no pending update")
        self.status = "verifying"

    def mark_healthy(self) -> None:
        if not self.pending_slot or not self.pending_version:
            raise RuntimeError("no pending update")
        self.last_good_slot = self.current_slot
        self.last_good_version = self.current_version
        self.current_slot = self.pending_slot
        self.current_version = self.pending_version
        self.pending_slot = None
        self.pending_version = None
        self.staged_boot_id = None
        self.status = "healthy"

    def rollback(self) -> None:
        # If a pending update failed before promotion, keep current healthy slot.
        # If already promoted and unhealthy, revert to last known good.
        if self.status in {"staged", "verifying", "failed"} and self.pending_version:
            self.pending_slot = None
            self.pending_version = None
            self.staged_boot_id = None
            self.status = "rolled_back"
            return
        self.current_slot = self.last_good_slot
        self.current_version = self.last_good_version
        self.pending_slot = None
        self.pending_version = None
        self.staged_boot_id = None
        self.status = "rolled_back"
