"""Calls to Google and Microsoft, and nowhere else.

Only listed hosts over https, no redirects, a size limit, and one set of errors
for both providers. Error text never includes a provider's response: it can hold
email content or tokens.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

HOSTS = frozenset({
    "oauth2.googleapis.com", "openidconnect.googleapis.com", "gmail.googleapis.com", "www.googleapis.com",
    "login.microsoftonline.com", "graph.microsoft.com",
})
MAX_RESPONSE_BYTES = 40 * 1024 * 1024
MAX_RETRY_AFTER = 6 * 3600


class ProviderError(Exception):
    """Something failed that may work later."""

    def __init__(self, message: str, *, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class RateLimited(ProviderError):
    pass


class Unauthorized(ProviderError):
    """The access token was refused."""


class ReauthorizationRequired(ProviderError):
    """The person has to connect this mailbox again."""


class NotFound(ProviderError):
    pass


class CursorExpired(ProviderError):
    pass


class Rejected(ProviderError):
    """The provider refused the request itself. Repeating it won't help."""


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "").strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except ValueError:
            return None
        seconds = ((when if when.tzinfo else when.replace(tzinfo=UTC)) - datetime.now(UTC)).total_seconds()
    # Not NaN, not negative, not for ever.
    return min(MAX_RETRY_AFTER, seconds) if seconds > 0 else None


def _reason(body: bytes) -> str:
    """The provider's short error code, for deciding what to do. Anything unexpected is ignored."""
    try:
        error = json.loads(body)["error"]
    except (ValueError, KeyError, TypeError):
        return ""
    if isinstance(error, str):
        return error[:80]
    if not isinstance(error, dict):
        return ""
    details = error.get("errors")
    if isinstance(details, list) and details and isinstance(details[0], dict):
        return str(details[0].get("reason", ""))[:80]
    return str(error.get("code", ""))[:80]


class ProviderHttp:
    def __init__(self, transport: httpx.BaseTransport | None = None, *, hosts: frozenset[str] = HOSTS):
        self._hosts = hosts
        self._client = httpx.Client(timeout=httpx.Timeout(30, connect=10), follow_redirects=False, trust_env=False, transport=transport)

    def close(self) -> None:
        self._client.close()

    def request(self, method: str, url: str, *, token: str | None = None, params: dict[str, Any] | None = None, json_body: Any = None, form: dict[str, str] | None = None, headers: dict[str, str] | None = None, raw: bool = False, limit: int | None = None) -> Any:
        target, limit = httpx.URL(url), limit or MAX_RESPONSE_BYTES
        # Providers hand out "next page" addresses. One pointing elsewhere must never receive a token.
        if target.scheme != "https" or target.host not in self._hosts or target.port is not None or target.userinfo:
            raise Rejected("The provider gave an address that isn't its own.")
        sent = {"Accept": "application/json", **(headers or {}), **({"Authorization": f"Bearer {token}"} if token else {})}
        try:
            with self._client.stream(method, target, params=params, json=json_body, data=form, headers=sent) as response:
                body = bytearray()
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > limit:
                        raise Rejected("The provider's answer is too large.")
        except httpx.HTTPError as error:
            raise ProviderError(f"The provider can't be reached ({type(error).__name__}).") from None
        self._raise_for(response, bytes(body), target)
        if raw:
            return bytes(body)
        if not body:
            return {}
        try:
            return json.loads(body)
        except ValueError:
            raise ProviderError("The provider's answer isn't valid.") from None

    @staticmethod
    def _raise_for(response: httpx.Response, body: bytes, url: httpx.URL) -> None:
        status = response.status_code
        if 200 <= status < 300:
            return
        reason, wait, what = _reason(body), _retry_after(response), f"{url.host} answered {status}"
        if status == 429 or (status == 403 and reason in {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded", "dailyLimitExceeded"}):
            raise RateLimited(what, retry_after=wait)
        # A refresh token that no longer works. Only these mean "connect again"; a wrong client setup doesn't.
        if status in {400, 401} and reason in {"invalid_grant", "interaction_required", "consent_required"}:
            raise ReauthorizationRequired(what)
        if status == 401:
            raise Unauthorized(what)
        if status == 404:
            raise NotFound(what)
        if status == 410:
            raise CursorExpired(what)
        if status == 408 or status >= 500:
            raise ProviderError(what, retry_after=wait)
        raise Rejected(f"{what} ({reason})" if reason.replace("_", "").isalnum() else what)
