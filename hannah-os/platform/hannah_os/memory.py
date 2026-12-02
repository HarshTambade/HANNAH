"""OS memory: what HANNAH remembers for one user, on their own disk.

One SQLite file per user at ~/.local/share/hannah/os-memory.sqlite (mode
0600, directory 0700), so the uid scope is the file's location. Inside it,
every memory belongs to a workspace and has a kind:

    preference   "I prefer dark mode", "use the Python dev environment"
    personal     things about the person they asked HANNAH to keep ("my
                 sister is called Asha"); never credentials
    project      a project folder or what someone is working on
    conversation a summary of a conversation (never the transcript)
    task         something to do or in progress ("draft the grant report")
    knowledge    a fact or reference they want kept
    application  an app they use or installed
    device       a device they connected
    workflow     a sequence they repeat
    activity     what the Intelligence Service did (request and outcome)
    agent        what an agent learned
    system       facts about this computer

Secrets are never stored: text that looks like an API key, a password
assignment or a private key block is refused with SecretRejected, when a
memory is added and when it is corrected (update). Credentials belong in the
OS keyring (vault.py), never here.

Each kind can be turned off (set_kind_enabled, kept in the database): a
disabled kind is refused by remember() with KindDisabled and left out of
relevant(), so nothing of that kind is collected or used as context; what is
already stored stays visible until it is forgotten. Old memories are purged
per kind (apply_retention): by default activity is kept for 30 days and the
rest until forgotten; the configuration's `retention` section changes that,
and a per-kind setting made with set_retention (kept in the database) wins
over both. kinds() reports each kind's count, whether it is on and its
retention.

The path can be moved with HANNAH_OS_MEMORY_DB (tests, development).

Each memory also has a random uid, and forgotten uids are kept (table
"forgotten"), so a copy elsewhere can be merged without bringing a forgotten
memory back. A corrected memory keeps its uid and gets a newer `updated`
time, so the newest correction wins when copies are merged. Where copies may go is the storage setting: local (default),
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

KINDS = ("preference", "personal", "project", "conversation", "task", "application", "device", "workflow", "activity",
         "agent", "knowledge", "system")
KIND_LABELS = {
    "preference": "Preferences", "personal": "Personal", "project": "Projects", "conversation": "Conversation summaries",
    "task": "Tasks", "application": "Apps", "device": "Devices", "workflow": "Workflows", "activity": "Activity",
    "agent": "Agents", "knowledge": "Knowledge", "system": "This computer",
}
DEFAULT_RETENTION_DAYS: Dict[str, Optional[float]] = {"activity": 30}
MAX_RETENTION_DAYS = 36500
MAX_TEXT = 4000
# How far ahead of this clock another device's timestamps may be before apply_remote stops trusting them.
MAX_CLOCK_SKEW = 86400.0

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


class KindDisabled(ValueError):
    """The person turned this kind of memory off, so it isn't stored."""


def check_retention(days) -> Optional[float]:
    """A retention value: None (keep until forgotten) or a positive number of days."""
    if days is None:
        return None
    if isinstance(days, bool) or not isinstance(days, (int, float)) or not 0 < days <= MAX_RETENTION_DAYS:
        raise ValueError(f"Retention must be a number of days from 1 to {MAX_RETENTION_DAYS}, or none to keep until forgotten.")
    return float(days)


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
            # When a memory was last corrected (NULL: never), so the newest correction wins in a sync.
            if "updated" not in columns:
                self._db.execute("ALTER TABLE memories ADD COLUMN updated REAL")
            # Per-kind settings the person made: on/off, and retention (retention_set 0: use the default).
            self._db.execute("CREATE TABLE IF NOT EXISTS kind_settings (kind TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1,"
                             " retention_days REAL, retention_set INTEGER NOT NULL DEFAULT 0)")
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
                "source": row["source"], "created": row["created"],
                "updated": row["updated"] if row["updated"] is not None else row["created"],
                "meta": json.loads(row["meta"] or "{}")}

    @staticmethod
    def _check_text(text: str) -> str:
        text = (text or "").strip()
        if not text:
            raise ValueError("There's nothing to remember.")
        if len(text) > MAX_TEXT:
            raise ValueError(f"A memory can be at most {MAX_TEXT} characters.")
        return text

    @staticmethod
    def _refuse_secret(*texts: str) -> None:
        for text in texts:
            found = find_secret(text)
            if found:
                raise SecretRejected(f"This looks like it contains {found}, so it wasn't stored. HANNAH never keeps secrets in memory.")

    # --- per-kind settings --------------------------------------------------

    def _settings(self) -> Dict[str, sqlite3.Row]:
        return {row["kind"]: row for row in self._db.execute("SELECT * FROM kind_settings")}

    def disabled_kinds(self) -> set:
        with self._lock:
            return {kind for kind, row in self._settings().items() if not row["enabled"]}

    def kind_enabled(self, kind: str) -> bool:
        return kind not in self.disabled_kinds()

    def set_kind_enabled(self, kind: str, enabled: bool) -> dict:
        """Turn a kind of memory on or off (kept in the database). Off: remember() refuses it and relevant() skips it."""
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be true or false.")
        with self._lock, self._db:
            self._db.execute("INSERT INTO kind_settings (kind, enabled) VALUES (?, ?)"
                             " ON CONFLICT(kind) DO UPDATE SET enabled = excluded.enabled", (kind, int(enabled)))
        return self._kind(kind)

    def set_retention(self, kind: str, days: Optional[float], default: bool = False) -> dict:
        """How long a kind is kept: a number of days, or None to keep until forgotten. default=True goes back to the default."""
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        value = None if default else check_retention(days)
        with self._lock, self._db:
            self._db.execute("INSERT INTO kind_settings (kind, retention_days, retention_set) VALUES (?, ?, ?)"
                             " ON CONFLICT(kind) DO UPDATE SET retention_days = excluded.retention_days,"
                             " retention_set = excluded.retention_set", (kind, value, 0 if default else 1))
        return self._kind(kind)

    def retention_policy(self, days: Optional[Dict[str, Optional[float]]] = None) -> Dict[str, Optional[float]]:
        """Days to keep each kind (None: until forgotten): the defaults, then `days` (the configuration), then the person's settings."""
        policy: Dict[str, Optional[float]] = {kind: None for kind in KINDS}
        policy.update({k: v for k, v in DEFAULT_RETENTION_DAYS.items() if k in KINDS})
        for kind, value in (days or {}).items():
            if kind in KINDS:
                try:
                    policy[kind] = check_retention(value)
                except ValueError:
                    continue  # a bad configuration value keeps the default rather than deleting anything
        with self._lock:
            for kind, row in self._settings().items():
                if kind in KINDS and row["retention_set"]:
                    policy[kind] = row["retention_days"]
        return policy

    def _kind(self, kind: str, days: Optional[Dict[str, Optional[float]]] = None) -> dict:
        return next(item for item in self.kinds(days) if item["kind"] == kind)

    def kinds(self, days: Optional[Dict[str, Optional[float]]] = None, workspace: Optional[str] = None) -> List[dict]:
        """Every kind with its label, how many memories it has, whether it is on, and its retention in days (None: until forgotten).

        `days` is the configuration's retention section, so the answer is what apply_retention will do.
        """
        policy = self.retention_policy(days)
        query, args = "SELECT kind, COUNT(*) AS n FROM memories", []
        if workspace is not None:
            query += " WHERE workspace = ?"
            args.append(workspace)
        with self._lock:
            counts = {row["kind"]: row["n"] for row in self._db.execute(query + " GROUP BY kind", args)}
            settings = self._settings()
        out = []
        for kind in KINDS:
            row = settings.get(kind)
            if row is not None and row["retention_set"]:
                source = "user"
            elif kind in (days or {}):
                source = "config"
            else:
                source = "default"
            out.append({"kind": kind, "label": KIND_LABELS[kind], "count": counts.get(kind, 0),
                        "enabled": bool(row["enabled"]) if row is not None else True,
                        "retentionDays": policy[kind], "retentionSource": source})
        return out

    def workspaces(self) -> List[dict]:
        """The workspaces (project scopes) that hold memories, with how many each has."""
        with self._lock:
            return [{"workspace": row["workspace"], "count": row["n"]} for row in
                    self._db.execute("SELECT workspace, COUNT(*) AS n FROM memories GROUP BY workspace ORDER BY workspace")]

    def remember(self, text: str, kind: str, workspace: str = "default", source: str = "user", meta: Optional[dict] = None,
                 created: Optional[float] = None, uid: Optional[str] = None, updated: Optional[float] = None) -> dict:
        if uid is not None and not re.fullmatch(r"[0-9a-f]{32}", uid):
            raise ValueError("uid must be 32 lower-case hex digits.")
        text = self._check_text(text)
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", workspace or ""):
            raise ValueError("workspace must be 1-64 letters, digits, dots, dashes or underscores")
        meta_text = json.dumps(meta or {}, sort_keys=True)
        self._refuse_secret(text, meta_text)
        with self._lock, self._db:
            setting = self._db.execute("SELECT enabled FROM kind_settings WHERE kind = ?", (kind,)).fetchone()
            if setting is not None and not setting["enabled"]:
                raise KindDisabled(f"{KIND_LABELS[kind]} memories are turned off, so this wasn't stored.")
            cursor = self._db.execute("INSERT INTO memories (workspace, kind, text, source, created, meta, uid, updated)"
                                      " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                      (workspace, kind, text, source, created if created is not None else time.time(), meta_text,
                                       uid or uuid.uuid4().hex, updated))
            row = self._db.execute("SELECT * FROM memories WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return self._row(row)

    def update(self, memory_id: int, text: str) -> Optional[dict]:
        """Correct a memory's text. It keeps its id, uid, kind and created time; `updated` becomes now.

        The new text is checked for secrets exactly like a new memory. None when there is no such memory.
        """
        text = self._check_text(text)
        self._refuse_secret(text)
        with self._lock, self._db:
            row = self._db.execute("SELECT * FROM memories WHERE id = ?", (int(memory_id),)).fetchone()
            if row is None:
                return None
            previous = row["updated"] if row["updated"] is not None else row["created"]
            now = max(time.time(), float(previous) + 0.001)   # always newer, so a sync takes the correction
            self._db.execute("UPDATE memories SET text = ?, updated = ? WHERE id = ?", (text, now, int(memory_id)))
            row = self._db.execute("SELECT * FROM memories WHERE id = ?", (int(memory_id),)).fetchone()
        return self._row(row)

    def list(self, workspace: Optional[str] = "default", kind: Optional[str] = None, limit: int = 200,
             search: Optional[str] = None) -> List[dict]:
        """Newest first. `search` is a plain substring (LIKE wildcards escaped); server.py's memory.list RPC
        doesn't pass it through yet, so only in-process callers can use it."""
        query, args = "SELECT * FROM memories WHERE 1=1", []
        if workspace is not None:
            query += " AND workspace = ?"; args.append(workspace)
        if kind is not None:
            query += " AND kind = ?"; args.append(kind)
        if search:
            escaped = str(search)[:200].replace("!", "!!").replace("%", "!%").replace("_", "!_")
            query += " AND text LIKE ? ESCAPE '!'"; args.append(f"%{escaped}%")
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

    def apply_remote(self, memories: List[dict], forgotten: Dict[str, float], now: Optional[float] = None) -> Dict[str, int]:
        """Merge another device's copy: add what's new here, forget what was forgotten there, take newer corrections.

        A memory forgotten here (or there) is never added back or corrected back
        into existence, and every added or corrected memory is checked for
        secrets again (one that fails is skipped). A memory of a kind turned off
        here is skipped too.

        A remote time more than MAX_CLOCK_SKEW seconds ahead of this clock is
        not trusted: a correction stamped that far in the future is skipped
        (otherwise it would beat every later correction made here), and a new
        memory stamped in the future is stored as made now.
        """
        added = removed = skipped = updated = 0
        latest = (time.time() if now is None else now) + MAX_CLOCK_SKEW
        with self._lock:
            known = {row["uid"]: (row["updated"] if row["updated"] is not None else row["created"])
                     for row in self._db.execute("SELECT uid, created, updated FROM memories")}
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
            if not isinstance(uid, str) or uid in gone:
                continue
            created = item.get("created")
            created = float(created) if isinstance(created, (int, float)) and not isinstance(created, bool) else None
            changed = item.get("updated")
            changed = float(changed) if isinstance(changed, (int, float)) and not isinstance(changed, bool) else None
            if uid in known:
                if changed is not None and changed > latest:
                    skipped += 1
                    continue
                # A correction made on the other device after this copy's last change wins (the uid stays the same).
                if changed is None or changed <= float(known[uid] or 0):
                    continue
                try:
                    text = self._check_text(item.get("text") or "")
                    self._refuse_secret(text)
                except ValueError:
                    skipped += 1
                    continue
                with self._lock, self._db:
                    count = self._db.execute("UPDATE memories SET text = ?, updated = ? WHERE uid = ?", (text, changed, uid)).rowcount
                if count:
                    known[uid] = changed
                    updated += 1
                continue
            if created is not None and created > latest:
                created = None
            if changed is not None and changed > latest:
                changed = None
            try:
                # `updated` is only kept when it differs from created (a correction), as a local memory would have it.
                self.remember(item.get("text") or "", item.get("kind") or "", item.get("workspace") or "default",
                              source="sync", meta=item.get("meta") if isinstance(item.get("meta"), dict) else None,
                              created=created, uid=uid, updated=changed if changed is not None and changed != created else None)
                known[uid] = changed or created
                added += 1
            except (ValueError, sqlite3.Error):
                skipped += 1
        return {"added": added, "removed": removed, "skipped": skipped, "updated": updated}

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
        return {"version": 1, "exported": time.time(), "path": self.path, "memories": rows, "kinds": self.kinds()}

    def apply_retention(self, days: Optional[Dict[str, Optional[float]]] = None, now: Optional[float] = None) -> Dict[str, int]:
        """Delete memories older than the number of days kept for their kind (retention_policy). None means keep.

        `days` is the configuration's retention section; a per-kind setting made with set_retention wins over it.
        """
        policy = self.retention_policy(days)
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
        """Memories sharing the most keywords with the text (ties go to the newest); never of a kind that is turned off."""
        wanted = keywords(text)
        if not wanted:
            return []
        disabled = self.disabled_kinds()
        scored = []
        for item in self.list(workspace, limit=2000):
            if (kinds and item["kind"] not in kinds) or item["kind"] in disabled:
                continue
            overlap = len(wanted & keywords(item["text"]))
            if overlap:
                scored.append((overlap, item["created"], item))
        scored.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
        return [item for _, _, item in scored[:limit]]
