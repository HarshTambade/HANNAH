"""Signatures for HANNAH OS: Ed25519 and the canonical JSON it signs.

ed25519.py is a byte-for-byte copy of robot-os/src/hannah_robot_os/updates/ed25519.py
(tests/test_crypto_identical.py fails if the two drift apart). It is not
constant-time and only verifies public data; `sign` is for tests and tools.

canonical() is the same canonical form robot-os and the HANNAH server use:
keys sorted, no spaces, strings as JSON writes them, integers as digits.
"""
from __future__ import annotations

import base64
import binascii
import json
import math
from typing import Any

from . import ed25519


class CanonicalError(ValueError):
    pass


def canonical(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return json.dumps(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalError("a number isn't finite")
        if value.is_integer() and abs(value) < 2**53:
            return str(int(value))
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(canonical(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(key, ensure_ascii=False)}:{canonical(value[key])}" for key in sorted(value)) + "}"
    raise CanonicalError(f"unsupported value: {type(value).__name__}")


def public_key_pem(public: bytes) -> str:
    """SPKI PEM for a raw 32-byte Ed25519 public key (the inverse of ed25519.public_key_from_pem)."""
    body = base64.b64encode(ed25519.SPKI_PREFIX + public).decode("ascii")
    return "-----BEGIN PUBLIC KEY-----\n" + body + "\n-----END PUBLIC KEY-----\n"


def b64decode(text: str) -> bytes:
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise ValueError("not base64") from None
