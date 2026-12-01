"""An append-only, hash-chained audit log (JSON lines).

Each record carries the hash of the one before it, so removing or editing a
record breaks the chain at that point and verify() says where. The file is
created 0600 and every append is flushed and fsynced before the call returns.
This detects tampering after the fact; it doesn't stop root from rewriting the
whole file, which is why the broker also sends each record to the journal.

A torn last line (power lost in the middle of an append) is recovered when the
log is opened for writing: the torn bytes are moved to
<path>.torn-<unix time> (0600, fsynced), the log is cut back to the end of the
last complete record, and an "audit.recovered" record (the fragment's size,
SHA-256 and quarantine file name) is appended, so the event is in the chain.
Only the last line is treated this way. An unreadable line anywhere else is
corruption or tampering: it is left exactly where it is, appends carry on from
the last readable record, and verify() reports it every time it is asked.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from typing import Iterator, List, Optional, Tuple

GENESIS = "0" * 64


def _digest(record: dict) -> str:
    body = {key: value for key, value in record.items() if key != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _parse(line: bytes) -> Optional[dict]:
    """The record on this line, or None when it isn't one."""
    try:
        record = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return record if isinstance(record, dict) and isinstance(record.get("seq"), int) and isinstance(record.get("hash"), str) else None


def _fsync_dir(path: str) -> None:
    try:
        fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class AuditLog:
    def __init__(self, path: str, recover: bool = True):
        """recover=False opens the log read-only (a reader must never cut a line the broker is still writing)."""
        self.path = path
        self._lock = threading.Lock()
        self.recovered: Optional[dict] = None   # the audit.recovered record, when opening repaired a torn tail
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        torn = self._find_torn_tail() if recover else None
        self._seq, self._prev = self._tail()
        if torn is not None:
            self.recovered = self._recover(*torn)

    # ---- recovering a torn last line ---------------------------------------

    def _find_torn_tail(self) -> Optional[Tuple[int, bytes]]:
        """(offset where the torn last line starts, its bytes), or None when the log ends cleanly."""
        try:
            with open(self.path, "rb") as handle:
                data = handle.read()
        except FileNotFoundError:
            return None
        if not data:
            return None
        if data.endswith(b"\n"):
            start = data.rfind(b"\n", 0, len(data) - 1) + 1
            line = data[start:-1]
            if not line.strip() or _parse(line) is not None:
                return None
            return start, data[start:]
        start = data.rfind(b"\n") + 1
        return start, data[start:]

    def _quarantine_path(self) -> str:
        stamp = int(time.time())
        candidate, n = f"{self.path}.torn-{stamp}", 1
        while os.path.exists(candidate):
            candidate, n = f"{self.path}.torn-{stamp}.{n}", n + 1
        return candidate

    def _recover(self, offset: int, fragment: bytes) -> dict:
        # A complete record that only lacks its newline is kept, not quarantined, if it follows the chain.
        record = _parse(fragment)
        last = self._last_record(before=offset)
        self._seq, self._prev = (last["seq"], last["hash"]) if last else (0, GENESIS)
        if (record is not None and record.get("prev") == (last["hash"] if last else GENESIS)
                and _digest(record) == record["hash"] and record["seq"] == (last["seq"] if last else 0) + 1):
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND)
            try:
                os.write(fd, b"\n")
                os.fsync(fd)
            finally:
                os.close(fd)
            self._seq, self._prev = record["seq"], record["hash"]
            return self.append("audit.recovered", torn_bytes=0, torn_sha256=None, quarantine=None,
                               detail="The last record was complete but had no line end; it was kept.")
        quarantine = self._quarantine_path()
        fd = os.open(quarantine, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, fragment)
            os.fsync(fd)
        finally:
            os.close(fd)
        fd = os.open(self.path, os.O_WRONLY)
        try:
            os.ftruncate(fd, offset)
            os.fsync(fd)
        finally:
            os.close(fd)
        _fsync_dir(self.path)
        return self.append("audit.recovered", torn_bytes=len(fragment), torn_sha256=hashlib.sha256(fragment).hexdigest(),
                           quarantine=os.path.basename(quarantine), truncated_to=offset,
                           detail="The last line was cut short (power lost while it was written); it was moved aside.")

    def _last_record(self, before: Optional[int] = None) -> Optional[dict]:
        last = None
        for _number, record, _raw in self._lines(limit=before):
            if record is not None:
                last = record
        return last

    # ---- reading and writing -----------------------------------------------

    def _tail(self) -> tuple[int, str]:
        last = self._last_record()
        return (last["seq"], last["hash"]) if last else (0, GENESIS)

    def append(self, event: str, **fields) -> dict:
        with self._lock:
            record = {"seq": self._seq + 1, "time": time.time(), "event": event, "prev": self._prev, **fields}
            record["hash"] = _digest(record)
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, (json.dumps(record, sort_keys=True, default=str) + "\n").encode())
                os.fsync(fd)
            finally:
                os.close(fd)
            self._seq, self._prev = record["seq"], record["hash"]
            return record

    def _lines(self, limit: Optional[int] = None) -> Iterator[Tuple[int, Optional[dict], bytes]]:
        """(line number, record or None when unreadable, raw bytes) for every non-blank line."""
        if not os.path.exists(self.path):
            return
        with open(self.path, "rb") as handle:
            data = handle.read() if limit is None else handle.read(limit)
        for number, raw in enumerate(data.split(b"\n"), 1):
            if raw.strip():
                yield number, _parse(raw.strip()), raw

    def records(self) -> Iterator[dict]:
        """The readable records. Unreadable lines are skipped here; verify() reports them."""
        for _number, record, _raw in self._lines():
            if record is not None:
                yield record

    def damaged_lines(self) -> List[int]:
        return [number for number, record, _raw in self._lines() if record is None]

    def tail(self, limit: int = 100, uid: Optional[int] = None, since_seq: int = 0) -> List[dict]:
        items = [r for r in self.records() if r["seq"] > since_seq and (uid is None or r.get("uid") == uid)]
        return items[-limit:]

    def verify(self) -> dict:
        prev, count, last_seq = GENESIS, 0, 0
        for number, record, _raw in self._lines():
            if record is None:
                return {"ok": False, "brokenAt": last_seq + 1, "line": number, "checked": count,
                        "reason": f"Line {number} isn't a readable record: the log was damaged or tampered with there.",
                        "damagedLines": self.damaged_lines()}
            count += 1
            if record.get("prev") != prev:
                return {"ok": False, "brokenAt": record.get("seq"), "reason": "The record doesn't follow the one before it.", "checked": count}
            if _digest(record) != record.get("hash"):
                return {"ok": False, "brokenAt": record.get("seq"), "reason": "The record was changed after it was written.", "checked": count}
            prev, last_seq = record["hash"], record["seq"]
        return {"ok": True, "checked": count}
