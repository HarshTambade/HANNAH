"""The assistant.* methods of the Intelligence Service, on the global pause (intelligence/pause.py).

    pause(paused, reason=None)   paused=True pauses, paused=False resumes; answers status()
    status()                     {"paused": bool, "reason": ..., "since": ..., "by": ...}

The Intelligence Service calls these through its reserved-method contract
(intelligence/server.py RESERVED) and enforces the pause itself: while paused it
refuses intelligence.ask, intelligence.approve, intelligence.run_scheduled and
apps.plan. The pause is per user, in that user's state directory.
"""
from __future__ import annotations

from typing import Optional

from .intelligence import pause as _pause


def pause(paused: bool, reason: Optional[str] = None) -> dict:
    if paused:
        return _pause.pause(reason, by="app")
    return _pause.resume()


def status() -> dict:
    return _pause.status()
