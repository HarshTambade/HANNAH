"""Connecting, syncing and disconnecting mailboxes against simulated Google and Microsoft servers."""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from datetime import timedelta
from urllib.parse import parse_qsl, urlsplit

import httpx
import jwt
import pytest
from conftest import ALICE, ALICE_KEY, BOB, auth
from cryptography.hazmat.primitives.asymmetric import rsa
from fakes import FakeProviders, error, gmail_message
from sqlalchemy import func, select, update

from hannah_email_security.db.models import AuditLog, Email, EmailAccount, EmailAttachment, EmailContent, Job, MailSubscription, OAuthRequest, User, UserSecuritySettings, utcnow
from hannah_email_security.domain.enums import Provider
from hannah_email_security.providers.http import ProviderHttp
from hannah_email_security.services import queue, retention, sync
from hannah_email_security.worker import Worker

ACCOUNTS = "/api/v1/email-accounts"
SERVICE_ACCOUNT = "push@project.iam.gserviceaccount.com"
SETUP = {
    "public_url": "https://mail.example", "google_client_id": "gmail-client", "google_client_secret": "gmail-secret", "microsoft_client_id": "outlook-client", "microsoft_client_secret": "outlook-secret",
    "gmail_pubsub_topic": "projects/p/topics/t", "gmail_push_audience": "https://mail.example/push", "gmail_push_service_account": SERVICE_ACCOUNT, "poll_seconds": 60,
}


@pytest.fixture
def providers():
    return FakeProviders()


@pytest.fixture
def client(make_client, providers):
    return make_client(http=ProviderHttp(httpx.MockTransport(providers)), **SETUP)


@pytest.fixture
def context(client):
    return client.app.state.context


@pytest.fixture
def worker(context):
    return Worker(context)


def run(worker: Worker, *, schedule: bool = False) -> int:
    if schedule:
        worker.schedule()
    done = 0
    while worker.run_one():
        done += 1
        assert done < 300
    return done


def make_due(session, **where) -> None:
    session.execute(update(Job).where(Job.status == "queued", *[getattr(Job, key) == value for key, value in where.items()]).values(run_at=utcnow() - timedelta(seconds=1)))
    session.commit()


def make_overdue(sessions) -> None:
    with sessions() as session:
        session.execute(update(EmailAccount).values(last_synced_at=utcnow() - timedelta(hours=2)))
        session.commit()


def start(client, provider="gmail", token=ALICE) -> str:
    answer = client.post(f"{ACCOUNTS}/{provider}/connect", headers=auth(token))
    assert answer.status_code == 200, answer.text
    return answer.json()["authorization_url"]


def back(client, provider, state, code):
    return client.get(f"/api/v1/oauth/{provider}/callback", params={"state": state, "code": code}, follow_redirects=False)


def completion(answer) -> str:
    return re.search(r"<code>([^<]+)</code>", answer.text).group(1)


def connect(client, providers, provider="gmail", token=ALICE) -> str:
    code = completion(back(client, provider, *providers.approve(start(client, provider, token))))
    answer = client.post(f"{ACCOUNTS}/complete", headers=auth(token), json={"code": code})
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


def emails(client, token=ALICE, **params) -> list[dict]:
    answer = client.get("/api/v1/emails", headers=auth(token), params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


def account(sessions, account_id) -> EmailAccount:
    with sessions() as session:
        return session.get(EmailAccount, account_id)


def count(sessions, model) -> int:
    with sessions() as session:
        return session.scalar(select(func.count()).select_from(model))


def deliver(providers, provider, message_id):
    providers.deliver_gmail(message_id) if provider == "gmail" else providers.deliver_graph(message_id)


BOTH = pytest.mark.parametrize("provider", ["gmail", "outlook"])


# ---------- connecting ----------
@BOTH
def test_connecting_asks_only_to_read(client, provider):
    query = dict(parse_qsl(urlsplit(start(client, provider)).query))
    assert set(query["scope"].split()) == ({"openid", "email", "https://www.googleapis.com/auth/gmail.readonly"} if provider == "gmail" else {"openid", "offline_access", "User.Read", "Mail.Read"})
    assert query["redirect_uri"] == f"https://mail.example/api/v1/oauth/{provider}/callback" and len(query["state"]) >= 40


@BOTH
def test_a_connected_mailbox_holds_sealed_tokens_only(client, providers, sessions, provider):
    account_id = connect(client, providers, provider)
    row = account(sessions, account_id)
    stored = f"{row.encrypted_refresh_token}{row.encrypted_access_token}"
    assert row.connection_status == "connected" and row.email_address.startswith("alice@") and "refresh-" not in stored and "access-" not in stored
    shown = client.get(f"{ACCOUNTS}/{account_id}", headers=auth(ALICE)).text
    assert "encrypted" not in shown and "refresh-" not in shown and "cursor" not in shown
    actions = [item["action"] for item in client.get("/api/v1/audit-logs", headers=auth(ALICE)).json()]
    assert actions == ["account.connected", "account.connect_started"]


def test_a_developer_key_cant_connect_sync_or_disconnect(client, providers):
    account_id = connect(client, providers)
    for method, path, body in (("POST", f"{ACCOUNTS}/gmail/connect", None), ("POST", f"{ACCOUNTS}/complete", {"code": "x" * 30}), ("POST", f"{ACCOUNTS}/{account_id}/sync", None), ("DELETE", f"{ACCOUNTS}/{account_id}", None)):
        assert client.request(method, path, headers=auth(ALICE_KEY), json=body).status_code == 403
    assert client.get("/api/v1/emails", headers=auth(ALICE_KEY)).status_code == 200


def test_someone_elses_consent_cant_be_taken(client, providers, sessions):
    """Bob starts a connection and tricks Alice into consenting. Her browser gets the code; he never does."""
    url = start(client, token=BOB)
    answer = back(client, "gmail", *providers.approve(url))
    code = completion(answer)
    assert client.post(f"{ACCOUNTS}/complete", headers=auth(ALICE), json={"code": code}).status_code == 400
    assert count(sessions, EmailAccount) == 0
    # What Bob does know, the state, finishes nothing.
    state = dict(parse_qsl(urlsplit(url).query))["state"]
    assert client.post(f"{ACCOUNTS}/complete", headers=auth(BOB), json={"code": state}).status_code == 400


def test_state_and_code_work_once(client, providers, sessions):
    state, code = providers.approve(start(client))
    finish = completion(back(client, "gmail", state, code))
    assert back(client, "gmail", state, code).status_code == 400
    assert client.post(f"{ACCOUNTS}/complete", headers=auth(ALICE), json={"code": finish}).status_code == 200
    assert client.post(f"{ACCOUNTS}/complete", headers=auth(ALICE), json={"code": finish}).status_code == 400
    assert count(sessions, EmailAccount) == 1 and count(sessions, OAuthRequest) == 0


@pytest.mark.parametrize("params", [{}, {"state": "x"}, {"code": "x"}, {"state": "x", "code": "y"}, {"error": "access_denied", "state": "x"}, {"state": "x" * 201, "code": "y"}])
def test_bad_callbacks(client, providers, params):
    answer = client.get("/api/v1/oauth/gmail/callback", params=params)
    assert answer.status_code in {400, 422} and providers.calls == []


def test_the_callback_shows_nothing_from_the_request(client):
    answer = client.get("/api/v1/oauth/gmail/callback", params={"error": "<script>alert(1)</script>"})
    assert "script" not in answer.text and answer.headers["content-security-policy"].startswith("default-src 'none'")


def test_a_state_belongs_to_its_provider_and_expires(client, providers, sessions):
    state, code = providers.approve(start(client))
    assert back(client, "outlook", state, code).status_code == 400
    with sessions() as session:
        session.execute(update(OAuthRequest).values(expires_at=utcnow() - timedelta(seconds=1)))
        session.commit()
    assert back(client, "gmail", state, code).status_code == 400 and providers.calls == []


def test_an_unreadable_attempt_asks_to_start_again(client, providers, sessions):
    state, code = providers.approve(start(client))
    with sessions() as session:
        session.execute(update(OAuthRequest).values(sealed_verifier="v1.000000000000.x.y"))
        session.commit()
    answer = back(client, "gmail", state, code)
    assert answer.status_code == 400 and "Start again" in answer.text and providers.calls == []


@BOTH
def test_unticked_permission_and_missing_refresh_token(client, providers, sessions, provider):
    providers.gmail_scopes, providers.graph_scopes = "openid email", "openid User.Read"
    assert "Permission to read mail" in back(client, provider, *providers.approve(start(client, provider))).text
    del providers.gmail_scopes, providers.graph_scopes
    from fakes import GMAIL_SCOPES, GRAPH_SCOPES
    providers.gmail_scopes, providers.graph_scopes, providers.give_refresh = GMAIL_SCOPES, GRAPH_SCOPES, False
    assert "lasting permission" in back(client, provider, *providers.approve(start(client, provider))).text
    assert count(sessions, EmailAccount) == 0


def test_provider_failure_during_sign_in(client, providers, sessions):
    state, code = providers.approve(start(client))
    providers.override = lambda request: httpx.Response(500)
    assert back(client, "gmail", state, code).status_code == 502
    assert count(sessions, EmailAccount) == 0


def test_return_page_gets_the_code_after_the_hash(make_client, providers):
    client = make_client(http=ProviderHttp(httpx.MockTransport(providers)), **SETUP, connect_return_url="https://hannah.example/email")
    answer = back(client, "gmail", *providers.approve(start(client)))
    assert answer.status_code == 303 and answer.headers["location"].startswith("https://hannah.example/email#email-connect=") and answer.headers["referrer-policy"] == "no-referrer"


def test_not_set_up(make_client, providers):
    http = ProviderHttp(httpx.MockTransport(providers))
    assert make_client(http=http).post(f"{ACCOUNTS}/gmail/connect", headers=auth(ALICE)).json()["code"] == "provider-not-configured"
    assert make_client(http=http, **{**SETUP, "vault_key": ""}).post(f"{ACCOUNTS}/gmail/connect", headers=auth(ALICE)).json()["code"] == "vault-not-configured"
    assert make_client(http=http).post("/api/v1/webhooks/gmail", json={"message": {"data": ""}}).status_code == 404
    assert make_client(http=http, **SETUP).post(f"{ACCOUNTS}/yahoo/connect", headers=auth(ALICE)).status_code == 422


def test_attempts_dont_pile_up(client, sessions):
    for _ in range(12):
        start(client)
    assert count(sessions, OAuthRequest) == 5


def test_several_mailboxes_and_reconnecting_the_same_one(client, providers, sessions):
    first = connect(client, providers)
    assert connect(client, providers) == first
    second = connect(client, providers, "outlook")
    providers.gmail_owner = {"sub": "g-2", "email": "work@gmail.example"}
    third = connect(client, providers)
    assert len({first, second, third}) == 3 and len(client.get(ACCOUNTS, headers=auth(ALICE)).json()) == 3
    # The same mailbox in another HANNAH account is a separate connection.
    assert connect(client, providers, token=BOB) != third


# ---------- reading ----------
@BOTH
def test_new_messages_are_read_once(client, providers, sessions, worker, provider):
    deliver(providers, provider, "before")
    connect(client, providers, provider)
    run(worker)
    assert [item["subject"] for item in emails(client)] == ["Your statement"]
    deliver(providers, provider, "after")
    make_overdue(sessions)
    run(worker, schedule=True)
    run(worker, schedule=True)
    assert count(sessions, Email) == 2 and {item["processing_status"] for item in emails(client)} == {"analyzed"}
    detail = client.get(f"/api/v1/emails/{emails(client)[0]['id']}", headers=auth(ALICE)).json()
    assert detail["attachments"][0]["filename"] == "invoice.pdf" and detail["attachments"][0]["scan_status"] == "pending" and detail["content_stored"] is True


@BOTH
def test_content_is_sealed(client, providers, sessions, worker, context, provider):
    deliver(providers, provider, "m1")
    connect(client, providers, provider)
    run(worker)
    with sessions() as session:
        row = session.scalar(select(EmailContent))
        assert "Hello" not in row.sealed and "bank" not in row.sealed.lower()
        assert "Hello" in sync.load_content(context, session, row.email_id).html_body
        assert session.scalar(select(EmailAttachment)).provider_reference == ("1" if provider == "gmail" else "att-1")


@BOTH
def test_many_pages(client, providers, sessions, worker, provider):
    providers.page_size = 3
    for number in range(10):
        deliver(providers, provider, f"m{number}")
    connect(client, providers, provider)
    run(worker)
    assert count(sessions, Email) == 10
    for number in range(10, 17):
        deliver(providers, provider, f"m{number}")
    make_overdue(sessions)
    run(worker, schedule=True)
    assert count(sessions, Email) == 17


def test_own_and_already_filtered_messages_are_left_alone(client, providers, sessions, worker):
    connect(client, providers)
    run(worker)
    for label in ("SENT", "DRAFT", "SPAM", "TRASH"):
        providers.deliver_gmail(label, labels=(label,))
    providers.deliver_gmail("archived-by-a-filter", labels=("CATEGORY_UPDATES",))
    make_overdue(sessions)
    run(worker, schedule=True)
    assert count(sessions, Email) == 1


@BOTH
def test_a_deleted_message_is_skipped(client, providers, sessions, worker, provider):
    deliver(providers, provider, "gone")
    connect(client, providers, provider)
    providers.gmail.clear()
    providers.graph.clear()
    run(worker)
    assert count(sessions, Email) == 0
    with sessions() as session:
        assert {job.status for job in session.scalars(select(Job))} == {"completed"}


def test_a_hostile_message_is_still_stored(client, providers, sessions, worker):
    message = gmail_message("m1")
    message["payload"]["headers"] = [{"name": "From", "value": "\x00" + "x" * 90_000}, {"name": "Subject", "value": "s\x00" * 5000}, {"name": "Message-ID", "value": "i" * 20_000}]
    message["payload"]["parts"][1]["filename"] = "../../\x00" + "f" * 5000
    providers.deliver_gmail("m1", **message)
    connect(client, providers)
    run(worker)
    assert count(sessions, Email) == 1


def test_concurrent_fetches_store_one_email(client, providers, sessions, context):
    providers.deliver_gmail("m1")
    account_id = connect(client, providers)
    barrier, problems = threading.Barrier(4), []

    def fetch():
        barrier.wait()
        try:
            sync.fetch_message(context, account_id, "m1")
        except Exception as problem:  # noqa: BLE001 - reported below
            problems.append(problem)

    threads = [threading.Thread(target=fetch) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not problems and count(sessions, Email) == 1


def test_a_crash_before_the_position_is_saved_repeats_and_loses_nothing(client, providers, sessions, worker, context):
    providers.page_size = 2
    for number in range(4):
        providers.deliver_gmail(f"m{number}")
    account_id = connect(client, providers)
    calls = []

    def crash_on_second_page(request):
        if request.url.path.endswith("/messages"):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("power cut")

    providers.override = crash_on_second_page
    with pytest.raises(RuntimeError):
        sync.sync_account(context, account_id)
    assert account(sessions, account_id).sync_cursor is None
    providers.override = None
    run(worker)
    assert count(sessions, Email) == 4


def test_two_syncs_at_once_keep_every_message(client, providers, sessions, worker, context):
    account_id = connect(client, providers)
    run(worker)
    providers.deliver_gmail("m1")
    inner = []

    def interleave(request):
        if request.url.path.endswith("/history") and not inner:
            inner.append(1)
            sync.sync_account(context, account_id)  # another worker finishes first
            providers.deliver_gmail("m2")

    providers.override = interleave
    sync.sync_account(context, account_id)
    providers.override = None
    make_overdue(sessions)
    run(worker, schedule=True)
    assert count(sessions, Email) == 2


# ---------- trouble ----------
@BOTH
def test_an_expired_access_token_is_replaced(client, providers, sessions, worker, context, provider):
    account_id = connect(client, providers, provider)
    run(worker)
    before = account(sessions, account_id).encrypted_refresh_token
    providers.expire_access_tokens()
    deliver(providers, provider, "m1")
    make_overdue(sessions)
    run(worker, schedule=True)
    assert count(sessions, Email) == 1
    # Microsoft's replacement is kept; Google's stays.
    assert (account(sessions, account_id).encrypted_refresh_token != before) is (provider == "outlook")


def test_a_token_about_to_expire_is_replaced_first(client, providers, sessions, context):
    account_id = connect(client, providers)
    with sessions() as session:
        session.execute(update(EmailAccount).values(token_expiry=utcnow() + timedelta(minutes=1)))
        session.commit()
    providers.calls.clear()
    sync.sync_account(context, account_id)
    assert providers.calls[0].url.path == "/token"


@BOTH
def test_withdrawn_permission_stops_and_reconnecting_resumes(client, providers, sessions, worker, provider):
    account_id = connect(client, providers, provider)
    run(worker)
    deliver(providers, provider, "m1")
    make_overdue(sessions)
    worker.schedule()
    providers.end_grant()
    run(worker)
    assert account(sessions, account_id).connection_status == "reauthorization_required"
    shown = client.get(f"{ACCOUNTS}/{account_id}", headers=auth(ALICE)).json()
    assert shown["connection_status"] == "reauthorization_required" and shown["last_error"]
    assert client.post(f"{ACCOUNTS}/{account_id}/sync", headers=auth(ALICE)).status_code == 409
    log = [item["action"] for item in client.get("/api/v1/audit-logs", headers=auth(ALICE)).json()]
    assert log.count("account.reauthorization_required") == 1
    calls = len(providers.calls)
    run(worker, schedule=True)
    assert len(providers.calls) == calls  # nothing is tried meanwhile
    assert connect(client, providers, provider) == account_id
    run(worker, schedule=True)
    assert count(sessions, Email) == 1


def test_fetches_wait_for_the_person_and_then_run(client, providers, sessions, worker, context):
    providers.deliver_gmail("m1")
    account_id = connect(client, providers)
    sync.sync_account(context, account_id)
    providers.end_grant()
    with sessions() as session:
        session.execute(update(EmailAccount).values(encrypted_access_token=None))
        session.execute(update(Job).where(Job.kind == "sync").values(status="completed"))
        session.commit()
    run(worker)
    with sessions() as session:
        waiting = session.scalar(select(Job).where(Job.kind == "fetch"))
        assert waiting.status == "queued" and waiting.run_at > utcnow()
    connect(client, providers)
    run(worker)
    assert count(sessions, Email) == 1


def test_a_wrong_client_setup_isnt_blamed_on_the_person(client, providers, sessions, worker):
    account_id = connect(client, providers)
    run(worker)
    providers.expire_access_tokens()
    providers.override = lambda request: httpx.Response(401, json={"error": "invalid_client"}) if request.url.path == "/token" else None
    make_overdue(sessions)
    run(worker, schedule=True)
    assert account(sessions, account_id).connection_status == "connected"


def test_losing_a_refresh_race_uses_the_winners_token(client, providers, sessions, context):
    account_id = connect(client, providers, "outlook")
    providers.expire_access_tokens()
    raced = []

    def other_worker_first(request):
        if request.url.path.endswith("/token") and not raced:
            raced.append(1)
            context.mailbox(account_id, "outlook")._token(True)
            return httpx.Response(400, json={"error": "invalid_grant"})

    providers.override = other_worker_first
    assert providers.access_tokens.get(context.mailbox(account_id, "outlook")._token(True)) == "outlook"
    assert account(sessions, account_id).connection_status == "connected"


def test_a_lost_vault_key_asks_to_connect_again(client, providers, sessions, context):
    account_id = connect(client, providers)
    with sessions() as session:
        session.execute(update(EmailAccount).values(encrypted_refresh_token="v1.gone.x.y", encrypted_access_token="v1.gone.x.y"))
        session.commit()
    from hannah_email_security.providers.http import ReauthorizationRequired
    with pytest.raises(ReauthorizationRequired):
        sync.sync_account(context, account_id)
    assert account(sessions, account_id).connection_status == "reauthorization_required"


@BOTH
def test_rate_limits_wait_as_long_as_the_provider_says(client, providers, sessions, worker, provider):
    deliver(providers, provider, "m1")
    account_id = connect(client, providers, provider)
    providers.override = lambda request: error(429, "rateLimitExceeded", **{"retry-after": "900"}) if "oauth" not in request.url.path else None
    run(worker)
    with sessions() as session:
        job = session.scalar(select(Job).where(Job.kind == "sync"))
        assert job.status == "queued" and timedelta(minutes=14) < job.run_at - utcnow() <= timedelta(minutes=15)
    # Polling doesn't jump the queue.
    calls = len(providers.calls)
    run(worker, schedule=True)
    assert [request for request in providers.calls[calls:] if "subscriptions" not in request.url.path and "watch" not in request.url.path] == []
    providers.override = None
    with sessions() as session:
        make_due(session)
    run(worker)
    assert count(sessions, Email) == 1 and account(sessions, account_id).last_error is None


@BOTH
def test_a_network_outage_loses_nothing_and_is_shown(client, providers, sessions, worker, provider):
    account_id = connect(client, providers, provider)
    run(worker)
    deliver(providers, provider, "m1")

    def down(request):
        raise httpx.ConnectTimeout("down", request=request)

    providers.override = down
    make_overdue(sessions)
    run(worker, schedule=True)
    assert "can't be reached" in account(sessions, account_id).last_error and account(sessions, account_id).connection_status == "connected"
    providers.override = None
    with sessions() as session:
        make_due(session)
    run(worker)
    assert count(sessions, Email) == 1 and account(sessions, account_id).last_error is None


def test_a_long_outage_doesnt_give_up_on_a_message_for_a_day(client, providers, sessions, worker, context):
    providers.deliver_gmail("m1")
    account_id = connect(client, providers)
    sync.sync_account(context, account_id)
    with sessions() as session:
        job = session.scalar(select(Job).where(Job.kind == "fetch"))
        assert job.max_attempts == sync.FETCH_ATTEMPTS
    waited = sum(min(3600, 2 ** attempt * 5) * 0.8 for attempt in range(1, sync.FETCH_ATTEMPTS))
    assert waited > 24 * 3600


def test_a_message_that_cant_be_read_is_shown_not_forgotten(client, providers, sessions, worker):
    providers.deliver_gmail("m1")
    account_id = connect(client, providers)
    providers.override = lambda request: error(400, "failedPrecondition") if "/messages/m1" in request.url.path else None
    run(worker)
    assert client.get(f"{ACCOUNTS}/{account_id}", headers=auth(ALICE)).json()["messages_not_read"] == 1
    assert "email.not_read" in [item["action"] for item in client.get("/api/v1/audit-logs", headers=auth(ALICE)).json()]
    providers.override = None
    connect(client, providers)
    run(worker)
    assert count(sessions, Email) == 1


@BOTH
def test_an_expired_position_catches_up(client, providers, sessions, worker, provider):
    account_id = connect(client, providers, provider)
    run(worker)
    deliver(providers, provider, "m1")
    providers.oldest_history, providers.delta_expired = 10_000, True
    make_overdue(sessions)
    run(worker, schedule=True)
    assert count(sessions, Email) == 1
    assert "sync.position_expired" in [item["action"] for item in client.get("/api/v1/audit-logs", headers=auth(ALICE)).json()]
    providers.oldest_history, providers.delta_expired = 0, False
    deliver(providers, provider, "m2")
    make_overdue(sessions)
    run(worker, schedule=True)
    assert count(sessions, Email) == 2 and account(sessions, account_id).sync_cursor


def test_a_damaged_position_doesnt_stop_a_mailbox(client, providers, sessions, worker):
    connect(client, providers)
    run(worker)
    providers.deliver_gmail("m1")
    providers.override = lambda request: error(400, "invalidArgument") if request.url.path.endswith("/history") else None
    make_overdue(sessions)
    run(worker, schedule=True)
    assert count(sessions, Email) == 1


def test_a_bounded_catch_up_says_so(client, providers, sessions, worker, monkeypatch):
    monkeypatch.setattr("hannah_email_security.providers.gmail.MAX_BACKFILL", 2)
    providers.page_size = 2
    for number in range(5):
        providers.deliver_gmail(f"m{number}")
    connect(client, providers)
    run(worker)
    assert count(sessions, Email) == 2
    assert "sync.truncated" in [item["action"] for item in client.get("/api/v1/audit-logs", headers=auth(ALICE)).json()]


@pytest.mark.parametrize("link", ["https://evil.example/v1.0/me", "http://graph.microsoft.com/v1.0/x", "https://graph.microsoft.com@evil.example/"])
def test_a_forged_next_page_never_gets_the_token(client, providers, sessions, worker, link):
    connect(client, providers, "outlook")
    providers.override = lambda request: httpx.Response(200, json={"value": [], "@odata.nextLink": link}) if request.url.path.endswith("/delta") else None
    run(worker)
    assert all(request.url.host in {"graph.microsoft.com", "login.microsoftonline.com"} for request in providers.calls)


# ---------- push ----------
def run_push(worker):
    worker.schedule()
    run(worker)


@BOTH
def test_a_channel_is_opened_and_renewed(client, providers, sessions, worker, provider):
    account_id = connect(client, providers, provider)
    run_push(worker)
    with sessions() as session:
        row = session.get(MailSubscription, account_id)
        assert row.status == "active" and row.expires_at > row.renew_at > utcnow()
        if provider == "outlook":
            assert providers.subscriptions[row.channel_id]["clientState"] not in (row.client_state_hash, "")
        session.execute(update(MailSubscription).values(renew_at=utcnow()))
        session.execute(update(Job).where(Job.kind == "push").values(idempotency_key="older"))
        session.commit()
    run_push(worker)
    with sessions() as session:
        assert session.get(MailSubscription, account_id).renew_at > utcnow()
    assert providers.watching if provider == "gmail" else len(providers.subscriptions) == 1
    assert client.get(f"{ACCOUNTS}/{account_id}", headers=auth(ALICE)).json()["push"] == "active"


def test_an_expired_outlook_subscription_is_replaced_and_missed_mail_read(client, providers, sessions, worker):
    account_id = connect(client, providers, "outlook")
    run_push(worker)
    providers.subscriptions.clear()
    providers.deliver_graph("missed")
    with sessions() as session:
        session.execute(update(MailSubscription).values(renew_at=utcnow()))
        session.execute(update(Job).where(Job.kind == "push").values(idempotency_key="older"))
        session.commit()
    run_push(worker)
    assert len(providers.subscriptions) == 1 and count(sessions, Email) == 1
    with sessions() as session:
        assert session.get(MailSubscription, account_id).status == "active"


def test_a_refused_channel_leaves_polling_working(client, providers, sessions, worker):
    account_id = connect(client, providers, "outlook")
    providers.override = lambda request: httpx.Response(400, json={"error": {"code": "ValidationError"}}) if request.url.path == "/v1.0/subscriptions" else None
    run_push(worker)
    assert client.get(f"{ACCOUNTS}/{account_id}", headers=auth(ALICE)).json()["push"] == "failed"
    providers.deliver_graph("m1")
    make_overdue(sessions)
    run_push(worker)
    assert count(sessions, Email) == 1


def test_no_channel_without_setup(make_client, providers):
    client = make_client(http=ProviderHttp(httpx.MockTransport(providers)), **{**SETUP, "public_url": "http://localhost:8100", "gmail_pubsub_topic": ""})
    connect(client, providers)
    connect(client, providers, "outlook")
    run_push(Worker(client.app.state.context))
    assert not providers.watching and not providers.subscriptions


def notify_outlook(client, providers, **changes):
    body = {"subscriptionId": "sub-1", "clientState": providers.subscriptions["sub-1"]["clientState"], "changeType": "created", "resource": "Users/x/Messages/evil", **changes}
    return client.post("/api/v1/webhooks/outlook", json={"value": [body]})


def waiting_syncs(sessions) -> int:
    with sessions() as session:
        return session.scalar(select(func.count()).select_from(Job).where(Job.kind == "sync", Job.status == "queued"))


def test_outlook_notifications(client, providers, sessions, worker):
    connect(client, providers, "outlook")
    run_push(worker)
    assert waiting_syncs(sessions) == 0
    for forged in ({"clientState": "wrong"}, {"clientState": ""}, {"subscriptionId": "sub-9"}, {"subscriptionId": ""}):
        assert notify_outlook(client, providers, **forged).status_code == 202  # and nothing is revealed
    assert waiting_syncs(sessions) == 0
    providers.deliver_graph("m1")
    for _ in range(3):  # delivered three times
        assert notify_outlook(client, providers).status_code == 202
    assert waiting_syncs(sessions) == 1
    run(worker)
    assert count(sessions, Email) == 1


def test_outlook_lifecycle(client, providers, sessions, worker):
    account_id = connect(client, providers, "outlook")
    run_push(worker)
    assert notify_outlook(client, providers, lifecycleEvent="missed").status_code == 202 and waiting_syncs(sessions) == 1
    notify_outlook(client, providers, lifecycleEvent="subscriptionRemoved")
    with sessions() as session:
        row = session.get(MailSubscription, account_id)
        assert row.status == "failed" and row.renew_at <= utcnow()


def test_outlook_validation_is_plain_text(client):
    answer = client.post("/api/v1/webhooks/outlook", params={"validationToken": "<script>x</script> a+b"})
    assert answer.status_code == 200 and answer.text == "<script>x</script> a+b"
    assert answer.headers["content-type"].startswith("text/plain") and answer.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("content", [b"", b"x", b"[]", b'{"value": 1}', b'{"value": [{}]}', json.dumps({"value": [{"subscriptionId": "s" * 300}]}).encode()])
def test_malformed_outlook_notifications(client, content):
    assert client.post("/api/v1/webhooks/outlook", content=content).status_code == 422


KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwk() -> dict:
    return {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())), "kid": "k1", "alg": "RS256", "use": "sig"}


def push_token(key=KEY, kid="k1", algorithm="RS256", **claims) -> str:
    now = int(time.time())
    return jwt.encode({"iss": "https://accounts.google.com", "aud": SETUP["gmail_push_audience"], "email": SERVICE_ACCOUNT, "email_verified": True, "iat": now, "exp": now + 600, **claims}, key, algorithm=algorithm, headers={"kid": kid})


def notify_gmail(client, token, address="Alice@gmail.example", **body):
    data = base64.b64encode(json.dumps({"emailAddress": address, "historyId": 1}).encode()).decode()
    return client.post("/api/v1/webhooks/gmail", json={"message": {"data": data, "messageId": "1"}, "subscription": "s", **body}, headers={"Authorization": f"Bearer {token}"})


def test_gmail_notifications(client, providers, sessions, worker):
    providers.jwks = {"keys": [jwk()]}
    connect(client, providers)
    run_push(worker)
    providers.deliver_gmail("m1")
    for _ in range(3):
        assert notify_gmail(client, push_token()).status_code == 204
    assert waiting_syncs(sessions) == 1
    run(worker)
    assert count(sessions, Email) == 1
    assert notify_gmail(client, push_token(), address="stranger@gmail.example").status_code == 204
    assert notify_gmail(client, push_token(), message={"data": "!!!"}).status_code == 204
    assert waiting_syncs(sessions) == 0


@pytest.mark.parametrize("make", [
    lambda: "", lambda: "x.y.z", lambda: push_token(OTHER_KEY), lambda: push_token(kid="unknown"), lambda: push_token(aud="https://other.example"), lambda: push_token(iss="https://evil.example"),
    lambda: push_token(email="someone@else.iam.gserviceaccount.com"), lambda: push_token(email_verified=False), lambda: push_token(email_verified="true"), lambda: push_token(exp=int(time.time()) - 120),
    lambda: push_token("secret" * 10, algorithm="HS256"), lambda: jwt.encode({"aud": SETUP["gmail_push_audience"]}, "", algorithm="none"),
])
def test_forged_gmail_notifications(client, providers, sessions, worker, make):
    providers.jwks = {"keys": [jwk()]}
    connect(client, providers)
    run_push(worker)
    assert notify_gmail(client, make()).status_code == 401
    assert waiting_syncs(sessions) == 0


def test_googles_keys_are_asked_for_rarely(client, providers):
    providers.jwks = {"keys": [jwk()]}
    for number in range(20):
        notify_gmail(client, push_token(kid=f"made-up-{number}"))
    assert providers.count("/oauth2/v3/certs") == 1


def test_gmail_notification_when_keys_cant_be_loaded(client, providers):
    providers.override = lambda request: httpx.Response(500)
    assert notify_gmail(client, push_token()).status_code == 503


# ---------- disconnecting, isolation, retention ----------
@BOTH
def test_disconnecting_removes_everything_but_the_audit_log(client, providers, sessions, worker, provider):
    deliver(providers, provider, "m1")
    account_id = connect(client, providers, provider)
    run_push(worker)
    answer = client.delete(f"{ACCOUNTS}/{account_id}", headers=auth(ALICE)).json()
    assert answer["disconnected"] is True and answer["provider_access_revoked"] is (provider == "gmail") and ("note" in answer) is (provider == "outlook")
    assert not providers.watching and not providers.subscriptions and len(providers.revoked) == (provider == "gmail")
    for model in (EmailAccount, Email, EmailContent, EmailAttachment, MailSubscription):
        assert count(sessions, model) == 0
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Job).where(Job.idempotency_key.startswith(account_id))) == 0
    assert client.get("/api/v1/audit-logs", headers=auth(ALICE)).json()[0]["action"] == "account.disconnected"
    assert client.get(f"{ACCOUNTS}/{account_id}", headers=auth(ALICE)).status_code == 404


def test_disconnecting_works_when_the_provider_is_down(client, providers, sessions):
    account_id = connect(client, providers)
    providers.override = lambda request: httpx.Response(503)
    answer = client.delete(f"{ACCOUNTS}/{account_id}", headers=auth(ALICE))
    assert answer.status_code == 200 and answer.json()["provider_access_revoked"] is False and count(sessions, EmailAccount) == 0


def test_work_already_running_for_a_disconnected_mailbox_ends_quietly(client, providers, sessions, worker, context):
    providers.deliver_gmail("m1")
    account_id = connect(client, providers)

    def disconnect_meanwhile(request):
        if request.url.path.endswith("/messages/m1") and count(sessions, EmailAccount):
            providers.override = None
            assert client.delete(f"{ACCOUNTS}/{account_id}", headers=auth(ALICE)).status_code == 200
            return httpx.Response(200, json=providers.gmail["m1"])

    providers.override = disconnect_meanwhile
    run(worker)
    assert count(sessions, Email) == 0
    with sessions() as session:
        assert {job.status for job in session.scalars(select(Job).where(Job.kind == "fetch"))} <= {"completed"}


def test_people_cant_see_or_touch_each_others_mail(client, providers, sessions, worker):
    providers.deliver_gmail("m1")
    account_id = connect(client, providers)
    run(worker)
    email_id = emails(client)[0]["id"]
    assert emails(client, BOB) == [] and emails(client, BOB, account_id=account_id) == []
    for method, path in (("GET", f"/api/v1/emails/{email_id}"), ("GET", f"{ACCOUNTS}/{account_id}"), ("POST", f"{ACCOUNTS}/{account_id}/sync"), ("DELETE", f"{ACCOUNTS}/{account_id}")):
        assert client.request(method, path, headers=auth(BOB)).status_code == 404
    assert count(sessions, EmailAccount) == 1


def test_paging_with_equal_times(client, providers, sessions, worker):
    for number in range(5):
        providers.deliver_gmail(f"m{number}")
    connect(client, providers)
    run(worker)
    seen, page = [], emails(client, limit=2)
    while page:
        seen += [item["id"] for item in page]
        page = emails(client, limit=2, before=page[-1]["received_at"], before_id=page[-1]["id"])
    assert len(seen) == len(set(seen)) == 5


def never_analyzed(sessions):
    with sessions() as session:
        session.execute(update(Email).values(processing_status="pending"))
        session.commit()


def test_retention(client, providers, sessions, worker, context):
    providers.deliver_gmail("m1")
    connect(client, providers)
    run(worker)
    never_analyzed(sessions)
    now = utcnow()
    assert retention.purge(context, now + timedelta(days=6))["content"] == 0
    assert retention.purge(context, now + timedelta(days=8))["content"] == 1
    (item,) = emails(client)
    # Never checked, and now it can't be: it must not look safe.
    assert item["processing_status"] == "failed"
    assert client.get(f"/api/v1/emails/{item['id']}", headers=auth(ALICE)).json()["content_stored"] is False
    assert count(sessions, AuditLog) > 0
    removed = retention.purge(context, now + timedelta(days=731))
    assert removed["audit"] > 0 and removed["jobs"] > 0 and count(sessions, AuditLog) == 0


def test_retention_follows_each_persons_setting(client, providers, sessions, worker, context):
    providers.deliver_gmail("m1")
    connect(client, providers)
    connect(client, providers, token=BOB)
    run(worker)
    never_analyzed(sessions)
    client.patch("/api/v1/settings/security", headers=auth(ALICE), json={"retention_settings": {"email_content_days": 0}})
    assert retention.purge(context, utcnow() + timedelta(hours=23))["content"] == 0
    assert retention.purge(context, utcnow() + timedelta(hours=25))["content"] == 1
    assert emails(client, BOB)[0]["processing_status"] == "pending"


# ---------- the worker ----------
def test_the_worker_survives_unexpected_errors_and_keeps_going(client, providers, sessions, worker):
    providers.deliver_gmail("bad", id="bad", payload={})
    providers.deliver_gmail("good")
    connect(client, providers)
    original = worker._handlers[sync.FETCH]

    def broken(payload):
        if payload["message_id"] == "bad":
            raise KeyError("my PIN is 4321")
        original(payload)

    worker._handlers[sync.FETCH] = broken
    run(worker)
    assert count(sessions, Email) == 1
    with sessions() as session:
        job = session.scalar(select(Job).where(Job.kind == "fetch", Job.status == "queued"))
        assert job.last_error == "KeyError"


def test_scheduling_twice_queues_once(client, providers, sessions, worker):
    connect(client, providers)
    worker.schedule()
    before = count(sessions, Job)
    worker.schedule()
    assert count(sessions, Job) == before


def test_a_long_job_keeps_its_lease(client, providers, sessions, worker, monkeypatch):
    monkeypatch.setattr("hannah_email_security.worker._HEARTBEAT_SECONDS", 0.05)
    connect(client, providers)
    seen = []

    def slow(payload):
        with sessions() as session:
            first = session.scalar(select(Job.lease_expires_at).where(Job.status == "running"))
        time.sleep(0.5)
        with sessions() as session:
            seen.append(session.scalar(select(Job.lease_expires_at).where(Job.status == "running")) > first)

    worker._handlers[sync.SYNC] = slow
    run(worker)
    assert seen == [True]


def test_the_worker_stops_when_told(worker):
    stop = threading.Event()
    thread = threading.Thread(target=worker.run, args=(stop,))
    thread.start()
    stop.set()
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_no_tokens_in_jobs_or_audit(client, providers, sessions, worker):
    providers.deliver_gmail("m1")
    connect(client, providers)
    run_push(worker)
    with sessions() as session:
        text = " ".join(f"{row.payload}{row.last_error}{row.idempotency_key}" for row in session.scalars(select(Job))) + " ".join(str(row.detail) for row in session.scalars(select(AuditLog)))
    assert "access-" not in text and "refresh-" not in text and "Hello" not in text


def test_deleting_a_person_deletes_their_mail(client, providers, sessions, worker):
    providers.deliver_gmail("m1")
    connect(client, providers)
    run_push(worker)
    with sessions() as session:
        session.delete(session.get(User, "alice"))
        session.commit()
    for model in (EmailAccount, Email, EmailContent, MailSubscription, UserSecuritySettings):
        assert count(sessions, model) == 0
    run(worker)  # its waiting jobs end quietly


def test_both_adapters_offer_what_the_interface_needs():
    from hannah_email_security.interfaces.ports import MailProvider
    from hannah_email_security.providers.gmail import GmailClient
    from hannah_email_security.providers.outlook import OutlookClient
    needed = {name for name in vars(MailProvider) if not name.startswith("_")}
    for adapter in (GmailClient, OutlookClient):
        assert needed <= set(dir(adapter))
    assert {GmailClient.provider, OutlookClient.provider} == set(Provider)
    assert queue.LEASE > timedelta(seconds=20)
