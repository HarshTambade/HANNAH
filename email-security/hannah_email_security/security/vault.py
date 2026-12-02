"""Envelope encryption for mailbox tokens: AES-256-GCM, one data key per secret.

The same scheme as HANNAH's server/vault.js, with a separate master key. Each
secret is bound to its owner and purpose, so a ciphertext copied to another row
doesn't decrypt.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class VaultError(Exception):
    """A secret couldn't be sealed or opened. Never carries secret material."""


def parse_key(raw: str) -> bytes:
    if not re.fullmatch(r"[0-9a-fA-F]{64}", raw.strip()):
        raise ValueError("A vault key must be 32 bytes as 64 hex characters (openssl rand -hex 32).")
    return bytes.fromhex(raw.strip())


def _key_id(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:12]


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _seal(key: bytes, data: bytes, aad: str) -> str:
    nonce = os.urandom(12)
    return _encode(nonce + AESGCM(key).encrypt(nonce, data, aad.encode()))


def _open(key: bytes, sealed: str, aad: str) -> bytes:
    raw = _decode(sealed)
    return AESGCM(key).decrypt(raw[:12], raw[12:], aad.encode())


class Vault:
    def __init__(self, primary: str, previous: list[str] | None = None):
        self._primary = parse_key(primary) if primary else None
        keys = ([self._primary] if self._primary else []) + [parse_key(item) for item in previous or []]
        self._by_id = {_key_id(key): key for key in keys}

    @property
    def configured(self) -> bool:
        return self._primary is not None

    def seal(self, secret: str, *, owner: str, purpose: str) -> str:
        if self._primary is None:
            raise VaultError("Token storage is off: set EMAIL_SECURITY_VAULT_KEY.")
        key_id, data_key, aad = _key_id(self._primary), os.urandom(32), f"emailsec:{owner}:{purpose}"
        return ".".join(["v1", key_id, _seal(self._primary, data_key, f"dek:{key_id}:{aad}"), _seal(data_key, secret.encode(), aad)])

    def open(self, sealed: str, *, owner: str, purpose: str) -> str:
        parts = sealed.split(".")
        if len(parts) != 4 or parts[0] != "v1":
            raise VaultError("Unrecognized vault record.")
        _, key_id, wrapped, body = parts
        master = self._by_id.get(key_id)
        if master is None:
            raise VaultError("Encrypted with a vault key this service no longer has.")
        aad = f"emailsec:{owner}:{purpose}"
        try:
            return _open(_open(master, wrapped, f"dek:{key_id}:{aad}"), body, aad).decode()
        except (InvalidTag, ValueError) as error:
            raise VaultError("The secret couldn't be decrypted.") from error

    def needs_rewrap(self, sealed: str) -> bool:
        """True when the record was sealed with a retired key."""
        return self._primary is not None and sealed.split(".")[1:2] != [_key_id(self._primary)]
