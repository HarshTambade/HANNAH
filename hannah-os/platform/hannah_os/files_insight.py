"""File insights for one user: duplicate files and project folders. Read-only.

find_duplicates(paths)   groups of files with identical content: first by size,
                         then by a hash of the first 64 KiB, then by the SHA-256
                         of the whole file. It never deletes, moves or changes
                         anything. Removing a duplicate stays the broker's job,
                         through its preview and approval path (files.* actions),
                         so nothing is ever deleted silently.

detect_projects(home)    folders that look like projects, from their markers:
                         .git, package.json, pyproject.toml / setup.py /
                         setup.cfg, Cargo.toml, go.mod. A project's name comes
                         from its manifest when that is small and parses.

Both run as the user (never as root) and only see what that user can open.
They never follow a symbolic link to a folder, skip hidden and cache folders,
and stop at fixed limits (files, bytes hashed, depth) and say so ("truncated").
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from typing import Dict, Iterable, List, Optional, Tuple

try:  # Python 3.11+
    import tomllib as _toml
except ImportError:  # pragma: no cover - Python 3.10
    _toml = None

# A marker file or folder name -> the kind of project it shows.
PROJECT_MARKERS: Dict[str, str] = {
    ".git": "git",
    "package.json": "node",
    "pyproject.toml": "python",
    "setup.py": "python",
    "setup.cfg": "python",
    "Cargo.toml": "rust",
    "go.mod": "go",
}
# Folders never walked into: dependency trees, caches and build output.
SKIPPED_DIRS = frozenset({"node_modules", "__pycache__", "site-packages", "venv", "target", "dist", "build",
                          "Cache", "cache", "Caches", "CachedData", "GPUCache", "Code Cache", "Trash"})

MAX_FILES = 20000                  # files looked at by find_duplicates
MAX_HASH_BYTES = 2 * 1024 ** 3     # bytes read for hashing, in all
HEAD_BYTES = 64 * 1024
MAX_DEPTH = 12
MAX_PROJECTS = 500
MAX_MANIFEST_BYTES = 256 * 1024
NOTE = ("Nothing was deleted or changed. To remove a duplicate, use the file actions, which show a preview "
        "and ask for approval first.")


def _skip_dir(name: str) -> bool:
    return name.startswith(".") or name in SKIPPED_DIRS


def _walk_files(paths: Iterable[str], max_files: int, max_depth: int, skipped: List[dict]) -> Tuple[List[Tuple[str, int]], bool]:
    """(path, size) of every regular file under `paths`, no links followed, bounded."""
    found: List[Tuple[str, int]] = []
    seen = set()
    stack: List[Tuple[str, int]] = []
    for path in paths:
        stack.append((os.path.abspath(path), 0))
    stack.reverse()
    while stack:
        path, depth = stack.pop()
        try:
            info = os.lstat(path)
        except OSError as error:
            skipped.append({"path": path, "reason": error.strerror or str(error)})
            continue
        if stat.S_ISLNK(info.st_mode):
            continue
        key = (info.st_dev, info.st_ino)
        if key in seen:
            continue
        seen.add(key)
        if stat.S_ISREG(info.st_mode):
            if len(found) >= max_files:
                return found, True
            found.append((path, info.st_size))
            continue
        if not stat.S_ISDIR(info.st_mode) or depth >= max_depth:
            continue
        try:
            with os.scandir(path) as listing:
                names = sorted(entry.name for entry in listing)
        except OSError as error:
            skipped.append({"path": path, "reason": error.strerror or str(error)})
            continue
        for name in reversed(names):
            child = os.path.join(path, name)
            if _skip_dir(name):
                try:
                    if stat.S_ISDIR(os.lstat(child).st_mode):
                        continue
                except OSError:
                    continue
            stack.append((child, depth + 1))
    return found, False


def _digest(path: str, size: int, limit: Optional[int]) -> Optional[str]:
    """SHA-256 of the first `limit` bytes (all of them when None); None if it can't be read as a regular file."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            return None
        hasher = hashlib.sha256()
        remaining = size if limit is None else min(size, limit)
        while remaining > 0:
            chunk = os.read(fd, min(1024 * 1024, remaining))
            if not chunk:
                break
            hasher.update(chunk)
            remaining -= len(chunk)
        return hasher.hexdigest()
    except OSError:
        return None
    finally:
        os.close(fd)


def find_duplicates(paths: Iterable[str], min_size: int = 1, max_files: int = MAX_FILES,
                    max_hash_bytes: int = MAX_HASH_BYTES, max_depth: int = MAX_DEPTH) -> dict:
    """Groups of identical files under `paths` (files or folders). Read-only; nothing is ever deleted.

    Returns {"groups": [{"size", "sha256", "paths", "reclaimableBytes"}], "filesScanned",
    "bytesHashed", "truncated", "skipped", "note"}. Groups are largest-reclaimable first.
    """
    if isinstance(paths, str):
        paths = [paths]
    skipped: List[dict] = []
    files, truncated = _walk_files(list(paths), max_files, max_depth, skipped)
    by_size: Dict[int, List[str]] = {}
    for path, size in files:
        if size >= min_size:
            by_size.setdefault(size, []).append(path)
    budget = max_hash_bytes
    groups: List[dict] = []
    # Small sizes first: most duplicates are cheap to confirm, and the byte budget goes furthest.
    for size in sorted(by_size):
        candidates = by_size[size]
        if len(candidates) < 2:
            continue
        by_head: Dict[str, List[str]] = {}
        for path in candidates:
            cost = min(size, HEAD_BYTES)
            if budget < cost:
                truncated = True
                break
            budget -= cost
            head = _digest(path, size, HEAD_BYTES)
            if head is not None:
                by_head.setdefault(head, []).append(path)
        for same_head in by_head.values():
            if len(same_head) < 2:
                continue
            if size <= HEAD_BYTES:
                full = {_digest(same_head[0], size, None) or "": same_head}
            else:
                full = {}
                for path in same_head:
                    if budget < size:
                        truncated = True
                        break
                    budget -= size
                    whole = _digest(path, size, None)
                    if whole is not None:
                        full.setdefault(whole, []).append(path)
            for digest, members in full.items():
                if digest and len(members) >= 2:
                    members = sorted(members)
                    groups.append({"size": size, "sha256": digest, "paths": members,
                                   "reclaimableBytes": size * (len(members) - 1)})
    groups.sort(key=lambda group: (-group["reclaimableBytes"], group["paths"][0]))
    return {"groups": groups, "filesScanned": len(files), "bytesHashed": max_hash_bytes - budget,
            "truncated": truncated, "skipped": skipped[:100], "note": NOTE}


def _read_small(path: str) -> Optional[bytes]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_MANIFEST_BYTES:
            return None
        return os.read(fd, MAX_MANIFEST_BYTES)
    except OSError:
        return None
    finally:
        os.close(fd)


def _manifest_name(folder: str, markers: List[str]) -> Optional[str]:
    if "package.json" in markers:
        data = _read_small(os.path.join(folder, "package.json"))
        try:
            name = json.loads(data.decode("utf-8")).get("name") if data else None
        except (ValueError, AttributeError, UnicodeDecodeError):
            name = None
        if isinstance(name, str) and name.strip():
            return name.strip()[:200]
    for manifest, table in (("pyproject.toml", "project"), ("Cargo.toml", "package")):
        if manifest not in markers or _toml is None:
            continue
        data = _read_small(os.path.join(folder, manifest))
        try:
            name = _toml.loads(data.decode("utf-8")).get(table, {}).get("name") if data else None
        except (ValueError, AttributeError, UnicodeDecodeError):
            name = None
        if isinstance(name, str) and name.strip():
            return name.strip()[:200]
    if "go.mod" in markers:
        data = _read_small(os.path.join(folder, "go.mod"))
        match = re.search(rb"^module\s+(\S+)", data or b"", re.M)
        if match:
            return match.group(1).decode("utf-8", "replace")[:200]
    return None


def markers_in(names: Iterable[str]) -> List[str]:
    """The project markers among a folder's entry names, in a fixed order."""
    present = set(names)
    return [marker for marker in PROJECT_MARKERS if marker in present]


def detect_projects(home: str, max_depth: int = 5, limit: int = MAX_PROJECTS) -> dict:
    """Project folders under `home`, found by their markers. Read-only.

    Returns {"projects": [{"path", "name", "markers", "types"}], "truncated"}.
    Projects inside projects (a monorepo's packages) are listed too.
    """
    root = os.path.realpath(home)
    projects: List[dict] = []
    truncated = False
    stack: List[Tuple[str, int]] = [(root, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            with os.scandir(folder) as listing:
                entries = sorted(listing, key=lambda entry: entry.name)
                names = [entry.name for entry in entries]
                subdirs = [entry.name for entry in entries if entry.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        found = markers_in(names)
        if found and folder != root:
            if len(projects) >= limit:
                truncated = True
                break
            types = sorted({PROJECT_MARKERS[marker] for marker in found})
            projects.append({"path": folder, "name": _manifest_name(folder, found) or os.path.basename(folder),
                             "markers": found, "types": types})
        if depth >= max_depth:
            continue
        for name in reversed(subdirs):
            if not _skip_dir(name):
                stack.append((os.path.join(folder, name), depth + 1))
    projects.sort(key=lambda item: item["path"])
    return {"projects": projects, "truncated": truncated}
