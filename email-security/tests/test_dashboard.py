# ruff: noqa: PLC0414 - fixtures of other test files are used here
"""What the security dashboard reads: figures, trends, scanners, links and set-up, each only the caller's own."""
from __future__ import annotations

from datetime import timedelta

from conftest import ALICE, ALICE_KEY, BOB, auth
from sqlalchemy import update
from test_mailboxes import client as client
from test_mailboxes import context as context
from test_mailboxes import emails, run
from test_mailboxes import providers as providers
from test_response import connect, deliver, held
from test_response import fake_model as fake_model
from test_response import worker as worker

from hannah_email_security.db.models import Email, EmailUrl, utcnow


def get(client, path, token=ALICE, **params):
    answer = client.get(f"/api/v1{path}", headers=auth(token), params=params)
    assert answer.status_code == 200, answer.text
    return answer.json()


def three_kinds(client, providers, worker, fake_model):
    """A confirmed phishing email, an ordinary one, and one released as not a threat."""
    deliver(providers, "gmail", "bad")
    deliver(providers, "gmail", "mistake")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    fake_model.answer = {"reasons": ["fine"], "classification": "legitimate", "confidence": 0.95}
    providers.deliver_gmail("fine")


def test_overview_counts_each_email_once_by_its_latest_analysis(client, providers, sessions, worker, fake_model):
    three_kinds(client, providers, worker, fake_model)
    first = get(client, "/analytics/overview")
    assert first["analyzed"] == 2 and first["phishing"] == 2 and first["quarantined"] == 2 and first["accounts"] == 1 and first["accounts_needing_attention"] == 0
    mistake = next(row for row in held(sessions) if row.email_id == next(item["id"] for item in emails(client) if True))
    client.post(f"/api/v1/quarantine/{mistake.id}/release", headers=auth(ALICE), json={"not_a_threat": True})
    # The same email analyzed again counts once.
    client.post(f"/api/v1/emails/{mistake.email_id}/analyze", headers=auth(ALICE))
    run(worker)
    after = get(client, "/analytics/overview")
    assert after["analyzed"] == 2 and after["quarantined"] == 1 and after["false_positive_reports"] == 1
    assert after["blocked_indicators"] == 0  # the automatic block ended with the release
    assert get(client, "/analytics/overview", BOB)["analyzed"] == 0


def test_pending_reviews(client, providers, sessions, worker, fake_model):
    fake_model.answer = {"reasons": ["unsure"], "classification": "suspicious", "confidence": 0.5}
    providers.deliver_gmail("m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    assert get(client, "/analytics/overview")["pending_reviews"] == 1
    (alert,) = get(client, "/alerts")
    client.post(f"/api/v1/alerts/{alert['id']}/acknowledge", headers=auth(ALICE))
    assert get(client, "/analytics/overview")["pending_reviews"] == 0


def test_trends_put_each_email_on_its_day(client, providers, sessions, worker, fake_model):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    with sessions() as session:
        session.execute(update(Email).values(created_at=utcnow() - timedelta(days=2)))
        session.commit()
    days = get(client, "/analytics/threat-trends", days=7)
    assert len(days) == 7 and days[-1]["day"] == utcnow().date().isoformat()
    assert [day["threats"] for day in days] == [0, 0, 0, 0, 1, 0, 0]
    assert get(client, "/analytics/threat-trends", days=1)[0]["analyzed"] == 0
    assert client.get("/api/v1/analytics/threat-trends", headers=auth(ALICE), params={"days": 366}).status_code == 422


def test_attachments_and_their_scans(client, providers, worker):
    providers.deliver_gmail("m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    (item,) = get(client, "/attachments")
    assert item["filename"] == "invoice.pdf" and item["scan_status"] in {"pending", "error", "unsupported"} and item["sender_email"] == "support@bank.example"
    assert get(client, "/attachments", status="malicious") == [] and get(client, "/attachments", BOB) == []


def test_link_domains_never_their_addresses(client, providers, sessions, worker):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    with sessions() as session:
        session.execute(update(EmailUrl).values(reputation="malicious", threat_status="malicious"))
        session.commit()
    domain = next(item for item in get(client, "/urls") if item["domain"] == "paypa1.com")
    assert domain == {**domain, "domain": "paypa1.com", "links": 1, "emails": 1, "worst_reputation": "malicious", "worst_status": "malicious"}
    assert "login" not in str(get(client, "/urls")) and get(client, "/urls", BOB) == []


def test_set_up_shows_names_never_secrets(make_client):
    client = make_client(virustotal_api_key="vt-secret-value", ollama_url="", clamav_address="127.0.0.1:9", public_url="https://mail.example", google_client_id="g", google_client_secret="gs")
    found = {item["name"]: item for item in get(client, "/integrations/status")}
    assert found["VirusTotal"]["configured"] and not found["URLhaus"]["configured"] and found["Gmail"]["configured"] and not found["Outlook"]["configured"]
    assert found["ClamAV"]["note"] == "Not reachable" and found["Local model"]["note"] == "Fixed checks only"
    text = str(found)
    assert "vt-secret-value" not in text and "127.0.0.1" not in text and "gs" not in [item["note"] for item in found.values()]


def test_a_developer_key_can_read_the_dashboard(client):
    for path in ("/analytics/overview", "/analytics/threat-trends", "/attachments", "/urls", "/integrations/status"):
        assert client.get(f"/api/v1{path}", headers=auth(ALICE_KEY)).status_code == 200
        assert client.get(f"/api/v1{path}").status_code == 401


def test_no_answer_shows_a_code_from_a_subject(client, providers, sessions, worker, fake_model):
    """A subject can carry a one-time code. The person sees what kind of email it is, never the code."""
    deliver(providers, "gmail", "bad")
    providers.deliver_gmail("m1")  # one with an attachment
    connect(client, providers, "gmail", protection=True)
    run(worker)
    with sessions() as session:
        session.execute(update(Email).values(subject="Your verification code is 482913"))
        session.commit()
    listed = emails(client)
    bad = next(item for item in listed if item["classification"] == "phishing")
    answers = {"emails": listed, "email": get(client, f"/emails/{bad['id']}"), "threats": get(client, "/threats"), "threat": get(client, f"/threats/{bad['id']}"),
               "quarantine": get(client, "/quarantine"), "attachments": get(client, "/attachments"), "alerts": get(client, "/alerts", state="all")}
    assert {item["subject"] for item in listed} == {"Your verification code is [hidden]"}
    for name, answer in answers.items():
        assert "482913" not in str(answer), name
        assert "[hidden]" in str(answer), name
