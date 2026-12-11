# ruff: noqa: PLC0414 - fixtures of other test files are used here
"""Alerts: what they say, who is told on which device, what is never shown or spoken, and the daily summary."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest
from conftest import ALICE, ALICE_KEY, BOB, auth
from sqlalchemy import select, update
from test_mailboxes import client as client
from test_mailboxes import context as context
from test_mailboxes import emails, run
from test_mailboxes import providers as providers
from test_response import connect, deliver, held, phishing
from test_response import fake_model as fake_model
from test_response import worker as worker

from hannah_email_security.db.models import SecurityAlert
from hannah_email_security.services import alerts

ALERTS = "/api/v1/alerts"
SETTINGS = "/api/v1/settings/security"


def open_alerts(client, token=ALICE):
    answer = client.get(ALERTS, headers=auth(token))
    assert answer.status_code == 200, answer.text
    return answer.json()


def claim(client, channel="desktop", token=ALICE):
    answer = client.post(f"{ALERTS}/claim", headers=auth(token), json={"channel": channel})
    assert answer.status_code == 200, answer.text
    return answer.json()


@pytest.fixture
def quarantined(client, providers, worker):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)


def test_an_alert_says_everything_the_specification_asks(client, sessions, quarantined):
    (alert,) = open_alerts(client)
    for field in ("subject", "sender", "account", "category", "severity", "confidence", "reason", "evidence", "action_taken", "next_step"):
        assert alert[field], field
    assert alert["sender"] == "service@paypa1.com" and alert["account"] == "alice@gmail.example" and alert["severity"] in {"high", "critical"}
    assert alert["action_taken"].startswith("Quarantined") and alert["quarantine_id"] == held(sessions)[0].id and "Release it" in alert["next_step"]
    assert alert["deliver"] == {"dashboard": True, "desktop": True, "android": False, "voice": False}


def test_each_alert_reaches_one_device_once(client, quarantined):
    first = claim(client, "desktop")
    assert len(first) == 1 and first[0]["notification_status"] == "sent"
    assert claim(client, "desktop") == [] and claim(client, "android") == []
    assert open_alerts(client)[0]["notification_status"] == "sent"


@pytest.mark.skipif(not __import__("conftest").POSTGRES, reason="a real race needs PostgreSQL")
@pytest.mark.parametrize("database_url", ["postgres"], indirect=True)
def test_devices_asking_at_the_same_moment_never_both_get_an_alert(client, context, quarantined, monkeypatch):
    import threading

    from hannah_email_security.services import alerts as service

    # Both devices read the alert as waiting before either claims it: the race the claim must survive.
    both_read, original = threading.Barrier(2, timeout=10), service.describe

    def describe_then_wait(*args, **kwargs):
        described = original(*args, **kwargs)
        both_read.wait()
        return described

    monkeypatch.setattr(service, "describe", describe_then_wait)
    found = []
    threads = [threading.Thread(target=lambda: found.extend(alert.id for alert in service.claim(context, "alice", "desktop"))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(found) == 1


def test_a_device_kind_the_person_turned_off_isnt_given_the_alert(client, quarantined):
    assert claim(client, "android") == []  # android notifications are off by default
    assert len(claim(client, "desktop")) == 1


def test_below_the_chosen_severity_stays_on_the_dashboard(client, sessions, quarantined):
    client.patch(SETTINGS, headers=auth(ALICE), json={"alert_preferences": {"minimum_severity": "critical"}})
    with sessions() as session:
        session.execute(update(SecurityAlert).values(severity="high"))
        session.commit()
    assert claim(client) == []
    (alert,) = open_alerts(client)
    assert alert["notification_status"] == "suppressed" and alert["deliver"]["desktop"] is False


def test_voice_only_for_the_worst_and_only_when_chosen(client, sessions, quarantined):
    assert open_alerts(client)[0]["deliver"]["voice"] is False
    client.patch(SETTINGS, headers=auth(ALICE), json={"alert_preferences": {"voice": True}})
    assert open_alerts(client)[0]["deliver"]["voice"] is True
    with sessions() as session:
        session.execute(update(SecurityAlert).values(severity="medium"))
        session.commit()
    assert open_alerts(client)[0]["deliver"]["voice"] is False


def test_codes_are_never_shown_on_a_lock_screen_or_spoken(client, providers, worker):
    message = phishing("m1")
    message["payload"]["headers"][1]["value"] = "Your verification code is 482913 for order 77 31 55 90"
    providers.deliver_gmail("m1", **message)
    connect(client, providers, "gmail", protection=True)
    run(worker)
    (alert,) = open_alerts(client)
    for field in ("notification_text", "spoken"):
        assert "482913" not in alert[field] and "77315590" not in alert[field].replace(" ", ""), field
    assert "482913" not in alert["subject"]  # the dashboard hides the code too
    assert "paypa1" not in alert["spoken"] and "@" not in alert["spoken"] and "Your verification" not in alert["spoken"]
    assert alert["spoken"].startswith("HANNAH security alert. I quarantined an email from PayPal")


@pytest.mark.parametrize(("text", "hidden"), [("OTP 482913", "482913"), ("PIN 4321 now", "4321"), ("card 4111 1111 1111 1111", "4111"), ("code: 12-34-56", "12-34-56"), ("token ya29.abcdefghijklmnop", "ya29.abc")])
def test_hide_numbers(text, hidden):
    assert hidden not in alerts.hide_numbers(text)


def test_short_numbers_stay():
    assert alerts.hide_numbers("Meet at 10 on the 3rd floor") == "Meet at 10 on the 3rd floor"


def test_acknowledging(client, sessions, quarantined):
    (alert,) = open_alerts(client)
    assert client.post(f"{ALERTS}/{alert['id']}/acknowledge", headers=auth(ALICE_KEY)).status_code == 403
    assert client.post(f"{ALERTS}/{alert['id']}/acknowledge", headers=auth(BOB)).status_code == 404
    done = client.post(f"{ALERTS}/{alert['id']}/acknowledge", headers=auth(ALICE)).json()
    assert done["acknowledged_at"] and open_alerts(client) == [] and len(client.get(ALERTS, headers=auth(ALICE), params={"state": "all"}).json()) == 1
    assert claim(client) == []  # an acknowledged alert is never pushed
    assert "alert.acknowledged" in [item["action"] for item in client.get("/api/v1/audit-logs", headers=auth(ALICE)).json()]


def test_releasing_closes_its_alert(client, sessions, quarantined):
    client.post(f"/api/v1/quarantine/{held(sessions)[0].id}/release", headers=auth(ALICE))
    assert open_alerts(client) == []


def test_alerts_are_private(client, quarantined):
    assert open_alerts(client, BOB) == [] and claim(client, token=BOB) == []
    assert len(open_alerts(client, ALICE_KEY)) == 1  # a developer key can read


def test_a_flag_only_alert_says_so(client, providers, worker, fake_model):
    fake_model.answer = {"reasons": ["odd"], "classification": "suspicious", "confidence": 0.6}
    providers.deliver_gmail("m1")
    connect(client, providers, "gmail", protection=True)
    run(worker)
    (alert,) = open_alerts(client)
    assert alert["action_taken"].startswith("Marked as suspicious") and alert["quarantine_id"] is None and "Don't open" in alert["next_step"]


def test_no_permission_alert_says_what_to_do(client, providers, worker):
    deliver(providers, "gmail", "m1")
    connect(client, providers, "gmail")
    run(worker)
    (alert,) = open_alerts(client)
    assert alert["action_taken"].startswith("Couldn't quarantine") and "Turn on protection" in alert["next_step"]


# ---------- the daily summary ----------
def test_daily_summary(client, sessions, context, quarantined):
    morning, evening = datetime(2026, 12, 3, 6, tzinfo=UTC), datetime(2026, 12, 3, 9, tzinfo=UTC)
    with sessions() as session:
        assert alerts.schedule_summaries(session, morning) == 0
        assert alerts.schedule_summaries(session, evening) == 1 and alerts.schedule_summaries(session, evening) == 0
        session.commit()
    alerts.write_summary(context, "alice", "2026-12-03")
    summary = next(item for item in open_alerts(client) if item["kind"] == "daily_summary")
    assert summary["severity"] == "info" and "1 email checked" in summary["reason"] and "1 quarantined" in summary["reason"] and "1 threat" in summary["reason"]
    assert summary["deliver"]["desktop"] is True and summary["deliver"]["voice"] is False and summary["spoken"].startswith("HANNAH security summary")
    report = client.get("/api/v1/reports/daily", headers=auth(ALICE)).json()
    assert report["analyzed"] == 1 and report["quarantined"] == 1 and report["summary"].startswith("In the last 24 hours")


def test_no_summary_when_off_or_empty(client, sessions, context):
    client.patch(SETTINGS, headers=auth(ALICE), json={"alert_preferences": {"daily_summary": False}})
    with sessions() as session:
        assert alerts.schedule_summaries(session, datetime(2026, 12, 3, 23, tzinfo=UTC)) == 0
    alerts.write_summary(context, "bob", "2026-12-03")
    alerts.write_summary(context, "alice", "2026-12-03")
    with sessions() as session:
        assert session.scalar(select(SecurityAlert)) is None


def test_the_worker_writes_summaries(client, sessions, worker, quarantined, monkeypatch):
    monkeypatch.setattr("hannah_email_security.worker.utcnow", lambda: datetime(2026, 12, 3, 23, tzinfo=UTC), raising=False)
    monkeypatch.setattr("hannah_email_security.services.alerts.utcnow", lambda: datetime.now(UTC))
    with sessions() as session:
        alerts.schedule_summaries(session, datetime(2026, 12, 3, 23, tzinfo=UTC))
        session.commit()
    run(worker)
    assert any(item["kind"] == "daily_summary" for item in open_alerts(client))


# ---------- behind HANNAH's server ----------
def test_a_forwarded_address_counts_only_from_a_named_proxy():
    from types import SimpleNamespace

    from hannah_email_security.api.deps import caller_address

    def request(direct, forwarded, proxies):
        config = SimpleNamespace(proxies=frozenset(proxies))
        return SimpleNamespace(client=SimpleNamespace(host=direct), headers={"x-forwarded-for": forwarded}, app=SimpleNamespace(state=SimpleNamespace(config=config)))

    assert caller_address(request("10.0.0.2", "198.51.100.7", {"10.0.0.2"})) == "198.51.100.7"
    assert caller_address(request("10.0.0.2", "1.1.1.1, 198.51.100.7", {"10.0.0.2"})) == "198.51.100.7"  # the proxy's own entry, not a forged one before it
    assert caller_address(request("203.0.113.5", "198.51.100.7", {"10.0.0.2"})) == "203.0.113.5"
    assert caller_address(request("10.0.0.2", "", {"10.0.0.2"})) == "10.0.0.2"


def test_callbacks_and_notifications_are_limited_per_caller_behind_a_proxy():
    from types import SimpleNamespace

    from hannah_email_security.api.mailboxes import _limit

    keys = []
    state = SimpleNamespace(config=SimpleNamespace(proxies=frozenset({"10.0.0.2"})), public_limiter=SimpleNamespace(check=keys.append))
    for forwarded in ("198.51.100.7", "203.0.113.9"):
        _limit(SimpleNamespace(client=SimpleNamespace(host="10.0.0.2"), headers={"x-forwarded-for": forwarded}, app=SimpleNamespace(state=state)), "callback")
    # Two people, two limits: not one shared by everyone the proxy forwards.
    assert keys == ["callback:198.51.100.7", "callback:203.0.113.9"]


def test_summary_text():
    text = alerts.summary_text({"analyzed": 3, "threats": 1, "suspicious": 0, "quarantined": 1, "review": 2, "not_read": 0, "open_alerts": 1})
    assert text == "In the last 24 hours: 3 emails checked, 1 threat, 0 suspicious, 1 quarantined. 2 waiting for your review; 1 open alert."
    assert emails is not None
