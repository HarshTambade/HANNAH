# ruff: noqa: PLC0414 - fixtures of test_mailboxes are used here
"""What happens to an analyzed email, against simulated Gmail and Outlook mailboxes, and what a person can undo."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
from conftest import ALICE, ALICE_KEY, BOB, auth
from fakes import gmail_message, graph_message
from sqlalchemy import func, select, update
from test_analysis import FakeOllama, classifier
from test_mailboxes import ACCOUNTS, back, completion, emails, run
from test_mailboxes import client as client
from test_mailboxes import context as context
from test_mailboxes import providers as providers

from hannah_email_security.analysis import decision
from hannah_email_security.db.models import Email, EmailAccount, EmailAnalysis, QuarantinedEmail, SecurityAction, SecurityAlert, SenderReputation, ThreatIndicator, utcnow
from hannah_email_security.domain.enums import Classification, IndicatorType
from hannah_email_security.services import blocklist, response
from hannah_email_security.worker import Worker

SETTINGS = "/api/v1/settings/security"


def connect(client, providers, provider="gmail", token=ALICE, **features) -> str:
    url = client.post(f"{ACCOUNTS}/{provider}/connect", headers=auth(token), json=features).json()["authorization_url"]
    code = completion(back(client, provider, *providers.approve(url)))
    answer = client.post(f"{ACCOUNTS}/complete", headers=auth(token), json={"code": code})
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


@pytest.fixture
def fake_model():
    return FakeOllama({"reasons": ["Looks like phishing."], "classification": "phishing", "confidence": 0.95})


@pytest.fixture
def worker(context, fake_model):
    return Worker(replace(context, classifier=classifier(fake_model)))


PHISH = {"spf": "fail", "dmarc": "fail"}


def phishing(message_id: str, sender="PayPal <service@paypa1.com>", **extra) -> dict:
    """A message every check agrees is phishing: look-alike sender and link, a password request."""
    message = gmail_message(message_id)
    headers = [{"name": "From", "value": sender}, {"name": "Subject", "value": "Your account is limited"}, {"name": "To", "value": "alice@gmail.example"}]
    message["payload"]["headers"] = headers
    message["payload"]["parts"] = [{"mimeType": "text/html", "partId": "0", "body": {"data": __import__("fakes").b64("<p>Verify your account now: <a href='https://paypa1.com/login'>https://www.paypal.com/login</a></p>")}}]
    return {**message, **extra}


def graph_phishing(message_id: str, sender="service@paypa1.com") -> dict:
    return graph_message(message_id, **{"from": {"emailAddress": {"name": "PayPal", "address": sender}}, "replyTo": [], "attachments": [], "subject": "Your account is limited",
                                        "body": {"contentType": "html", "content": "<p>Verify your account now: <a href='https://paypa1.com/login'>https://www.paypal.com/login</a></p>"}})


def deliver(providers, provider, message_id, **options):
    if provider == "gmail":
        providers.deliver_gmail(message_id, **phishing(message_id, **options))
    else:
        providers.deliver_graph(message_id, **graph_phishing(message_id, **options))


def held(sessions):
    with sessions() as session:
        return session.scalars(select(QuarantinedEmail)).all()


def actions(sessions, kind=None):
    with sessions() as session:
        query = select(SecurityAction)
        return session.scalars(query.where(SecurityAction.action_type == kind) if kind else query).all()


def in_inbox(providers, provider, message_id) -> bool:
    return "INBOX" in providers.labels_of(message_id) if provider == "gmail" else providers.message_folder.get(message_id, "inbox-id") == "inbox-id"


BOTH = pytest.mark.parametrize("provider", ["gmail", "outlook"])


# ---------- permission ----------
@BOTH
def test_protection_asks_for_more_and_only_when_turned_on(client, provider):
    def scopes(**features):
        url = client.post(f"{ACCOUNTS}/{provider}/connect", headers=auth(ALICE), json=features).json()["authorization_url"]
        return set(dict(parse_qsl(urlsplit(url).query))["scope"].split())

    plain, protected, filters = scopes(), scopes(protection=True), scopes(filters=True)
    assert plain < protected < filters
    assert {"https://www.googleapis.com/auth/gmail.modify"} == protected - plain if provider == "gmail" else {"Mail.ReadWrite"} == protected - plain
    assert all("send" not in scope.lower() and "delete" not in scope.lower() for scope in filters)
    assert client.post(f"{ACCOUNTS}/{provider}/connect", headers=auth(ALICE), json={"protection": "yes"}).status_code == 422


@BOTH
def test_read_only_mailboxes_are_only_flagged_in_hannah(client, providers, sessions, worker, provider):
    deliver(providers, provider, "m1")
    account_id = connect(client, providers, provider)
    assert client.get(f"{ACCOUNTS}/{account_id}", headers=auth(ALICE)).json()["protection"] is False
    run(worker)
    assert emails(client)[0]["recommended_action"] == "quarantine" and in_inbox(providers, provider, "m1")
    assert held(sessions) == [] and actions(sessions, "quarantine")[0].action_status == "failed"
    with sessions() as session:
        alert = session.scalar(select(SecurityAlert))
        assert alert.severity == "high" and "Turn on protection" in alert.description
    assert not [call for call in providers.calls if call.method in {"POST", "PATCH"} and "token" not in call.url.path and "oauth" not in call.url.path]


# ---------- automatic quarantine ----------
@BOTH
def test_a_confirmed_threat_is_quarantined_and_verified(client, providers, sessions, worker, provider):
    deliver(providers, provider, "m1")
    connect(client, providers, provider, protection=True)
    run(worker)
    assert not in_inbox(providers, provider, "m1")
    (row,) = held(sessions)
    assert row.quarantine_status == "quarantined" and row.kind == "automatic" and row.provider_reference
    assert [item.action_status for item in actions(sessions, "quarantine")] == ["completed"]
    listed = client.get("/api/v1/quarantine", headers=auth(ALICE)).json()
    assert [item["subject"] for item in listed] == ["Your account is limited"]
    threat = client.get(f"/api/v1/threats/{row.email_id}", headers=auth(ALICE)).json()
    assert threat["quarantine"]["quarantine_status"] == "quarantined" and threat["analysis"]["recommended_action"] == "quarantine" and {"quarantine"} <= {item["action_type"] for item in threat["actions"]}
    log = [item["action"] for item in client.get("/api/v1/audit-logs", headers=auth(ALICE)).json()]
    assert "email.quarantine" in log


@BOTH
def test_release_puts_back_exactly_what_was_there(client, providers, sessions, worker, provider):
    deliver(providers, provider, "m1")
    connect(client, providers, provider, protection=True)
    if provider == "gmail":
        providers.labels_of("m1")[:] = ["INBOX", "IMPORTANT", "Label_custom"]  # read, important, one of the person's own labels
    run(worker)
    (row,) = held(sessions)
    answer = client.post(f"/api/v1/quarantine/{row.id}/release", headers=auth(ALICE), json={"not_a_threat": True})
    assert answer.status_code == 200 and answer.json()["quarantine_status"] == "released"
    assert in_inbox(providers, provider, "m1")
    if provider == "gmail":
        assert sorted(providers.labels_of("m1")) == sorted(["INBOX", "IMPORTANT", "Label_custom"])
    assert client.post(f"/api/v1/quarantine/{row.id}/release", headers=auth(ALICE)).status_code == 409
    with sessions() as session:
        assert session.scalar(select(SenderReputation.trust_status)) == "trusted" and session.scalar(select(SecurityAlert.acknowledged_at)) is not None
    # A person's release is final: analyzing again doesn't take it back.
    assert client.post(f"/api/v1/emails/{row.email_id}/analyze", headers=auth(ALICE)).status_code == 202
    run(worker)
    assert in_inbox(providers, provider, "m1") and len(held(sessions)) == 1


@BOTH
def test_release_after_the_person_moved_it_themselves(client, providers, sessions, worker, provider):
    deliver(providers, provider, "m1")
    connect(client, providers, provider, protection=True)
    run(worker)
    if provider == "gmail":
        providers.labels_of("m1")[:] = ["INBOX"]
    else:
        providers.message_folder["m1"] = "inbox-id"
    (row,) = held(sessions)
    assert client.post(f"/api/v1/quarantine/{row.id}/release", headers=auth(ALICE)).status_code == 200 and in_inbox(providers, provider, "m1")


def test_a_crash_after_saving_the_change_still_restores_everything(client, providers, sessions, worker, context):
    """The worker stops after the labels were changed but before it recorded success. The retry must not lose INBOX."""
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    crashed = []

    def crash_once(request):
        if request.url.path.endswith("/modify") and not crashed:
            crashed.append(1)
            providers.override = None
            providers._gmail(request)  # the change happens...
            raise httpx.ReadTimeout("connection lost", request=request)  # ...and the answer is lost

    providers.override = crash_once
    run(worker)
    with __import__("sqlalchemy").orm.Session(bind=None) if False else sessions() as session:
        session.execute(update(__import__("hannah_email_security.db.models", fromlist=["Job"]).Job).where(__import__("hannah_email_security.db.models", fromlist=["Job"]).Job.status == "queued").values(run_at=utcnow() - timedelta(seconds=1)))
        session.commit()
    run(worker)
    (row,) = held(sessions)
    assert row.quarantine_status == "quarantined" and json.loads(row.provider_reference)["removed"] == ["INBOX", "UNREAD"]
    client.post(f"/api/v1/quarantine/{row.id}/release", headers=auth(ALICE))
    assert providers.labels_of("m1")[:2] == ["INBOX", "UNREAD"] or set(providers.labels_of("m1")) == {"INBOX", "UNREAD"}


def test_a_change_the_provider_accepts_but_doesnt_make_is_not_called_done(client, providers, sessions, worker):
    deliver(providers, "outlook", "m1")
    connect(client, providers, "outlook", protection=True)
    providers.ignore_moves = True
    run(worker)
    (row,) = held(sessions)
    assert row.quarantine_status == "failed" and actions(sessions, "quarantine")[-1].action_status == "unverified"


def test_quarantining_twice_changes_nothing_twice(client, providers, sessions, context, worker):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    (row,) = held(sessions)
    before = len([call for call in providers.calls if call.url.path.endswith("/modify")])
    assert response.quarantine(context, row.email_id, reason="again", analysis_id=None, actor=__import__("hannah_email_security.domain.enums", fromlist=["ActorType"]).ActorType.SYSTEM) is True
    assert len([call for call in providers.calls if call.url.path.endswith("/modify")]) == before and len(held(sessions)) == 1


@BOTH
def test_the_switches_stop_automatic_quarantine(client, providers, sessions, worker, make_client, provider):
    client.patch(SETTINGS, headers=auth(ALICE), json={"automatic_quarantine_enabled": False})
    deliver(providers, provider, "m1")
    connect(client, providers, provider, protection=True)
    run(worker)
    assert held(sessions) == [] and in_inbox(providers, provider, "m1") and actions(sessions, "flag")[0].action_status == "completed"
    with sessions() as session:
        assert "Automatic quarantine is off" in session.scalar(select(SecurityAlert.description))


def test_the_operators_emergency_switch(client, providers, sessions, context, fake_model):
    stopped = Worker(replace(context, classifier=classifier(fake_model), config=context.config.model_copy(update={"automation_disabled": True})))
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    run(stopped)
    assert held(sessions) == [] and in_inbox(providers, "gmail", "m1")


@BOTH
def test_suspicious_mail_is_flagged_not_moved(client, providers, sessions, worker, provider, fake_model):
    fake_model.answer = {"reasons": ["odd"], "classification": "suspicious", "confidence": 0.6}
    if provider == "gmail":
        providers.deliver_gmail("m1")
    else:
        providers.deliver_graph("m1")
    connect(client, providers, provider, protection=True)
    run(worker)
    item = emails(client)[0]
    assert item["recommended_action"] in {"warn", "review"} and held(sessions) == [] and in_inbox(providers, provider, "m1")
    assert ("HANNAH Suspicious" in providers.labels and providers.labels["HANNAH Suspicious"] in providers.labels_of("m1")) if provider == "gmail" else "HANNAH Suspicious" in providers.categories["m1"]
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(SecurityAlert)) == 1


def test_uncertain_mail_can_be_held_for_review(client, providers, sessions, worker, fake_model):
    fake_model.answer = {"reasons": ["unsure"], "classification": "suspicious", "confidence": 0.5}
    client.patch(SETTINGS, headers=auth(ALICE), json={"uncertain_email_policy": "review_quarantine"})
    providers.deliver_gmail("m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    (row,) = held(sessions)
    assert row.kind == "review" and row.quarantine_reason.startswith("held for your review") and not in_inbox(providers, "gmail", "m1")
    with sessions() as session:
        assert session.scalar(select(SecurityAlert.title)).startswith("Please review")


def test_legitimate_mail_is_left_alone(client, providers, sessions, worker, fake_model):
    fake_model.answer = {"reasons": ["fine"], "classification": "legitimate", "confidence": 0.95}
    message = gmail_message("m1")
    message["payload"]["parts"] = [{"mimeType": "text/plain", "partId": "0", "body": {"data": __import__("fakes").b64("See you at lunch.")}}]
    message["payload"]["headers"] = [
        {"name": "Received", "value": "from mail.example.org (mail.example.org. [203.0.114.9]) by mx.google.com"},
        {"name": "Authentication-Results", "value": "mx.google.com; dkim=pass header.i=@example.org; spf=pass smtp.mailfrom=r@example.org; dmarc=pass header.from=example.org"},
        {"name": "From", "value": "Rohan <rohan@example.org>"}, {"name": "Subject", "value": "Lunch"},
    ]
    providers.deliver_gmail("m1", **message)
    connect(client, providers, "gmail", protection=True)
    run(worker)
    assert actions(sessions) == [] and held(sessions) == [] and in_inbox(providers, "gmail", "m1")
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(SecurityAlert)) == 0


# ---------- people's actions ----------
def test_only_a_signed_in_owner_changes_anything(client, providers, sessions, worker):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    (row,) = held(sessions)
    for path in (f"/api/v1/quarantine/{row.id}/release", f"/api/v1/quarantine/{row.id}/report", f"/api/v1/quarantine/{row.id}/delete", f"/api/v1/emails/{row.email_id}/quarantine"):
        assert client.post(path, headers=auth(ALICE_KEY)).status_code == 403
        assert client.post(path, headers=auth(BOB)).status_code == 404
    assert client.get("/api/v1/quarantine", headers=auth(BOB)).json() == [] and client.get(f"/api/v1/threats/{row.email_id}", headers=auth(BOB)).status_code == 404
    assert client.post("/api/v1/threat-indicators/block", headers=auth(ALICE_KEY), json={"indicator_type": "sender_email", "value": "a@b.example"}).status_code == 403
    assert held(sessions)[0].quarantine_status == "quarantined"


@BOTH
def test_delete_goes_to_the_bin_not_away(client, providers, sessions, worker, provider):
    deliver(providers, provider, "m1")
    connect(client, providers, provider, protection=True)
    run(worker)
    (row,) = held(sessions)
    assert client.post(f"/api/v1/quarantine/{row.id}/delete", headers=auth(ALICE)).json()["quarantine_status"] == "deleted"
    assert providers.labels_of("m1") == ["TRASH"] if provider == "gmail" else providers.message_folder["m1"] == "deleted-id"
    assert not [call for call in providers.calls if call.method == "DELETE" and "/messages/" in call.url.path]


@BOTH
def test_a_person_quarantines_an_email_themselves(client, providers, sessions, worker, provider, fake_model):
    fake_model.answer = {"reasons": ["fine"], "classification": "legitimate", "confidence": 0.95}
    if provider == "gmail":
        providers.deliver_gmail("m1")
    else:
        providers.deliver_graph("m1")
    connect(client, providers, provider, protection=True)
    run(worker)
    email_id = emails(client)[0]["id"]
    answer = client.post(f"/api/v1/emails/{email_id}/quarantine", headers=auth(ALICE))
    assert answer.status_code == 200 and answer.json()["kind"] == "manual" and not in_inbox(providers, provider, "m1")


def test_manual_quarantine_without_permission(client, providers, worker):
    providers.deliver_gmail("m1")
    connect(client, providers, "gmail")
    run(worker)
    answer = client.post(f"/api/v1/emails/{emails(client)[0]['id']}/quarantine", headers=auth(ALICE))
    assert answer.status_code == 409 and answer.json()["code"] == "permission-missing"


def test_a_provider_outage_during_release_keeps_it_safe(client, providers, sessions, worker):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    (row,) = held(sessions)
    providers.override = lambda request: httpx.Response(503) if request.url.path.endswith("/modify") else None
    assert client.post(f"/api/v1/quarantine/{row.id}/release", headers=auth(ALICE)).status_code == 502
    assert held(sessions)[0].quarantine_status == "quarantined" and not in_inbox(providers, "gmail", "m1")


def test_a_provider_outage_during_quarantine_is_tried_again(client, providers, sessions, worker):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    providers.override = lambda request: httpx.Response(503) if request.url.path.endswith("/modify") else None
    run(worker)
    assert held(sessions)[0].quarantine_status == "pending"
    providers.override = None
    with sessions() as session:
        from hannah_email_security.db.models import Job
        session.execute(update(Job).where(Job.status == "queued").values(run_at=utcnow() - timedelta(seconds=1)))
        session.commit()
    run(worker)
    assert held(sessions)[0].quarantine_status == "quarantined"


# ---------- blocking ----------
@pytest.mark.parametrize(("kind", "value", "fault"), [
    ("sender_domain", "gmail.com", "used by millions"), ("sender_domain", "paypal.com", "well-known company"), ("sender_domain", "mail.google.com", "well-known company"),
    ("url_hostname", "bit.ly", "used by millions"), ("infrastructure_ip", "10.0.0.5", "private"), ("infrastructure_ip", "45.33.32.156", "at most 30 days"),
    ("sender_email", "not an address", "isn't an email"), ("file_sha256", "abc", "SHA-256"), ("sender_domain", "203.0.113.9", "isn't a domain"),
])
def test_what_cant_be_blocked(client, kind, value, fault):
    answer = client.post("/api/v1/threat-indicators/block", headers=auth(ALICE), json={"indicator_type": kind, "value": value})
    assert answer.status_code == 422 and fault in answer.json()["error"]


def test_an_ip_block_is_short_and_only_a_hint(client, providers, sessions, worker, fake_model):
    fake_model.answer = {"reasons": ["fine"], "classification": "legitimate", "confidence": 0.95}
    assert client.post("/api/v1/threat-indicators/block", headers=auth(ALICE), json={"indicator_type": "infrastructure_ip", "value": "203.0.114.9", "days": 31}).status_code == 422
    blocked = client.post("/api/v1/threat-indicators/block", headers=auth(ALICE), json={"indicator_type": "infrastructure_ip", "value": "203.0.114.9", "days": 7})
    assert blocked.status_code == 201 and blocked.json()["expires_at"]
    message = gmail_message("m1")
    message["payload"]["headers"] += [{"name": "Received", "value": "from x (x. [203.0.114.9]) by mx.google.com"}]
    message["payload"]["headers"].insert(0, {"name": "Authentication-Results", "value": "mx.google.com; spf=pass smtp.mailfrom=a@bank.example; dkim=pass header.i=@bank.example; dmarc=pass header.from=bank.example"})
    message["payload"]["headers"].insert(0, {"name": "Received", "value": "from x (x. [203.0.114.9]) by mx.google.com"})
    providers.deliver_gmail("m1", **message)
    connect(client, providers, "gmail", protection=True)
    run(worker)
    assert held(sessions) == []  # a shared server's block alone never quarantines
    with sessions() as session:
        evidence = session.scalar(select(EmailAnalysis.suspicious_indicators))
    assert {"code": "blocked_server", "severity": "medium"}.items() <= next(item for item in evidence if item["code"] == "blocked_server").items()


@BOTH
def test_a_blocked_sender_is_quarantined_by_hannah_and_by_the_provider(client, providers, sessions, worker, fake_model, provider):
    fake_model.answer = {"reasons": ["fine"], "classification": "legitimate", "confidence": 0.95}
    connect(client, providers, provider, filters=True)
    answer = client.post("/api/v1/threat-indicators/block", headers=auth(ALICE), json={"indicator_type": "sender_email", "value": "Support@Bank.example"})
    assert answer.status_code == 201 and answer.json()["indicator_value"] == "support@bank.example" and answer.json()["provider_filters"] == 1
    if provider == "gmail":
        (rule,) = providers.filters.values()
        assert rule["criteria"] == {"from": "support@bank.example"} and rule["action"]["removeLabelIds"] == ["INBOX"]
        providers.deliver_gmail("m1")
    else:
        (rule,) = providers.rules.values()
        assert rule["conditions"] == {"fromAddresses": [{"emailAddress": {"address": "support@bank.example"}}]}
        providers.deliver_graph("m1")
    run(worker)
    (row,) = held(sessions)
    assert row.quarantine_status == "quarantined" and emails(client)[0]["recommended_action"] == "quarantine"
    removed = client.delete(f"/api/v1/threat-indicators/{answer.json()['id']}", headers=auth(ALICE))
    assert removed.status_code == 200 and removed.json()["status"] == "removed" and removed.json()["provider_filters"] == 0
    assert providers.filters == {} and providers.rules == {}
    assert client.delete(f"/api/v1/threat-indicators/{answer.json()['id']}", headers=auth(BOB)).status_code == 404


def test_a_block_expires(client, providers, sessions, worker, fake_model):
    fake_model.answer = {"reasons": ["fine"], "classification": "legitimate", "confidence": 0.95}
    client.post("/api/v1/threat-indicators/block", headers=auth(ALICE), json={"indicator_type": "sender_domain", "value": "bank.example", "days": 1})
    with sessions() as session:
        session.execute(update(ThreatIndicator).values(expires_at=utcnow() - timedelta(minutes=1)))
        session.commit()
    providers.deliver_gmail("m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    assert held(sessions) == []


def test_a_confirmed_sender_is_blocked_automatically_but_never_a_forged_one(client, providers, sessions, worker):
    deliver(providers, "gmail", "m1")  # look-alike sender: the attacker really owns paypa1.com
    connect(client, providers, "gmail", filters=True)
    run(worker)
    with sessions() as session:
        blocked = session.scalars(select(ThreatIndicator).where(ThreatIndicator.status == "blocked")).all()
    assert [(row.indicator_value, row.evidence_source) for row in blocked] == [("service@paypa1.com", "automatic")] and blocked[0].expires_at is not None
    assert next(iter(providers.filters.values()))["criteria"] == {"from": "service@paypa1.com"}
    # A release that says HANNAH was wrong also ends that block.
    (row,) = held(sessions)
    client.post(f"/api/v1/quarantine/{row.id}/release", headers=auth(ALICE), json={"not_a_threat": True})
    with sessions() as session:
        assert session.scalar(select(ThreatIndicator.status).where(ThreatIndicator.evidence_source == "automatic")) == "removed"
    assert providers.filters == {}


def test_a_forged_real_company_is_never_blocked(sessions):
    analysis = EmailAnalysis(email_id="e", classification="phishing", severity="high", confidence_score=0.9, authentication_results={"aligned": False}, suspicious_indicators=[{"code": "protected_domain_spoofed"}])
    email = Email(sender_email="service@paypal.com")
    called = []
    original = response._block
    response._block = lambda *args, **kwargs: called.append(1)
    try:
        response._auto_block(None, EmailAccount(user_id="u"), email, analysis)
        analysis.authentication_results, analysis.suspicious_indicators = {"aligned": True}, [{"code": "not_aligned"}]
        response._auto_block(None, EmailAccount(user_id="u"), email, analysis)
    finally:
        response._block = original
    assert called == []


def test_report_blocks_the_sender_where_safe(client, providers, sessions, worker):
    deliver(providers, "gmail", "m1", sender="Bank <alerts@bank-secure.example>")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    row = client.post(f"/api/v1/emails/{emails(client)[0]['id']}/quarantine", headers=auth(ALICE)).json()
    answer = client.post(f"/api/v1/quarantine/{row['id']}/report", headers=auth(ALICE)).json()
    assert answer["reported"] and answer["sender_blocked"]
    deliver(providers, "gmail", "m2", sender="Friend <someone@gmail.com>")
    with sessions() as session:
        session.execute(update(EmailAccount).values(last_synced_at=utcnow() - timedelta(hours=1)))
        session.commit()
    run(worker, schedule=True)
    newest = next(item for item in emails(client) if item["sender_email"] == "someone@gmail.com")
    second = client.post(f"/api/v1/emails/{newest['id']}/quarantine", headers=auth(ALICE)).json()
    assert client.post(f"/api/v1/quarantine/{second['id']}/report", headers=auth(ALICE)).json()["sender_blocked"] is True  # one address, not gmail.com


def test_observed_indicators_are_kept_per_person(client, providers, sessions, worker):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    listed = {item["indicator_type"]: item["status"] for item in client.get("/api/v1/threat-indicators", headers=auth(ALICE)).json()}
    # The look-alike sender's address is blocked; its domain is kept as evidence.
    assert listed["sender_email"] == "blocked" and listed["sender_domain"] == "observed"
    assert client.get("/api/v1/threat-indicators", headers=auth(BOB)).json() == []


def test_threat_list(client, providers, sessions, worker, fake_model):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail")
    run(worker)
    (item,) = client.get("/api/v1/threats", headers=auth(ALICE)).json()
    assert item["classification"] in {value.value for value in decision.MALICIOUS} and item["severity"] in {"high", "critical"}


def test_a_response_to_an_outdated_analysis_does_nothing(client, providers, sessions, worker, context, fake_model):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    fake_model.answer = {"reasons": ["fine"], "classification": "legitimate", "confidence": 0.95}
    run(worker)
    (row,) = held(sessions)
    client.post(f"/api/v1/quarantine/{row.id}/release", headers=auth(ALICE))
    with sessions() as session:
        first = session.scalar(select(EmailAnalysis.id).order_by(EmailAnalysis.analyzed_at))
        session.add(EmailAnalysis(email_id=row.email_id, classification="legitimate", severity="info", confidence_score=0.9, recommended_action="none", analyzed_at=utcnow() + timedelta(minutes=1)))
        session.execute(update(QuarantinedEmail).values(quarantine_status="deleted"))
        session.commit()
    before = len(actions(sessions))
    response.respond(context, first)
    assert len(actions(sessions)) == before and in_inbox(providers, "gmail", "m1")


def test_only_a_severe_threat_blocks_its_sender(monkeypatch):
    called = []
    monkeypatch.setattr(response, "_block", lambda *args, **kwargs: called.append(kwargs))
    owned = {"aligned": True}
    for severity, expected in (("medium", 0), ("low", 0), ("high", 1), ("critical", 2)):
        analysis = EmailAnalysis(classification="phishing", severity=severity, authentication_results=owned, suspicious_indicators=[{"code": "sender_lookalike"}])
        response._auto_block(None, EmailAccount(user_id="u"), Email(sender_email="x@paypa1.com"), analysis)
        assert len(called) == expected


def test_a_release_the_provider_doesnt_carry_out_isnt_called_done(client, providers, sessions, worker):
    deliver(providers, "outlook", "m1")
    connect(client, providers, "outlook", protection=True)
    run(worker)
    (row,) = held(sessions)
    providers.ignore_moves = True
    client.post(f"/api/v1/quarantine/{row.id}/release", headers=auth(ALICE))
    assert actions(sessions, "release")[-1].action_status == "unverified"


def test_a_plain_release_doesnt_vouch_for_the_sender(client, providers, sessions, worker):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    (row,) = held(sessions)
    client.post(f"/api/v1/quarantine/{row.id}/release", headers=auth(ALICE))
    with sessions() as session:
        assert session.scalar(select(SenderReputation.trust_status)) != "trusted"
    assert actions(sessions, "report") == []


def test_no_provider_filters_without_that_permission(client, providers, sessions, worker):
    connect(client, providers, "gmail", protection=True)
    answer = client.post("/api/v1/threat-indicators/block", headers=auth(ALICE), json={"indicator_type": "sender_email", "value": "x@evil.example"}).json()
    assert answer["provider_filters"] == 0 and providers.filters == {}


def test_one_persons_block_never_touches_anothers_mail(client, providers, sessions, worker, fake_model):
    fake_model.answer = {"reasons": ["fine"], "classification": "legitimate", "confidence": 0.95}
    client.post("/api/v1/threat-indicators/block", headers=auth(BOB), json={"indicator_type": "sender_email", "value": "support@bank.example"})
    providers.deliver_gmail("m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    assert held(sessions) == [] and emails(client)[0]["recommended_action"] != "quarantine"


def test_outlook_returns_a_message_to_its_own_folder(client, providers, sessions, worker):
    deliver(providers, "outlook", "m1")
    providers.folders["Projects"] = "projects-id"
    providers.message_folder["m1"] = "projects-id"
    connect(client, providers, "outlook", protection=True)
    run(worker)
    assert providers.message_folder["m1"] == providers.folders["HANNAH Quarantine"]
    (row,) = held(sessions)
    client.post(f"/api/v1/quarantine/{row.id}/release", headers=auth(ALICE))
    assert providers.message_folder["m1"] == "projects-id"


def test_blocklist_rules_by_themselves():
    assert blocklist.normalize(IndicatorType.SENDER_DOMAIN, "@Evil.Example.") == "evil.example"
    assert blocklist.filter_criterion(IndicatorType.SENDER_DOMAIN, "evil.example") == "@evil.example"
    assert blocklist.filter_criterion(IndicatorType.URL_HOSTNAME, "evil.example") is None
    assert Classification.PHISHING in decision.MALICIOUS
