"""Universal search for one user: apps, files, folders, projects, skills, HANNAH actions, OS memory and settings.

    from hannah_os import search
    search.query("budget")                       # everything, best first
    search.query("term", kinds=("app",), limit=5)

Every hit is a dict:

    {"id": "file:/home/ana/Documents/budget.ods", "kind": "file", "title": "budget.ods",
     "subtitle": "~/Documents", "icon": "text-x-generic", "score": 160, "path": "/home/ana/..."}

Kinds and where they come from:

    app      .desktop entries in the XDG data dirs (apps/desktop.py); NoDisplay and Hidden entries are left out
    file     the caller's own home, from the index below
    folder   the same index
    project  a folder in the index holding a project marker (files_insight.PROJECT_MARKERS)
    skill    the caller's installed HANNAH skills (skills/package.py)
    action   the broker's allowlisted actions, by title only (actions.REGISTRY); finding one never runs it
    memory   the caller's OS memory (memory.py), read only when the file already exists
    setting  the settings sections (SETTINGS_SECTIONS)

Who it searches for: the user running it, only. It refuses to run as root, refuses a
uid other than its own and a home folder that user doesn't own, so it never reads
another user's home. File hits are checked again at query time: the path must still
exist, still lie inside the home after links are resolved, and catalog.system's
caller_can_reach and os.access must say this user can reach and open it.

The file index: an SQLite file at ~/.local/share/hannah/search.sqlite (mode 0600, its
folder 0700). It holds names of files and folders under the home, never contents.
Hidden entries (".name"), dependency and cache folders are skipped, symbolic links
are never followed or indexed, and it stops at MAX_DEPTH and MAX_ENTRIES. A refresh
is incremental: a folder whose change time hasn't moved since it was listed isn't
listed again (adding, removing or renaming an entry, or changing its mode, moves it),
only walked through. query() refreshes when the last refresh is older than REFRESH_SECONDS
(refresh="auto"); refresh_index() does the same on its own, for callers such as the GNOME
Shell provider that query with refresh="never" and refresh off the request path.

Exported for the desktop bridge and the command palette: query(). The GNOME Shell
overview reads the same results through shell_search.py.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence

from . import files_insight

__all__ = ["query", "KINDS", "SETTINGS_SECTIONS", "SearchIndex", "SearchRefused", "index_path", "reachable"]

KINDS = ("app", "file", "folder", "project", "skill", "action", "memory", "setting")
KIND_ORDER = {kind: rank for rank, kind in enumerate(("app", "setting", "project", "folder", "file", "skill", "action", "memory"))}
MAX_DEPTH = 8
MAX_ENTRIES = 100_000
REFRESH_SECONDS = 120
MAX_LIMIT = 500
MAX_QUERY = 200
# Folders the index never walks into (hidden folders are skipped as well).
INDEX_SKIPPED_DIRS = frozenset({"node_modules", "__pycache__", "site-packages", "venv", "Cache", "cache", "Caches",
                                "CachedData", "GPUCache", "Code Cache", "snap"})

# The settings sections of the desktop (spec section 14). "screen" is the hannah:// screen that opens it.
SETTINGS_SECTIONS = (
    ("appearance", "Appearance", "theme wallpaper dark light"),
    ("personalization", "Personalization", "personal name greeting"),
    ("accounts", "Accounts", "users sign in login profile"),
    ("privacy", "Privacy", "data tracking permissions"),
    ("security", "Security", "firewall password encryption audit"),
    ("network", "Network", "wifi wi-fi ethernet vpn internet"),
    ("bluetooth", "Bluetooth", "pair headphones devices"),
    ("audio", "Audio", "sound volume speakers microphone"),
    ("display", "Display", "screen monitor resolution brightness"),
    ("power", "Power", "battery sleep suspend"),
    ("storage", "Storage", "disk space drives"),
    ("applications", "Applications", "apps install remove default"),
    ("ai-models", "AI Models", "model provider local llm gateway"),
    ("ai-agents", "AI Agents", "agents workforce assistants"),
    ("memory", "Memory", "remember forget retention sync"),
    ("voice", "Voice", "speech wake word tts stt"),
    ("companion-character", "Companion Character", "avatar 3d character"),
    ("device-management", "Device Management", "devices usb printers cameras"),
    ("notifications", "Notifications", "alerts do not disturb"),
    ("updates", "Updates", "upgrade version software update"),
    ("developer-options", "Developer Options", "developer tools sdk debugging"),
    ("recovery", "Recovery", "restore backup reset"),
    ("diagnostics", "Diagnostics", "logs health troubleshoot"),
)


class SearchRefused(PermissionError):
    """The search would run for someone other than the caller, or as root."""


@dataclass
class Hit:
    id: str
    kind: str
    title: str
    subtitle: str = ""
    icon: str = ""
    score: int = 0
    path: Optional[str] = None
    extra: Dict[str, object] = field(default_factory=dict)

    def to_json(self) -> dict:
        data = asdict(self)
        extra = data.pop("extra")
        if data["path"] is None:
            data.pop("path")
        data.update(extra)
        return data


# --- matching -----------------------------------------------------------------

_SPLIT = re.compile(r"[\s/_.\-]+")


def tokens(text: str) -> List[str]:
    return [word for word in (text or "").lower().split() if word][:12]


def score(words: Sequence[str], title: str, *more: str) -> int:
    """How well every word matches; 0 when any word matches nowhere."""
    title_lc = (title or "").lower()
    title_words = [part for part in _SPLIT.split(title_lc) if part]
    rest = " ".join(item.lower() for item in more if item)
    total = 0
    for word in words:
        if title_lc == word:
            total += 100
        elif title_lc.startswith(word):
            total += 60
        elif any(part.startswith(word) for part in title_words):
            total += 40
        elif word in title_lc:
            total += 20
        elif word in rest:
            total += 8
        else:
            return 0
    return total


# --- who is asking ------------------------------------------------------------

def _euid() -> int:
    return os.geteuid()


def caller(uid: Optional[int] = None) -> dict:
    """The running user as catalog.system.caller_can_reach expects it. Refuses root and any other uid."""
    own = os.getuid()
    if _euid() == 0 or own == 0:
        raise SearchRefused("Search runs as the signed-in user, never as root.")
    if uid is not None and int(uid) != own:
        raise SearchRefused("Search only looks at the data of the user it runs as.")
    return {"uid": own, "gid": os.getgid(), "groups": list(os.getgroups())}


def _home(home: Optional[str], who: dict) -> str:
    if home is None:
        try:
            import pwd
            home = pwd.getpwuid(who["uid"]).pw_dir
        except (ImportError, KeyError):
            home = os.path.expanduser("~")
    real = os.path.realpath(home)
    try:
        info = os.stat(real)
    except OSError as error:
        raise SearchRefused(f"The home folder {home} can't be opened.") from error
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != who["uid"]:
        raise SearchRefused(f"{home} isn't this user's home folder, so it isn't searched.")
    return real


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def reachable(path: str, home: str, who: dict) -> bool:
    """Whether `path` is still a file or folder of this user's home that they can open, checked now."""
    from .catalog.system import caller_can_reach
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode) or not _inside(os.path.realpath(path), home):
        return False
    if not caller_can_reach(path, who):
        return False
    return os.access(path, os.R_OK | (os.X_OK if stat.S_ISDIR(info.st_mode) else 0))


# --- the file index -----------------------------------------------------------

def index_path(home: str) -> str:
    return os.path.join(home, ".local", "share", "hannah", "search.sqlite")


class SearchIndex:
    """Names of the files and folders under one home, in a private SQLite file."""

    def __init__(self, home: str, path: Optional[str] = None, max_depth: int = MAX_DEPTH, max_entries: int = MAX_ENTRIES):
        self.home = os.path.realpath(home)
        self.path = path or index_path(self.home)
        self.max_depth = max_depth
        self.max_entries = max_entries
        folder = os.path.dirname(self.path)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        os.chmod(folder, 0o700)
        try:
            os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600))
        except FileExistsError:
            pass
        info = os.lstat(self.path)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise SearchRefused(f"{self.path} isn't a regular file of this user; the index isn't opened.")
        os.chmod(self.path, 0o600)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        with self._db:
            self._db.execute("CREATE TABLE IF NOT EXISTS entries (path TEXT PRIMARY KEY, parent TEXT NOT NULL,"
                             " name TEXT NOT NULL, name_lc TEXT NOT NULL, kind TEXT NOT NULL, is_project INTEGER NOT NULL DEFAULT 0)")
            self._db.execute("CREATE INDEX IF NOT EXISTS entries_parent ON entries (parent)")
            self._db.execute("CREATE TABLE IF NOT EXISTS dirs (path TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL,"
                             " listed_ns INTEGER NOT NULL, markers TEXT NOT NULL DEFAULT '')")
            self._db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        for suffix in ("-journal", "-wal", "-shm"):
            if os.path.exists(self.path + suffix):
                os.chmod(self.path + suffix, 0o600)

    def close(self) -> None:
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def last_refresh(self) -> float:
        row = self._db.execute("SELECT value FROM meta WHERE key = 'refreshed'").fetchone()
        return float(row[0]) if row else 0.0

    def count(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]

    def _forget_below(self, folder: str) -> None:
        pattern = folder.rstrip("/").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"
        self._db.execute("DELETE FROM entries WHERE path LIKE ? ESCAPE '\\'", (pattern,))
        self._db.execute("DELETE FROM dirs WHERE path = ? OR path LIKE ? ESCAPE '\\'", (folder, pattern))

    def refresh(self, now: Optional[float] = None) -> dict:
        """Bring the index up to date. Returns what it did: listed, unchanged, added, removed, entries, truncated."""
        now = time.time() if now is None else now
        stats = {"listed": 0, "unchanged": 0, "added": 0, "removed": 0, "entries": 0, "truncated": False}
        recent_ns = int((now - 2) * 1e9)
        stack = [(self.home, 0)]
        with self._db:
            while stack:
                folder, depth = stack.pop()
                try:
                    info = os.lstat(folder)
                except OSError:
                    info = None
                if info is None or not stat.S_ISDIR(info.st_mode):
                    self._forget_below(folder)
                    continue
                known = self._db.execute("SELECT mtime_ns FROM dirs WHERE path = ?", (folder,)).fetchone()
                children: List[tuple]
                # The folder's change time moves when an entry is added, removed or renamed, and when its mode or
                # owner changes. One changed in the last two seconds is listed again: its time may not show a
                # change made in the same clock tick as the last listing.
                changed = max(info.st_ctime_ns, info.st_mtime_ns)
                if known and known[0] == changed and changed < recent_ns and os.access(folder, os.R_OK | os.X_OK):
                    stats["unchanged"] += 1
                    children = self._db.execute("SELECT path, name, kind FROM entries WHERE parent = ?", (folder,)).fetchall()
                else:
                    try:
                        with os.scandir(folder) as listing:
                            entries = list(listing)
                    except OSError:
                        # Unreadable now: what was known below it can't be confirmed, so it goes.
                        self._forget_below(folder)
                        continue
                    stats["listed"] += 1
                    markers = files_insight.markers_in(entry.name for entry in entries)
                    children = []
                    for entry in entries:
                        name = entry.name
                        if name.startswith(".") or entry.is_symlink():
                            continue
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                            is_file = entry.is_file(follow_symlinks=False)
                        except OSError:
                            continue
                        if is_dir and name in INDEX_SKIPPED_DIRS:
                            continue
                        if is_dir or is_file:
                            children.append((os.path.join(folder, name), name, "folder" if is_dir else "file"))
                    old = {row[0]: row[1] for row in self._db.execute("SELECT path, kind FROM entries WHERE parent = ?", (folder,))}
                    new = {path: kind for path, _name, kind in children}
                    for path, kind in old.items():
                        if new.get(path) != kind:
                            self._db.execute("DELETE FROM entries WHERE path = ?", (path,))
                            self._forget_below(path)
                            stats["removed"] += 1
                    for path, name, kind in children:
                        if old.get(path) != kind:
                            self._db.execute("INSERT OR REPLACE INTO entries (path, parent, name, name_lc, kind) VALUES (?, ?, ?, ?, ?)",
                                             (path, folder, name, name.lower(), kind))
                            stats["added"] += 1
                    self._db.execute("UPDATE entries SET is_project = ? WHERE path = ?", (1 if markers else 0, folder))
                    self._db.execute("INSERT OR REPLACE INTO dirs (path, mtime_ns, listed_ns, markers) VALUES (?, ?, ?, ?)",
                                     (folder, changed, int(now * 1e9), ",".join(markers)))
                stats["entries"] += len(children)
                if stats["entries"] >= self.max_entries:
                    stats["truncated"] = True
                    break
                if depth + 1 >= self.max_depth:
                    continue
                for path, _name, kind in sorted(children, reverse=True):
                    if kind == "folder":
                        stack.append((path, depth + 1))
            self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('refreshed', ?)", (repr(now),))
            self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('stats', ?)", (json.dumps(stats),))
        return stats

    def candidates(self, words: Sequence[str], limit: int) -> List[tuple]:
        if not words:
            return []
        clause = " AND ".join("name_lc LIKE ? ESCAPE '\\'" for _ in words)
        args = ["%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for word in words]
        return self._db.execute(f"SELECT path, name, kind, is_project FROM entries WHERE {clause} LIMIT ?",
                                args + [int(limit)]).fetchall()


# --- the sources ----------------------------------------------------------------

def _pretty_folder(path: str, home: str) -> str:
    parent = os.path.dirname(path)
    return "~" + parent[len(home):] if _inside(parent, home) else parent


def _file_hits(words, kinds, home, who, limit, index_file, refresh) -> List[Hit]:
    index = SearchIndex(home, index_file)
    try:
        if refresh == "always" or (refresh == "auto" and time.time() - index.last_refresh() > REFRESH_SECONDS):
            index.refresh()
        rows = index.candidates(words, max(limit * 8, 200))
    finally:
        index.close()
    hits: List[Hit] = []
    for path, name, kind, is_project in rows:
        if kind == "folder" and is_project and "project" in kinds:
            kind = "project"
        if kind not in kinds:
            continue
        points = score(words, name, path)
        if not points or not reachable(path, home, who):
            continue
        icon = {"file": "text-x-generic", "folder": "folder", "project": "folder-documents"}[kind]
        hits.append(Hit(id=f"{kind}:{path}", kind=kind, title=name, subtitle=_pretty_folder(path, home), icon=icon,
                        score=points, path=path))
    return hits


def _app_hits(words, home, app_dirs) -> List[Hit]:
    from .apps.desktop import data_dirs, desktop_entries
    dirs = list(app_dirs) if app_dirs is not None else data_dirs(home=home)
    hits = []
    for entry in desktop_entries(dirs=dirs, owners={}, home=home):
        if entry.no_display or entry.hidden:
            continue
        points = score(words, entry.name, entry.id, " ".join(entry.categories))
        if points:
            hits.append(Hit(id=f"app:{entry.id}", kind="app", title=entry.name, subtitle="Application",
                            icon=entry.icon or "application-x-executable", score=points + 10, extra={"desktopId": entry.id}))
    return hits


def _skill_hits(words, home) -> List[Hit]:
    try:
        from .skills import package
        rows = package.installed(home)
    except Exception:  # a broken skill folder must not break search
        return []
    hits, seen = [], set()
    for row in rows:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        title = row.get("name") or row["id"]
        points = score(words, title, row["id"], row.get("description") or "")
        if points:
            hits.append(Hit(id=f"skill:{row['id']}", kind="skill", title=title,
                            subtitle=f"HANNAH skill {row.get('version', '')}".strip(), icon="hannah", score=points,
                            extra={"skillId": row["id"]}))
    return hits


def _action_hits(words) -> List[Hit]:
    from . import catalog  # noqa: F401  registers every action
    from .actions import REGISTRY
    hits = []
    for item in REGISTRY.all():
        if item.runs_as == "never":
            continue
        points = score(words, item.title, item.id, item.category)
        if points:
            hits.append(Hit(id=f"action:{item.id}", kind="action", title=item.title,
                            subtitle=f"HANNAH action ({item.risk.value})", icon="hannah", score=points,
                            extra={"actionId": item.id, "risk": item.risk.value}))
    return hits


def _memory_hits(words, path) -> List[Hit]:
    from .memory import Memory
    try:
        info = os.lstat(path)
    except OSError:
        return []   # never create someone's memory file just to search it
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        return []
    memory = Memory(path)
    try:
        rows = memory.list(workspace=None, limit=2000)
    finally:
        memory.close()
    hits = []
    for row in rows:
        points = score(words, row["text"], row["kind"], row["workspace"])
        if points:
            text = row["text"] if len(row["text"]) <= 80 else row["text"][:79] + "…"
            hits.append(Hit(id=f"memory:{row['id']}", kind="memory", title=text,
                            subtitle=f"Memory: {row['kind']} ({row['workspace']})", icon="hannah", score=points,
                            extra={"memoryId": row["id"]}))
    return hits


def _setting_hits(words) -> List[Hit]:
    hits = []
    for section_id, title, keywords_text in SETTINGS_SECTIONS:
        points = score(words, title, section_id, keywords_text)
        if points:
            hits.append(Hit(id=f"setting:{section_id}", kind="setting", title=title, subtitle="Settings",
                            icon="preferences-system", score=points + 5, extra={"section": section_id}))
    return hits


def refresh_index(home: Optional[str] = None, index_file: Optional[str] = None, max_age: float = REFRESH_SECONDS,
                  uid: Optional[int] = None) -> Optional[dict]:
    """Refresh this user's file index when it is older than max_age seconds.

    Returns refresh()'s stats, or None when the index was fresh enough. For callers that
    must answer quickly (the GNOME Shell provider): they query with refresh="never" and run
    this off the request path.
    """
    who = caller(uid)
    index = SearchIndex(_home(home, who), index_file)
    try:
        if time.time() - index.last_refresh() <= max_age:
            return None
        return index.refresh()
    finally:
        index.close()


def query(text: str, kinds: Optional[Iterable[str]] = None, limit: int = 50, uid: Optional[int] = None,
          home: Optional[str] = None, *, app_dirs: Optional[Iterable[str]] = None, index_file: Optional[str] = None,
          memory_path: Optional[str] = None, refresh: str = "auto") -> List[dict]:
    """Search everything this user may see. Best match first; at most `limit` hits.

    kinds: a subset of KINDS (all when None). uid: must be the running user's (or None).
    home: the running user's home (the passwd entry when None). refresh: "auto", "always" or "never"
    for the file index. app_dirs, index_file and memory_path move the sources (tests, development).
    """
    who = caller(uid)
    words = tokens((text or "")[:MAX_QUERY])
    if not words:
        return []
    wanted = set(KINDS if kinds is None else kinds)
    unknown = wanted - set(KINDS)
    if unknown:
        raise ValueError(f"Unknown kinds: {', '.join(sorted(unknown))}. Known: {', '.join(KINDS)}")
    if refresh not in ("auto", "always", "never"):
        raise ValueError("refresh must be auto, always or never")
    limit = max(1, min(int(limit), MAX_LIMIT))
    needs_home = wanted & {"file", "folder", "project", "skill", "memory", "app"}
    home_dir = _home(home, who) if needs_home else None
    sources: List[Callable[[], List[Hit]]] = []
    if "app" in wanted:
        sources.append(lambda: _app_hits(words, home_dir, app_dirs))
    if wanted & {"file", "folder", "project"}:
        sources.append(lambda: _file_hits(words, wanted, home_dir, who, limit, index_file, refresh))
    if "skill" in wanted:
        sources.append(lambda: _skill_hits(words, home_dir))
    if "action" in wanted:
        sources.append(lambda: _action_hits(words))
    if "memory" in wanted:
        from .memory import default_path
        # The user's own memory file: memory.py's default for the running user, or the one in the home given.
        memory_file = memory_path or (default_path() if home is None
                                      else os.path.join(home_dir, ".local", "share", "hannah", "os-memory.sqlite"))
        sources.append(lambda: _memory_hits(words, memory_file))
    if "setting" in wanted:
        sources.append(lambda: _setting_hits(words))
    hits: List[Hit] = []
    for source in sources:
        hits.extend(source())
    hits.sort(key=lambda hit: (-hit.score, KIND_ORDER.get(hit.kind, 99), hit.title.lower(), hit.id))
    return [hit.to_json() for hit in hits[:limit]]


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="python3 -m hannah_os.search", description="Search this user's apps, files and HANNAH.")
    parser.add_argument("text")
    parser.add_argument("--kind", action="append", choices=KINDS)
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)
    try:
        hits = query(args.text, kinds=args.kind, limit=args.limit)
    except SearchRefused as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(hits, indent=2))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
