"""The context.* methods of the Intelligence Service, on active-app sharing (intelligence/context.py).

    status(uid=None)                        whether sharing is on and what it shares
    set(enabled, sources=None, uid=None)    turn sharing on or off

There is one source today: the focused app and its window title, read from the
HANNAH GNOME Shell extension and only while sharing is on. `sources`, when
given, may only name that source ("app" or "window"); anything else is refused
rather than silently ignored. The service runs as its user, so a uid other than
the running user's is refused.
"""
from __future__ import annotations

import os
from typing import Iterable, Optional

from .intelligence import context as _context

SOURCES = ("app", "window")
SHARES = ["the focused app's id", "the focused window's title"]


def _own(uid: Optional[int]) -> None:
    if uid is not None and uid != os.getuid():
        raise PermissionError("Context belongs to the user running this service.")


def status(uid: Optional[int] = None) -> dict:
    _own(uid)
    return {"enabled": _context.sharing_enabled(), "sources": list(SOURCES), "shares": SHARES,
            "how": "Turn it on or off here or in the HANNAH menu on the top bar; the bar shows an indicator while it's on."}


def set(enabled: bool, sources: Optional[Iterable[str]] = None, uid: Optional[int] = None) -> dict:  # noqa: A001 - the RPC name
    _own(uid)
    unknown = sorted({str(source) for source in (sources or [])} - {*SOURCES})
    if unknown:
        raise ValueError(f"HANNAH can only share the active app and window today, not: {', '.join(unknown)}.")
    _context.set_sharing(bool(enabled))
    return status(uid)
