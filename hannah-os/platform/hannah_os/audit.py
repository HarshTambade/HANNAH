"""An append-only, hash-chained audit log (JSON lines).

Each record carries the hash of the one before it, so removing or editing a
record breaks the chain at that point and verify() says where. The file is
created 0600 and every append is flushed and fsynced before the call returns.
This detects tampering after the fact; it doesn't stop root from rewriting the
whole file, which is why the broker also sends each record to the journal.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from typing import Iterator, List, Optional

GENESIS = "0" * 64


def _digest(record: dict) -> str:
    body = {key: value for key, value in record.items() if key != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


class AuditLog:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._seq, self._prev = self._tail()

    def _tail(self) -> tuple[int, str]:
        last = None
        for record in self.records():
            last = record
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

    def records(self) -> Iterator[dict]:
        if not os.path.exists(self.path):
            return
        with open(self.path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    yield json.loads(line)

    def tail(self, limit: int = 100, uid: Optional[int] = None, since_seq: int = 0) -> List[dict]:
        items = [r for r in self.records() if r["seq"] > since_seq and (uid is None or r.get("uid") == uid)]
        return items[-limit:]

    def verify(self) -> dict:
        prev, count = GENESIS, 0
        for record in self.records():
            count += 1
            if record.get("prev") != prev:
                return {"ok": False, "brokenAt": record.get("seq"), "reason": "The record doesn't follow the one before it.", "checked": count}
            if _digest(record) != record.get("hash"):
                return {"ok": False, "brokenAt": record.get("seq"), "reason": "The record was changed after it was written.", "checked": count}
            prev = record["hash"]
        return {"ok": True, "checked": count}
