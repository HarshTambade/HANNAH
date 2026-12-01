"""Every action HANNAH OS can run, registered in actions.REGISTRY on import.

Importing this package imports each catalog module that exists. Some modules
are written separately (apps, skills, updates, recovery, devenv); a module that
isn't present is skipped, but one that is present and fails to import is an
error, so a broken catalog never silently shrinks the allowlist.
"""
from __future__ import annotations

import importlib
import importlib.util
from typing import List

MODULES = ("system", "processes", "services", "network", "bluetooth", "audio", "power", "users", "files", "devices",
           "robot", "apps", "skills", "updates", "recovery", "devenv", "display", "sessions", "security", "containers")
MODULES += ("timers",)  # scheduled requests (intelligence/schedule.py)

LOADED: List[str] = []
for _name in MODULES:
    if importlib.util.find_spec(f"{__name__}.{_name}") is None:
        continue
    importlib.import_module(f"{__name__}.{_name}")
    LOADED.append(_name)
