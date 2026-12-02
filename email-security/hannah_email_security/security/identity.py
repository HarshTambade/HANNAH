"""Who is calling, according to HANNAH.

This service has no passwords or sessions of its own. A request carries the
person's HANNAH credential and HANNAH's /api/account/status says whose it is.
If HANNAH can't be reached, nobody is signed in: the answer is 503, never a guess.
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from dataclasses import dataclass

import httpx

from ..errors import ServiceError

_TOKEN = re.compile(r"(?:hs|hk)_[A-Za-z0-9_-]{16,200}")
_USER_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MAX_CACHED = 2000


@dataclass(frozen=True)
class Identity:
    user_id: str
    display_name: str
    via: str  # "session" (a signed-in person) or "api-key" (a developer key)

    @property
    def is_person(self) -> bool:
        return self.via == "session"


class HannahIdentity:
    def __init__(self, base_url: str, *, cache_seconds: int = 15, transport: httpx.BaseTransport | None = None):
        self._cache_seconds = cache_seconds
        self._cache: dict[str, tuple[float, Identity]] = {}
        self._lock = threading.Lock()
        # No redirects and no environment proxies: the token goes to HANNAH and nowhere else.
        self._client = httpx.Client(base_url=base_url.rstrip("/"), timeout=5, follow_redirects=False, trust_env=False, transport=transport)

    def close(self) -> None:
        self._client.close()

    def resolve(self, token: str, *, fresh: bool = False) -> Identity:
        """`fresh` skips the cache, so a signed-out session can't change anything during the cache's seconds."""
        if not _TOKEN.fullmatch(token):
            raise ServiceError(401, "Sign in to HANNAH first.", "signin-required")
        key = hashlib.sha256(token.encode()).hexdigest()
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
        if not fresh and cached and cached[0] > now:
            return cached[1]
        try:
            identity = self._ask(token)
        except ServiceError as error:
            if error.status == 401:
                with self._lock:
                    self._cache.pop(key, None)
            raise
        if self._cache_seconds:
            with self._lock:
                if len(self._cache) >= _MAX_CACHED:
                    self._cache.clear()
                self._cache[key] = (now + self._cache_seconds, identity)
        return identity

    def _ask(self, token: str) -> Identity:
        unavailable = ServiceError(503, "HANNAH's sign-in service can't be reached. Try again shortly.", "identity-unavailable", retry_after=5)
        try:
            response = self._client.get("/api/account/status", headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
            body = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            raise unavailable from None
        if not isinstance(body, dict) or not isinstance(body.get("accounts"), dict):
            raise unavailable
        user = body.get("user")
        # A HANNAH database outage also answers without a user; that isn't a bad session.
        if user is None and body["accounts"].get("enabled") is not True:
            raise unavailable
        user = user if isinstance(user, dict) else {}
        user_id, via = user.get("id"), user.get("via")
        expected = "session" if token.startswith("hs_") else "api-key"
        if not isinstance(user_id, str) or not _USER_ID.fullmatch(user_id) or via != expected:
            raise ServiceError(401, "Your HANNAH session has ended. Sign in again.", "signin-required")
        return Identity(user_id, str(user.get("displayName") or "")[:200], via)
