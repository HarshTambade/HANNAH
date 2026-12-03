"""Removes credentials from text before it is logged. A safety net: code must not log them in the first place."""
from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import AfterValidator

_HIDDEN = "[redacted]"
_PATTERNS = [
    re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\b(?:hs|hk)_[A-Za-z0-9_-]{8,}"),  # HANNAH sessions and developer keys
    re.compile(r"\bya29\.[A-Za-z0-9_-]+"),  # Google access tokens
    re.compile(r"\b1//[A-Za-z0-9_-]{10,}"),  # Google refresh tokens
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.?[A-Za-z0-9_-]*"),  # JWTs (Microsoft access tokens)
    re.compile(r"\b(?:0|1|M)\.[A-Z][A-Za-z0-9._!*$-]{40,}"),  # Microsoft refresh tokens
    re.compile(r"(?i)(?<=://)[^\s/:@]+:[^\s/@]+(?=@)"),  # user:password in URLs
    re.compile(r"(?i)\b(?:access_token|refresh_token|client_secret|code|password|passcode|otp|pin|api[_-]?key|secret)\b[\"']?\s*[=:]\s*[\"']?[^\s\"',&}]+"),
]
_SECRET_NAME = re.compile(r"(?i)token|secret|password|passcode|authorization|cookie|api[_-]?key|\botp\b|\bpin\b|credential")


def redact(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(_HIDDEN, text)
    return text


# A code of 4 to 8 digits or a short mix with a digit, next to a word that says what it is.
_CODE = re.compile(r"(?i)\b(?:code|otp|pin|passcode|password|cvv)\b\D{0,20}?([A-Z0-9-]*\d[A-Z0-9-]*)|\b(\d{4,8})\b(?=.{0,30}\b(?:code|otp|pin|passcode)\b)")


def mask_codes(text: str) -> str:
    return _CODE.sub(lambda match: match.group().replace(match.group(1) or match.group(2), "[hidden]"), text)


# Text from an email (a subject) as any API answer gives it: a one-time code in it is never shown.
MaskedText = Annotated[str, AfterValidator(mask_codes)]


def redact_value(value: Any, name: str = "") -> Any:
    if name and _SECRET_NAME.search(name):
        return _HIDDEN
    if isinstance(value, dict):
        return {redact(str(key)): redact_value(item, str(key)) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact_value(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact(str(value))
