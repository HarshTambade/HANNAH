"""Configuration, the vault, redaction, logs and the rate limiter."""
from __future__ import annotations

import io
import json
import logging

import pytest
from pydantic import ValidationError

from hannah_email_security.config import Config
from hannah_email_security.errors import ServiceError
from hannah_email_security.logs import JsonFormatter
from hannah_email_security.security.ratelimit import RateLimiter
from hannah_email_security.security.redaction import redact, redact_value
from hannah_email_security.security.vault import Vault, VaultError

KEY, OTHER = "1" * 64, "2" * 64
POSTGRES = "postgresql+psycopg://u:p@db/emailsec"


@pytest.fixture(autouse=True)
def _no_environment(monkeypatch):
    import os
    for name in list(os.environ):
        if name.startswith("EMAIL_SECURITY_") and not name.startswith("EMAIL_SECURITY_TEST_"):
            monkeypatch.delenv(name)


def config(**values) -> Config:
    return Config(_env_file=None, **values)


def test_production_needs_a_vault_key_and_postgres():
    config(environment="production", vault_key=KEY, database_url=POSTGRES)
    with pytest.raises(ValidationError, match="VAULT_KEY is required"):
        config(environment="production", database_url=POSTGRES)
    with pytest.raises(ValidationError, match="must be PostgreSQL"):
        config(environment="production", vault_key=KEY)


@pytest.mark.parametrize("url", ["http://hannah.example", "ftp://hannah.example", "https://user:pw@hannah.example", "https://h.example/?a=b", "not a url", "http://127.0.0.1.evil.example"])
def test_sessions_are_never_sent_to_an_unsafe_address(url):
    with pytest.raises(ValidationError):
        config(hannah_api_url=url)


def test_https_loopback_and_explicit_opt_in_are_accepted():
    for url in ("https://hannah.example", "http://localhost:3001", "http://127.0.0.1:3001", "http://[::1]:3001"):
        config(hannah_api_url=url)
    config(hannah_api_url="http://hannah-backend:3001", allow_insecure_hannah_url=True)


def test_wildcard_origin_is_refused():
    with pytest.raises(ValidationError, match="wildcard"):
        config(allowed_origins="*")


def test_a_bad_secret_is_not_echoed_in_the_error():
    with pytest.raises(ValidationError) as error:
        config(vault_key="sup3r-s3cret-bad-key")
    assert "sup3r" not in str(error.value)
    assert "sup3r" not in repr(config(database_url="postgresql://u:" + "sup3r@h/d"))


def test_vault_round_trip_and_binding():
    vault = Vault(KEY)
    sealed = vault.seal("refresh-token", owner="account-1", purpose="refresh")
    assert "refresh-token" not in sealed
    assert vault.seal("refresh-token", owner="account-1", purpose="refresh") != sealed
    assert vault.open(sealed, owner="account-1", purpose="refresh") == "refresh-token"
    for owner, purpose in (("account-2", "refresh"), ("account-1", "access")):
        with pytest.raises(VaultError):
            vault.open(sealed, owner=owner, purpose=purpose)


def test_vault_rotation():
    sealed = Vault(KEY).seal("t", owner="a", purpose="p")
    rotated = Vault(OTHER, [KEY])
    assert rotated.open(sealed, owner="a", purpose="p") == "t"
    assert rotated.needs_rewrap(sealed)
    assert not rotated.needs_rewrap(rotated.seal("t", owner="a", purpose="p"))
    with pytest.raises(VaultError, match="no longer has"):
        Vault(OTHER).open(sealed, owner="a", purpose="p")


def test_vault_tampering_and_missing_key():
    vault = Vault(KEY)
    sealed = vault.seal("t", owner="a", purpose="p")
    version, key_id, wrapped, body = sealed.split(".")
    flipped = ("A" if body[5] != "A" else "B")
    for bad in ("", "v1.x", f"{version}.{key_id}.{wrapped}.{body[:5]}{flipped}{body[6:]}", f"{version}.{key_id}..", f"v2.{key_id}.{wrapped}.{body}"):
        with pytest.raises(VaultError):
            vault.open(bad, owner="a", purpose="p")
    with pytest.raises(VaultError, match="off"):
        Vault("").seal("t", owner="a", purpose="p")


# Built from pieces so that no line looks like a real credential.
SECRETS = ["hs_" + "x" * 43, "hk_" + "x" * 43, "ya29." + "x" * 60, "1//" + "0g" * 20, "eyJ" + "h" * 20 + ".eyJ" + "p" * 20 + ".sig", "0.A" + "x" * 80]


@pytest.mark.parametrize("secret", SECRETS)
def test_tokens_are_redacted(secret):
    assert secret not in redact(f"failed with {secret} today")


@pytest.mark.parametrize("text", ["refresh_token=abc123xyz", '"client_secret": "abc123xyz"', "https://x/cb?code=abc123xyz&state=1", "otp: abc123xyz", "postgresql://user:" + "abc123xyz@host/db", "Authorization: Bearer abc123xyz"])
def test_named_credentials_are_redacted(text):
    assert "abc123xyz" not in redact(text)


def test_redaction_by_field_name_and_nesting():
    cleaned = redact_value({"refresh_token": "plain", "a": [{"password": "plain", "n": 3}], "ok": "hello", "flag": True})
    assert cleaned == {"refresh_token": "[redacted]", "a": [{"password": "[redacted]", "n": 3}], "ok": "hello", "flag": True}


def test_logs_are_json_without_exception_text():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("emailsec-test")
    logger.propagate = False
    logger.addHandler(handler)
    try:
        raise ValueError("email body: my PIN is 4321")
    except ValueError:
        logger.exception("failed for %s", SECRETS[0], extra={"fields": {"access_token": "plain"}})
    line = stream.getvalue()
    entry = json.loads(line)
    assert entry["error"] == "ValueError" and entry["trace"]
    assert "4321" not in line and SECRETS[0] not in line and "plain" not in line


def test_rate_limit_window():
    now = [0.0]
    limiter = RateLimiter(2, clock=lambda: now[0], max_keys=2)
    limiter.check("a")
    limiter.check("a")
    with pytest.raises(ServiceError) as error:
        limiter.check("a")
    assert error.value.status == 429 and error.value.retry_after == 60
    limiter.check("b")
    now[0] = 60.0
    limiter.check("a")
