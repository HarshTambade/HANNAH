from __future__ import annotations

import json
import os
import signal
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..common import AuditLog, ServiceState, now_ms
from .health import ServiceHealthManager


@dataclass
class ServiceRuntime:
    name: str
    health: ServiceHealthManager
    audit: AuditLog
    status_path: Path
    tick: Callable[[], None]
    interval_s: float = 1.0
    # Extra sections for the status file (for example the motor controller's maintenance window).
    extra: Callable[[], dict] | None = None

    def run_forever(self, max_ticks: int | None = None) -> None:
        running = True

        def _stop(_sig: int, _frame: object) -> None:
            nonlocal running
            running = False

        old_int = signal.getsignal(signal.SIGINT)
        old_term = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)
        try:
            self.health.set_state(self.name, ServiceState.STARTING, "starting")
            self._write_status()
            self.health.set_state(self.name, ServiceState.READY, "running")
            ticks = 0
            while running:
                self.tick()
                self._write_status()
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    break
                time.sleep(self.interval_s)
        finally:
            self.health.set_state(self.name, ServiceState.STOPPED, "stopped")
            self._write_status()
            signal.signal(signal.SIGINT, old_int)
            signal.signal(signal.SIGTERM, old_term)

    def _write_status(self) -> None:
        self.status_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "service": self.name,
            "written_at_ms": now_ms(),
            "health": self.health.snapshot(),
            "audit_tail": [e.to_dict() for e in self.audit.list()[-20:]],
        }
        if self.extra is not None:
            try:
                payload.update({key: value for key, value in (self.extra() or {}).items() if key not in payload})
            except Exception as error:  # noqa: BLE001 - a report section must never stop the service
                payload["extra_error"] = type(error).__name__
        # Other processes read this file every tick (the READY gate, the edge resource manager):
        # written beside it and renamed, so a reader never sees a half-written file.
        temporary = self.status_path.with_name(f".{self.status_path.name}.tmp")
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(temporary, self.status_path)
