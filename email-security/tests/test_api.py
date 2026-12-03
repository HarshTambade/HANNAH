"""The HTTP API: sign-in, isolation between people, settings, audit and error handling."""
from __future__ import annotations

import io
import logging
import threading

import httpx
import pytest
from conftest import ALICE, ALICE_KEY, BOB, ORIGIN, auth
from sqlalchemy import func, select, text

from hannah_email_security.db.models import EmailAccount, User, UserSecuritySettings
from hannah_email_security.logs import JsonFormatter

SETTINGS = "/api/v1/settings/security"
PATHS = ["/api/v1/email-accounts", "/api/v1/email-accounts/x", SETTINGS, "/api/v1/audit-logs"]


# ---------- sign-in ----------
@pytest.mark.parametrize("path", PATHS)
def test_nothing_is_readable_without_signing_in(client, hannah, path):
    for headers in ({}, {"Authorization": "Bearer nonsense"}, {"Authorization": "Basic " + ALICE}, {"Authorization": ""}, auth("hs_" + "z" * 43)):
        answer = client.get(path, headers=headers)
        assert answer.status_code == 401, headers
        assert answer.json()["code"] == "signin-required"


def test_every_route_except_health_needs_sign_in(client):
    for path, operations in client.get("/openapi.json").json()["paths"].items():
        for method in operations:
            expected = 200 if path.startswith("/health") else 401
            path = path.replace("{account_id}", "x").replace("{email_id}", "x").replace("{provider}", "gmail")
            assert client.request(method, path, json={}).status_code == expected, (method, path)


def test_a_malformed_token_is_never_sent_to_hannah(client, hannah):
    client.get(SETTINGS, headers=auth("hs_x\r\nX-Evil: 1"))
    client.get(SETTINGS, headers=auth("gsk_" + "a" * 40))
    assert hannah.requests == []


def test_only_the_token_goes_to_hannah(client, hannah):
    assert client.get(SETTINGS, headers={**auth(ALICE), "X-Other": "1"}, params={"q": "secret"}).status_code == 200
    request = hannah.requests[0]
    assert str(request.url) == "http://127.0.0.1:3001/api/account/status"
    assert request.headers["authorization"] == f"Bearer {ALICE}" and "x-other" not in request.headers and "cookie" not in request.headers


@pytest.mark.parametrize("answer", [
    httpx.Response(500), httpx.Response(302, headers={"location": "https://evil.example"}), httpx.Response(200, text="<html>"),
    httpx.Response(200, json=[]), httpx.Response(200, json={"user": {"id": "alice", "via": "session"}}),
])
def test_an_unclear_answer_from_hannah_signs_nobody_in(client, hannah, answer):
    hannah.raw = answer
    response = client.get(SETTINGS, headers=auth(ALICE))
    assert response.status_code == 503 and response.headers["retry-after"] == "5"
    assert len(hannah.requests) == 1


@pytest.mark.parametrize("user", [{"id": "alice", "via": "api-key"}, {"id": "", "via": "session"}, {"id": "a/../b", "via": "session"}, {"id": 7, "via": "session"}, "alice"])
def test_an_inconsistent_user_is_refused(client, hannah, user):
    hannah.users[ALICE] = user
    assert client.get(SETTINGS, headers=auth(ALICE)).status_code == 401


def test_hannah_down_or_without_its_database_is_503_not_401(client, hannah):
    hannah.down = True
    assert client.get(SETTINGS, headers=auth(ALICE)).status_code == 503
    hannah.down, hannah.enabled = False, False
    assert client.get(SETTINGS, headers=auth(ALICE)).status_code == 503


def test_reads_are_cached_briefly_but_changes_ask_again(client, hannah):
    for _ in range(3):
        client.get(SETTINGS, headers=auth(ALICE))
    assert len(hannah.requests) == 1
    del hannah.users[ALICE]  # signed out
    assert client.patch(SETTINGS, headers=auth(ALICE), json={"automatic_quarantine_enabled": False}).status_code == 401
    # The refused change also ended the cached read.
    assert client.get(SETTINGS, headers=auth(ALICE)).status_code == 401


def test_cookie_sessions_need_hannahs_own_origin_to_change_anything(client):
    client.cookies.set("hannah_session", ALICE)
    assert client.get(SETTINGS).status_code == 200
    change = {"uncertain_email_policy": "review_quarantine"}
    for headers in ({}, {"Origin": "https://evil.example"}, {"Origin": "null"}, {"Origin": ORIGIN + ".evil.example"}):
        answer = client.patch(SETTINGS, json=change, headers=headers)
        assert answer.status_code == 403 and answer.json()["code"] == "cross-site"
    assert client.patch(SETTINGS, json=change, headers={"Origin": ORIGIN}).status_code == 200


def test_a_developer_key_in_the_cookie_is_ignored(client):
    client.cookies.set("hannah_session", ALICE_KEY)
    assert client.get(SETTINGS).status_code == 401


def test_a_developer_key_can_read_but_not_weaken_protection(client):
    assert client.get(SETTINGS, headers=auth(ALICE_KEY)).status_code == 200
    answer = client.patch(SETTINGS, headers=auth(ALICE_KEY), json={"automatic_quarantine_enabled": False})
    assert answer.status_code == 403 and answer.json()["code"] == "person-required"
    assert client.get(SETTINGS, headers=auth(ALICE)).json()["automatic_quarantine_enabled"] is True


# ---------- settings ----------
def test_defaults_are_the_safe_ones_and_reading_writes_nothing(client, sessions):
    body = client.get(SETTINGS, headers=auth(ALICE)).json()
    assert body["automatic_quarantine_enabled"] is True and body["uncertain_email_policy"] == "flag"
    assert body["privacy_settings"] == {"threat_intelligence_lookups": True, "expand_short_links": True, "share_email_content_with_cloud_ai": False, "upload_attachments_for_analysis": False}
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 0


def test_a_change_is_partial_audited_and_private(client):
    answer = client.patch(SETTINGS, headers=auth(ALICE), json={"retention_settings": {"email_content_days": 3}, "alert_preferences": {"voice": True}})
    assert answer.status_code == 200
    body = client.get(SETTINGS, headers=auth(ALICE)).json()
    assert body["retention_settings"] == {"email_content_days": 3, "analysis_days": 365, "audit_days": 730}
    assert body["alert_preferences"]["voice"] is True and body["alert_preferences"]["desktop"] is True
    (entry,) = client.get("/api/v1/audit-logs", headers=auth(ALICE)).json()
    assert entry["action"] == "settings.updated" and entry["actor_type"] == "user"
    assert entry["detail"]["retention_settings"]["from"]["email_content_days"] == 7
    assert entry["correlation_id"] == answer.headers["x-correlation-id"]
    assert client.get("/api/v1/audit-logs", headers=auth(BOB)).json() == []
    assert client.get(SETTINGS, headers=auth(BOB)).json()["retention_settings"]["email_content_days"] == 7


def test_a_change_to_the_same_value_isnt_audited(client):
    client.patch(SETTINGS, headers=auth(ALICE), json={"automatic_quarantine_enabled": True})
    client.patch(SETTINGS, headers=auth(ALICE), json={})
    assert client.get("/api/v1/audit-logs", headers=auth(ALICE)).json() == []


@pytest.mark.parametrize("body", [
    {"unknown": 1}, {"automatic_quarantine_enabled": None}, {"uncertain_email_policy": "delete"}, {"retention_settings": {"audit_days": 1}},
    {"retention_settings": {"email_content_days": 91}}, {"privacy_settings": {"extra": True}}, {"privacy_settings": None}, {"user_id": "bob"}, [], "text",
])
def test_invalid_changes_are_refused(client, sessions, body):
    assert client.patch(SETTINGS, headers=auth(ALICE), json=body).status_code == 422
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(UserSecuritySettings)) == 0


def test_an_invalid_request_isnt_echoed(client):
    answer = client.patch(SETTINGS, headers=auth(ALICE), json={"uncertain_email_policy": "my-password-is-hunter2"})
    assert "hunter2" not in answer.text and answer.json()["problems"][0]["field"] == "body.uncertain_email_policy"


def test_the_operators_switch_is_visible(make_client):
    assert make_client(automation_disabled=True).get(SETTINGS, headers=auth(ALICE)).json()["automation_disabled_by_operator"] is True


def test_concurrent_first_changes_both_count(client, sessions):
    start, results = threading.Barrier(2), []

    def change(body):
        start.wait()
        results.append(client.patch(SETTINGS, headers=auth(ALICE), json=body).status_code)

    threads = [threading.Thread(target=change, args=(body,)) for body in ({"alert_preferences": {"voice": True}}, {"retention_settings": {"email_content_days": 1}})]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == [200, 200]
    body = client.get(SETTINGS, headers=auth(ALICE)).json()
    assert body["alert_preferences"]["voice"] is True and body["retention_settings"]["email_content_days"] == 1


# ---------- email accounts ----------
def test_accounts_are_private_and_never_show_tokens(client, sessions):
    with sessions() as session:
        session.add(User(id="alice"))
        session.flush()
        session.add(EmailAccount(id="acc-1", user_id="alice", provider="gmail", email_address="alice@example.com", provider_account_id="g1", encrypted_refresh_token="SEALED-R", encrypted_access_token="SEALED-A", sync_cursor="CURSOR"))
        session.commit()
    assert [item["id"] for item in client.get("/api/v1/email-accounts", headers=auth(ALICE)).json()] == ["acc-1"]
    one = client.get("/api/v1/email-accounts/acc-1", headers=auth(ALICE))
    assert set(one.json()) == {"id", "provider", "email_address", "connection_status", "last_synced_at", "last_error", "created_at", "updated_at", "push", "messages", "messages_not_read", "protection", "filters"}
    assert client.get("/api/v1/email-accounts", headers=auth(BOB)).json() == []
    theirs, missing = (client.get(f"/api/v1/email-accounts/{item}", headers=auth(BOB)) for item in ("acc-1", "nope"))
    assert theirs.status_code == missing.status_code == 404 and theirs.json() == missing.json()


def test_audit_paging(client, sessions):
    for days in (1, 2, 3):
        client.patch(SETTINGS, headers=auth(ALICE), json={"retention_settings": {"email_content_days": days}})
    first = client.get("/api/v1/audit-logs", headers=auth(ALICE), params={"limit": 2}).json()
    rest = client.get("/api/v1/audit-logs", headers=auth(ALICE), params={"before": first[-1]["timestamp"]}).json()
    assert len(first) == 2 and len(rest) == 1
    for params in ({"limit": 0}, {"limit": 201}, {"before": "2026-01-01T00:00:00"}, {"before": "x"}):
        assert client.get("/api/v1/audit-logs", headers=auth(ALICE), params=params).status_code == 422


# ---------- the service itself ----------
def test_health(client, make_client):
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").json() == {"status": "ready", "database": "ok", "token_storage": True}
    assert make_client(vault_key="").get("/health/ready").json()["token_storage"] is False


def test_not_ready_without_migrations_or_a_database(client, make_client, sessions, tmp_path):
    with sessions() as session:
        session.execute(text("UPDATE alembic_version SET version_num = 'old'"))
        session.commit()
    answer = client.get("/health/ready")
    assert answer.status_code == 503 and answer.json()["database"] == "migration-needed"
    gone = make_client(database_url=f"sqlite:///{(tmp_path / 'missing' / 'x.db').as_posix()}").get("/health/ready")
    assert gone.status_code == 503 and gone.json()["database"] == "unavailable"


def test_security_headers_and_our_own_correlation_id(client):
    for path in ("/health/live", SETTINGS, "/nope"):
        headers = client.get(path, headers={"X-Correlation-Id": "forged"}).headers
        assert headers["x-content-type-options"] == "nosniff" and headers["cache-control"] == "no-store"
        assert len(headers["x-correlation-id"]) == 32


def test_body_limit_with_and_without_a_declared_length(client):
    assert client.patch(SETTINGS, headers=auth(ALICE), content=b"x" * 300_000).status_code == 413
    assert client.patch(SETTINGS, headers=auth(ALICE), content=(b"x" * 10_000 for _ in range(30))).status_code == 413


def test_rate_limits_by_address_and_by_person(make_client, hannah):
    client = make_client(rate_limit_per_minute=3)
    statuses = [client.get(SETTINGS, headers={**auth("hs_" + "z" * 43), "X-Forwarded-For": f"10.0.0.{n}"}).status_code for n in range(5)]
    assert statuses.count(429) >= 1 and statuses[0] == 401
    assert "retry-after" in client.get(SETTINGS, headers=auth(ALICE)).headers


def test_an_unexpected_error_tells_the_caller_nothing(client, sessions):
    with sessions() as session:
        session.execute(text("DROP TABLE audit_logs"))
        session.commit()
    answer = client.get("/api/v1/audit-logs", headers=auth(ALICE))
    assert answer.status_code == 500 and answer.json() == {"error": "Something went wrong. It was logged.", "code": "internal"}
    assert "x-correlation-id" in answer.headers


def test_a_change_isnt_saved_when_its_audit_record_cant_be(client, sessions):
    with sessions() as session:
        session.execute(text("DROP TABLE audit_logs"))
        session.commit()
    assert client.patch(SETTINGS, headers=auth(ALICE), json={"automatic_quarantine_enabled": False}).status_code == 500
    assert client.get(SETTINGS, headers=auth(ALICE)).json()["automatic_quarantine_enabled"] is True


def test_cors_allows_only_hannahs_pages(client):
    preflight = {"Access-Control-Request-Method": "PATCH"}
    assert client.options(SETTINGS, headers={"Origin": ORIGIN, **preflight}).headers["access-control-allow-origin"] == ORIGIN
    assert "access-control-allow-origin" not in client.options(SETTINGS, headers={"Origin": "https://evil.example", **preflight}).headers


def test_production_hides_the_api_description(make_client, migrated_url):
    if migrated_url.startswith("sqlite"):
        pytest.skip("production refuses SQLite")
    assert make_client(environment="production").get("/openapi.json").status_code == 404


def test_request_logs_hold_no_tokens_ids_or_queries(client):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logging.getLogger().addHandler(handler)
    client.get("/api/v1/email-accounts/private-id", headers=auth(ALICE), params={"code": "oauth-code"})
    logging.getLogger().removeHandler(handler)
    out = stream.getvalue()
    assert "/api/v1/email-accounts/{account_id}" in out
    assert "private-id" not in out and "oauth-code" not in out and ALICE not in out
