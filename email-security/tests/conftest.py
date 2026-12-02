"""Every test that uses a database runs on SQLite, and on PostgreSQL when EMAIL_SECURITY_TEST_POSTGRES_URL is set."""
from __future__ import annotations

import os

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from hannah_email_security.api.app import create_app
from hannah_email_security.config import Config
from hannah_email_security.db.session import make_engine, make_sessions
from hannah_email_security.migrate import upgrade
from hannah_email_security.security.identity import HannahIdentity

POSTGRES = os.environ.get("EMAIL_SECURITY_TEST_POSTGRES_URL", "")
ORIGIN = "https://hannah.example"
ALICE = "hs_" + "a" * 43
BOB = "hs_" + "b" * 43
ALICE_KEY = "hk_" + "c" * 43
USERS = {
    ALICE: {"id": "alice", "displayName": "Alice", "via": "session"},
    BOB: {"id": "bob", "displayName": "Bob", "via": "session"},
    ALICE_KEY: {"id": "alice", "displayName": "Alice", "via": "api-key"},
}


class FakeHannah:
    """HANNAH's /api/account/status, as server/accounts.js answers it."""

    def __init__(self):
        self.users = dict(USERS)
        self.enabled = True
        self.down = False
        self.raw: httpx.Response | None = None
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        if self.raw is not None:
            return self.raw
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        return httpx.Response(200, json={"accounts": {"enabled": self.enabled}, "user": self.users.get(token) if self.enabled else None})


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.skipif(not POSTGRES, reason="EMAIL_SECURITY_TEST_POSTGRES_URL is not set"))])
def database_url(request, tmp_path):
    if request.param == "sqlite":
        return f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    engine = make_engine(POSTGRES)
    with engine.begin() as connection:
        # Guard: this wipes the database it is given.
        if not connection.scalar(text("SELECT current_database()")).endswith("_test"):
            pytest.exit("EMAIL_SECURITY_TEST_POSTGRES_URL must name a database ending in _test.", returncode=2)
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    return POSTGRES


@pytest.fixture
def migrated_url(database_url):
    upgrade(database_url)
    return database_url


@pytest.fixture
def sessions(migrated_url):
    engine = make_engine(migrated_url)
    yield make_sessions(engine)
    engine.dispose()


@pytest.fixture
def hannah():
    return FakeHannah()


@pytest.fixture
def make_client(migrated_url, hannah):
    opened = []

    def build(http=None, **overrides) -> TestClient:
        values = {"environment": "test", "database_url": migrated_url, "allowed_origins": ORIGIN, "rate_limit_per_minute": 1000, "vault_key": "1" * 64, **overrides}
        config = Config(_env_file=None, **values)
        app = create_app(config, identity=HannahIdentity("http://127.0.0.1:3001", cache_seconds=config.identity_cache_seconds, transport=httpx.MockTransport(hannah)), http=http)
        client = TestClient(app, raise_server_exceptions=False)
        client.__enter__()
        opened.append(client)
        return client

    yield build
    for client in opened:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    return make_client()


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
