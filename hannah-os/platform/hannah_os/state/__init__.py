"""Readers and parsers for the system's state.

Every function here is pure in the sense that matters for testing: it takes a
root directory (default "/") or the text a tool printed, and returns plain
data. Nothing here runs a command; the catalog's actions run the tools (through
the broker's executor) and hand their output to these parsers.

Anything that can't be measured is None, with the reason next to it, never a
guess.
"""
from __future__ import annotations

import os
from typing import Optional


def under(root: str, path: str) -> str:
    """`path` (absolute, as on the real system) inside `root`."""
    if root in ("", "/"):
        return path
    return os.path.join(root, path.lstrip("/"))


def read_text(path: str, limit: int = 1 << 20) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read(limit)
    except OSError:
        return None


def read_line(path: str) -> Optional[str]:
    text = read_text(path, 4096)
    return None if text is None else text.strip()


def read_int(path: str) -> Optional[int]:
    text = read_line(path)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def listdir(path: str) -> list:
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def link_name(path: str) -> Optional[str]:
    """The last component of a symlink's target (sysfs `driver`, `subsystem` links)."""
    try:
        return os.path.basename(os.readlink(path))
    except OSError:
        return None
