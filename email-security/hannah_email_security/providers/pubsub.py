"""Checks that a Gmail notification really comes from our Pub/Sub subscription."""
from __future__ import annotations

import threading
import time

import jwt

from .http import ProviderError, ProviderHttp

KEYS_URL = "https://www.googleapis.com/oauth2/v3/certs"
_ISSUERS = ("https://accounts.google.com", "accounts.google.com")


class PushVerifier:
    def __init__(self, http: ProviderHttp, *, audience: str, service_account: str, clock=time.monotonic):
        self._http, self._audience, self._account, self._clock = http, audience, service_account, clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._loaded = float("-inf")
        self._lock = threading.Lock()

    def _key(self, key_id: str) -> jwt.PyJWK | None:
        with self._lock:
            age = self._clock() - self._loaded
            # Reload hourly, and for an unknown key at most once a minute: anyone can send made-up ids.
            if age > 3600 or (key_id not in self._keys and age > 60):
                self._loaded = self._clock()
                body = self._http.request("GET", KEYS_URL)
                self._keys = {item["kid"]: jwt.PyJWK(item, algorithm="RS256") for item in body.get("keys", []) if item.get("kty") == "RSA" and item.get("kid")}
            return self._keys.get(key_id)

    def verify(self, token: str) -> bool:
        """False for a bad token. Raises ProviderError when Google's keys can't be loaded."""
        try:
            key = self._key(str(jwt.get_unverified_header(token).get("kid", "")))
            if key is None:
                return False
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=self._audience, issuer=_ISSUERS, leeway=30, options={"require": ["exp", "iat", "aud", "iss"]})
        except jwt.PyJWTError:
            return False
        except (KeyError, TypeError, AttributeError):
            raise ProviderError("Google's signing keys aren't readable.") from None
        return claims.get("email") == self._account and claims.get("email_verified") is True
