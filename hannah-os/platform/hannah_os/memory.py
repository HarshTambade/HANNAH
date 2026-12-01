"""OS memory: what HANNAH remembers for one user, on their own disk.

One SQLite file per user at ~/.local/share/hannah/os-memory.sqlite (mode
0600, directory 0700), so the uid scope is the file's location. Inside it,
every memory belongs to a workspace and has a kind:

    preference   "I prefer dark mode", "use the Python dev environment"
    project      a project folder or what someone is working on
    application  an app they use or installed
    device       a device they connected
    workflow     a sequence they repeat
    activity     what the Intelligence Service did (request and outcome)
    agent        what an agent learned
    system       facts about this computer

Secrets are never stored: text that looks like an API key, a password
assignment or a private key block is refused with SecretRejected. Old
memories are purged per kind (retention); by default activity is kept for 30
days and the rest until forgotten.

The path can be moved with HANNAH_OS_MEMORY_DB (tests, development).

Each memory also has a random uid, and forgotten uids are kept (table
"forgotten"), so a copy elsewhere can be merged without bringing a forgotten
memory back. Where copies may go is the storage setting: local (default),
private, cloud or hybrid; see memory_sync.py.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import uuid
from typing import Dict, List, Optional

KINDS = ("preference", "project", "application", "device", "workflow", "activity", "agent", "system")
DEFAULT_RETENTION_DAYS: Dict[str, Optional[int]] = {"activity": 30}
MAX_TEXT = 4000

# Each pattern is something that is a credential, not a description of one.
SECRET_PATTERNS = [
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("a password", re.compile(r"(?i)\b(pass(word|wd)?|pwd|passphrase)\s*[:=]\s*\S+")),
    ("a secret or token assignment", re.compile(r"(?i)\b(api[_-]?key|secret|token|access[_-]?key|client[_-]?secret)\s*[:=]\s*\S{6,}")),
    ("an OpenAI-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("an Anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}")),
    ("an AWS access key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a GitHub token", re.compile(r"\b(ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}")),
    ("a Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("a bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{20,}=*")),
    ("a JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("a URL with a password", re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")),
]


class SecretRejected(ValueError):
    """The text looks like it contains a credential, so it isn't stored."""


def find_secret(text: str) -> Optional[str]:
    """What kind of secret the text seems to contain, or None."""
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text or ""):
            return label
    return None


def default_path() -> str:
    override = os.environ.get("HANNAH_OS_MEMORY_DB")
    if override:
        return override
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(data_home, "hannah", "os-memory.sqlite")


_WORD = re.compile(r"[a-z0-9][a-z0-9._+-]{1,}")
_STOP = frozenset("the a an and or to of in on for my me is it this that with be can you i what which how do does please".split())


def keywords(text: str) -> set:
    return {word for word in _WORD.findall((text or "").lower()) if word not in _STOP}


class Memory:
    def __init__(self, path: Optional[str] = None):
        self.path = path or default_path()
        self._lock = threading.Lock()
        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, mode=0o700, exist_ok=True)
        if not os.path.exists(self.path):
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
        os.chmod(self.path, 0o600)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS memories ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT, workspace TEXT NOT NULL, kind TEXT NOT NULL,"
                " text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'user', created REAL NOT NULL, meta TEXT NOT NULL DEFAULT '{}')")
            self._db.execute("CREATE INDEX IF NOT EXISTS memories_scope ON memories (workspace, kind, created)")
            # A random id per memory, so copies on other devices (memory_sync.py) can be matched, and a record of
            # what was forgotten, so a sync never brings a forgotten memory back.
            columns = {row[1] for row in self._db.execute("PRAGMA table_info(memories)")}
            if "uid" not in columns:
                self._db.execute("ALTER TABLE memories ADD COLUMN uid TEXT")
            self._db.execute("UPDATE memories SET uid = lower(hex(randomblob(16))) WHERE uid IS NULL")
            self._db.execute("CREATE UNIQUE INDEX IF NOT EXISTS memories_uid ON memories (uid)")
            self._db.execute("CREATE TABLE IF NOT EXISTS forgotten (uid TEXT PRIMARY KEY, deleted REAL NOT NULL)")
        # SQLite may add -wal/-journal files next to the database; keep them private too.
        for suffix in ("-journal", "-wal", "-shm"):
            if os.path.exists(self.path + suffix):
                os.chmod(self.path + suffix, 0o600)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @staticmethod
    def _row(row: sqlite3.Row) -> dict:
        return {"id": row["id"], "uid": row["uid"], "workspace": row["workspace"], "kind": row["kind"], "text": row["text"],
                "source": row["source"], "created": row["created"], "meta": json.loads(row["meta"] or "{}")}

    def remember(self, text: str, kind: str, workspace: str = "default", source: str = "user", meta: Optional[dict] = None,
                 created: Optional[float] = None, uid: Optional[str] = None) -> dict:
        if uid is not None and not re.fullmatch(r"[0-9a-f]{32}", uid):
            raise ValueError("uid must be 32 lower-case hex digits.")
        text = (text or "").strip()
        if not text:
            raise ValueError("There's nothing to remember.")
        if len(text) > MAX_TEXT:
            raise ValueError(f"A memory can be at most {MAX_TEXT} characters.")
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", workspace or ""):
            raise ValueError("workspace must be 1-64 letters, digits, dots, dashes or underscores")
        meta_text = json.dumps(meta or {}, sort_keys=True)
        found = find_secret(text) or find_secret(meta_text)
        if found:
            raise SecretRejected(f"This looks like it contains {found}, so it wasn't stored. HANNAH never keeps secrets in memory.")
        with self._lock, self._db:
            cursor = self._db.execute("INSERT INTO memories (workspace, kind, text, source, created, meta, uid) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                      (workspace, kind, text, source, created if created is not None else time.time(), meta_text,
                                       uid or uuid.uuid4().hex))
            row = self._db.execute("SELECT * FROM memories WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return self._row(row)

    def list(self, workspace: Optional[str] = "default", kind: Optional[str] = None, limit: int = 200) -> List[dict]:
        query, args = "SELECT * FROM memories WHERE 1=1", []
        if workspace is not None:
            query += " AND workspace = ?"; args.append(workspace)
        if kind is not None:
            query += " AND kind = ?"; args.append(kind)
        query += " ORDER BY created DESC, id DESC LIMIT ?"; args.append(int(limit))
        with self._lock:
            return [self._row(row) for row in self._db.execute(query, args)]

    def forget(self, memory_id: int) -> bool:
        with self._lock, self._db:
            row = self._db.execute("SELECT uid FROM memories WHERE id = ?", (int(memory_id),)).fetchone()
            if row is None:
                return False
            self._db.execute("DELETE FROM memories WHERE id = ?", (int(memory_id),))
            self._db.execute("INSERT OR REPLACE INTO forgotten (uid, deleted) VALUES (?, ?)", (row["uid"], time.time()))
            return True

    # --- for memory_sync.py ---------------------------------------------------

    def sync_state(self) -> dict:
        """Every memory (with its uid) and every forgotten uid."""
        with self._lock:
            rows = [self._row(row) for row in self._db.execute("SELECT * FROM memories ORDER BY id")]
            forgotten = {row["uid"]: row["deleted"] for row in self._db.execute("SELECT uid, deleted FROM forgotten")}
        return {"memories": rows, "forgotten": forgotten}

    def apply_remote(self, memories: List[dict], forgotten: Dict[str, float]) -> Dict[str, int]:
        """Merge another device's copy: add what's new here, forget what was forgotten there.

        A memory forgotten here is never added back, and every added memory is
        checked for secrets again (one that fails is skipped).
        """
        added = removed = skipped = 0
        with self._lock:
            known = {row["uid"] for row in self._db.execute("SELECT uid FROM memories")}
            gone = {row["uid"] for row in self._db.execute("SELECT uid FROM forgotten")}
        for uid, when in forgotten.items():
            if not isinstance(uid, str) or not re.fullmatch(r"[0-9a-f]{32}", uid):
                continue
            with self._lock, self._db:
                removed += self._db.execute("DELETE FROM memories WHERE uid = ?", (uid,)).rowcount
                self._db.execute("INSERT OR IGNORE INTO forgotten (uid, deleted) VALUES (?, ?)",
                                 (uid, float(when) if isinstance(when, (int, float)) else time.time()))
            gone.add(uid)
        for item in memories:
            uid = item.get("uid") if isinstance(item, dict) else None
            if not isinstance(uid, str) or uid in known or uid in gone:
                continue
            try:
                created = item.get("created")
                self.remember(item.get("text") or "", item.get("kind") or "", item.get("workspace") or "default",
                              source="sync", meta=item.get("meta") if isinstance(item.get("meta"), dict) else None,
                              created=float(created) if isinstance(created, (int, float)) else None, uid=uid)
                known.add(uid)
                added += 1
            except (ValueError, sqlite3.Error):
                skipped += 1
        return {"added": added, "removed": removed, "skipped": skipped}

    def backup_to(self, path: str) -> None:
        """A consistent copy of the whole database at `path` (mode 0600)."""
        if not os.path.exists(path):
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
        os.chmod(path, 0o600)
        target = sqlite3.connect(path)
        try:
            with self._lock:
                self._db.backup(target)
        finally:
            target.close()

    def export(self) -> dict:
        with self._lock:
            rows = [self._row(row) for row in self._db.execute("SELECT * FROM memories ORDER BY id")]
        return {"version": 1, "exported": time.time(), "path": self.path, "memories": rows}

    def apply_retention(self, days: Optional[Dict[str, Optional[int]]] = None, now: Optional[float] = None) -> Dict[str, int]:
        """Delete memories older than the number of days set for their kind. None means keep."""
        policy = dict(DEFAULT_RETENTION_DAYS)
        policy.update(days or {})
        now = time.time() if now is None else now
        removed: Dict[str, int] = {}
        with self._lock, self._db:
            for kind, keep_days in policy.items():
                if kind not in KINDS or keep_days is None:
                    continue
                cutoff = now - float(keep_days) * 86400
                self._db.execute("INSERT OR IGNORE INTO forgotten (uid, deleted) SELECT uid, ? FROM memories"
                                 " WHERE kind = ? AND created < ?", (now, kind, cutoff))
                count = self._db.execute("DELETE FROM memories WHERE kind = ? AND created < ?", (kind, cutoff)).rowcount
                if count:
                    removed[kind] = count
        return removed

    def relevant(self, text: str, workspace: str = "default", limit: int = 5, kinds: Optional[tuple] = None) -> List[dict]:
        """Memories sharing the most keywords with the text (ties go to the newest)."""
        wanted = keywords(text)
        if not wanted:
            return []
        scored = []
        for item in self.list(workspace, limit=2000):
            if kinds and item["kind"] not in kinds:
                continue
            overlap = len(wanted & keywords(item["text"]))
            if overlap:
                scored.append((overlap, item["created"], item))
        scored.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
        return [item for _, _, item in scored[:limit]]
