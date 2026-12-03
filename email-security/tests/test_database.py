"""Migrations, constraints and the durable queue, on SQLite and PostgreSQL."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta

import pytest
from alembic import command
from conftest import POSTGRES
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError, StatementError

from hannah_email_security.db.models import AuditLog, Email, EmailAccount, EmailAnalysis, Job, QuarantinedEmail, SecurityAlert, SenderReputation, ThreatIndicator, User, UserSecuritySettings, utcnow
from hannah_email_security.db.session import make_engine
from hannah_email_security.migrate import alembic_config
from hannah_email_security.services import queue

SPECIFIED = {"users", "email_accounts", "emails", "email_analysis", "email_urls", "email_attachments", "threat_indicators", "quarantined_emails", "security_alerts", "security_actions", "sender_reputation", "audit_logs", "user_security_settings"}


def tables(url: str) -> set[str]:
    engine = make_engine(url)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_migrations_up_check_down_up(database_url):
    config = alembic_config(database_url)
    command.upgrade(config, "head")
    assert tables(database_url) == SPECIFIED | {"jobs", "email_contents", "oauth_requests", "mail_subscriptions", "reputation_cache", "alembic_version"}
    command.check(config)  # the models and the migrations describe the same tables
    command.downgrade(config, "base")
    assert tables(database_url) == {"alembic_version"}
    command.upgrade(config, "head")


def add_email(session, user="alice", account="acc", message="m1") -> Email:
    if session.get(User, user) is None:
        session.add(User(id=user))
        session.flush()
    if session.get(EmailAccount, account) is None:
        session.add(EmailAccount(id=account, user_id=user, provider="gmail", email_address="a@example.com", provider_account_id=account))
        session.flush()
    email = Email(email_account_id=account, provider_message_id=message, sender_email="s@example.com", received_at=utcnow())
    session.add(email)
    session.flush()
    return email


def refused(session, row) -> None:
    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(row)


def test_the_same_message_is_stored_once(sessions):
    with sessions() as session:
        add_email(session)
        refused(session, Email(email_account_id="acc", provider_message_id="m1", sender_email="s@example.com", received_at=utcnow()))
        add_email(session, message="m2")


def test_unknown_values_and_orphans_are_refused(sessions):
    with sessions() as session:
        email = add_email(session)
        refused(session, EmailAnalysis(email_id=email.id, classification="fine", severity="low", confidence_score=0.5))
        refused(session, EmailAnalysis(email_id=email.id, classification="phishing", severity="low", confidence_score=1.5))
        refused(session, EmailAnalysis(email_id="missing", classification="phishing", severity="low", confidence_score=0.5))


def test_an_ip_block_needs_an_end_date(sessions):
    def block(**values):
        return ThreatIndicator(indicator_type="infrastructure_ip", indicator_value="203.0.113.9", evidence_source="t", status="blocked", **values)

    with sessions() as session:
        refused(session, block())
        session.add(block(expires_at=utcnow() + timedelta(days=7)))
        session.add(ThreatIndicator(indicator_type="sender_domain", indicator_value="bad.example", evidence_source="t", status="blocked"))
        session.flush()


def test_indicators_are_unique_per_person_and_shared(sessions):
    def indicator(user_id):
        return ThreatIndicator(user_id=user_id, indicator_type="sender_domain", indicator_value="bad.example", evidence_source="t")

    with sessions() as session:
        session.add_all([User(id="alice"), User(id="bob")])
        session.flush()
        session.add_all([indicator(None), indicator("alice"), indicator("bob")])
        session.flush()
        refused(session, indicator(None))
        refused(session, indicator("alice"))


def test_one_open_quarantine_per_email(sessions):
    with sessions() as session:
        email = add_email(session)
        first = QuarantinedEmail(email_id=email.id, quarantine_reason="r", quarantine_status="quarantined")
        session.add(first)
        session.flush()
        refused(session, QuarantinedEmail(email_id=email.id, quarantine_reason="again"))
        first.quarantine_status = "released"
        session.flush()
        session.add(QuarantinedEmail(email_id=email.id, quarantine_reason="again"))
        session.flush()


def test_deleting_a_person_deletes_everything_about_them_and_nothing_else(sessions):
    with sessions() as session:
        for user in ("alice", "bob"):
            email = add_email(session, user=user, account=f"acc-{user}")
            session.add_all([
                SecurityAlert(user_id=user, email_id=email.id, severity="high", title="t", description="d"), SenderReputation(user_id=user, sender_email="s@example.com", sender_domain="example.com"),
                UserSecuritySettings(user_id=user), AuditLog(user_id=user, actor_type="user", action="a", target_type="t", result="ok"),
            ])
        session.commit()
        session.delete(session.get(User, "alice"))
        session.commit()
        for model in (User, EmailAccount, Email, SecurityAlert, SenderReputation, UserSecuritySettings, AuditLog):
            assert session.scalar(select(func.count()).select_from(model)) == 1, model


def test_times_are_utc_and_never_naive(sessions):
    with sessions() as session:
        session.add(User(id="alice"))
        session.commit()
        session.expire_all()
        assert session.get(User, "alice").created_at.utcoffset() == timedelta(0)
        session.add(User(id="bob", created_at=datetime(2026, 1, 1)))
        with pytest.raises(StatementError, match="time zone"):
            session.flush()


# ---------- the queue ----------
def put(session, key="k1", **values) -> bool:
    return queue.enqueue(session, "sync", key, {"account": "acc"}, **values)


def status(session, key="k1") -> Job:
    return session.scalar(select(Job).where(Job.idempotency_key == key).execution_options(populate_existing=True))


def test_a_repeated_webhook_queues_one_job(sessions):
    with sessions() as session:
        assert put(session) is True
        assert put(session) is False
        assert put(session, "k2") is True
        session.commit()
        assert session.scalar(select(func.count()).select_from(Job)) == 2


def test_a_job_is_saved_with_its_email_or_not_at_all(sessions):
    with sessions() as session:
        add_email(session)
        put(session)
        session.rollback()
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Job)) == 0
        assert session.scalar(select(func.count()).select_from(Email)) == 0


def test_claim_complete_and_future_jobs(sessions):
    with sessions() as session:
        put(session)
        put(session, "later", run_at=utcnow() + timedelta(hours=1))
        job = queue.claim(session)
        assert job.payload == {"account": "acc"} and job.attempts == 1
        assert queue.claim(session) is None
        assert queue.complete(session, job) and status(session).status == "completed"
        assert not queue.complete(session, job)
        assert queue.claim(session, now=utcnow() + timedelta(hours=2), kinds=["other"]) is None
        assert queue.claim(session, now=utcnow() + timedelta(hours=2)) is not None


def test_a_dead_workers_job_is_taken_over_and_the_old_worker_cant_write(sessions):
    with sessions() as session:
        put(session)
        old = queue.claim(session)
        session.commit()
        later = utcnow() + timedelta(minutes=2)
        new = queue.claim(session, now=later)
        session.commit()
        assert new.id == old.id and new.attempts == 2
        # A rollback reloads rows. The old worker must still hold only its old lease.
        session.rollback()
        for attempt in (queue.complete, queue.heartbeat, lambda s, j: queue.fail(s, j, "x")):
            assert not attempt(session, old)
        assert queue.heartbeat(session, new, now=later) and queue.complete(session, new)


def test_retry_backoff_then_dead_letter(sessions):
    with sessions() as session:
        put(session, max_attempts=2)
        now = utcnow()
        job = queue.claim(session, now=now)
        assert queue.fail(session, job, "refresh_token=abc123xyz", now=now)
        row = status(session)
        assert row.status == "queued" and row.run_at > now and "abc123xyz" not in row.last_error
        assert queue.claim(session, now=now) is None
        job = queue.claim(session, now=now + timedelta(minutes=5))
        assert queue.fail(session, job, "again") and status(session).status == "dead"
        assert queue.claim(session, now=now + timedelta(days=1)) is None


def test_provider_wait_permanent_failure_and_crash_loop(sessions):
    with sessions() as session:
        put(session)
        now = utcnow()
        assert queue.fail(session, queue.claim(session, now=now), "429", now=now, retry_after=90)
        assert status(session).run_at == now + timedelta(seconds=90)
        assert queue.fail(session, queue.claim(session, now=now + timedelta(seconds=91)), "revoked", permanent=True)
        assert status(session).status == "dead"
        put(session, "crash", max_attempts=1)
        assert queue.claim(session, now=utcnow())
        assert queue.claim(session, now=utcnow() + timedelta(minutes=2)) is None
        assert status(session, "crash").status == "dead"


@pytest.mark.skipif(not POSTGRES, reason="concurrency needs PostgreSQL")
@pytest.mark.parametrize("database_url", ["postgres"], indirect=True)
def test_concurrent_workers_never_share_a_job(sessions):
    with sessions() as session:
        for number in range(40):
            put(session, f"k{number}")
        session.commit()
    taken, errors, lock, start = [], [], threading.Lock(), threading.Barrier(8)

    def worker():
        try:
            start.wait()
            while True:
                with sessions() as session:
                    job = queue.claim(session)
                    session.commit()
                if job is None:
                    return
                with lock:
                    taken.append(job.id)
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(error)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors and len(taken) == 40 and len(set(taken)) == 40
