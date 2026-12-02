"""Requests per minute, per key. Per process: with several instances each counts its own."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict

from ..errors import ServiceError


class RateLimiter:
    def __init__(self, per_minute: int, *, clock=time.monotonic, max_keys: int = 20_000):
        self._limit, self._clock, self._max_keys = per_minute, clock, max_keys
        self._windows: OrderedDict[str, tuple[int, int]] = OrderedDict()
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = self._clock()
        window = int(now // 60)
        with self._lock:
            started, count = self._windows.get(key, (window, 0))
            count = count + 1 if started == window else 1
            self._windows[key] = (window, count)
            self._windows.move_to_end(key)
            while len(self._windows) > self._max_keys:
                self._windows.popitem(last=False)
        if count > self._limit:
            raise ServiceError(429, "Too many requests. Wait a moment.", "rate-limited", retry_after=max(1, int(60 - now % 60)))
