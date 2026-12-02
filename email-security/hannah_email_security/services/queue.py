"""A durable queue in the database: at-least-once, idempotent enqueue, leases, backoff, dead letters.

Chosen over Redis and Celery: a job is saved in the same transaction as the
email it is about, it runs on SQLite and PostgreSQL, and Celery doesn't support
Windows. Handlers must tolerate running twice.
"""
from __future__ import annotations

import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db.models import Job, utcnow
from ..domain.enums import JobStatus
from ..security.redaction import redact

LEASE = timedelta(seconds=60)
_MAX_BACKOFF = 3600


@dataclass(frozen=True)
class ClaimedJob:
    """A copy, not the row: a rollback would reload the row's lease token, and with it another worker's lease."""

    id: str
    kind: str
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    lease_token: str


def _update(session: Session, *where: Any, **values: Any) -> int:
    return session.execute(update(Job).where(*where).values(**values).execution_options(synchronize_session=False)).rowcount


def enqueue(session: Session, kind: str, idempotency_key: str, payload: dict[str, Any], *, run_at: datetime | None = None, max_attempts: int = 5) -> bool:
    """False when this job already exists (a repeated webhook, for example)."""
    try:
        with session.begin_nested():
            session.add(Job(kind=kind, idempotency_key=idempotency_key, payload=payload, run_at=run_at or utcnow(), max_attempts=max_attempts))
        return True
    except IntegrityError:
        if session.scalar(select(Job.id).where(Job.kind == kind, Job.idempotency_key == idempotency_key)) is None:
            raise
        return False


def claim(session: Session, *, now: datetime | None = None, kinds: list[str] | None = None) -> ClaimedJob | None:
    """Take the next due job. A job whose worker died is taken over; one that keeps dying goes to the dead letters."""
    now = now or utcnow()
    expired = and_(Job.status == JobStatus.RUNNING.value, Job.lease_expires_at <= now)
    due = or_(and_(Job.status == JobStatus.QUEUED.value, Job.run_at <= now), expired)
    _update(session, expired, Job.attempts >= Job.max_attempts, status=JobStatus.DEAD.value, last_error="The worker stopped while running this job.", lease_token=None, lease_expires_at=None, finished_at=now)
    query = select(Job.id).where(due).order_by(Job.run_at).limit(1).with_for_update(skip_locked=True)
    if kinds is not None:
        query = query.where(Job.kind.in_(kinds))
    for _ in range(10):
        job_id = session.scalar(query)
        if job_id is None:
            return None
        token = uuid.uuid4().hex
        # The condition is repeated: if someone was faster this changes nothing and the next job is tried.
        if _update(session, Job.id == job_id, due, status=JobStatus.RUNNING.value, lease_token=token, lease_expires_at=now + LEASE, attempts=Job.attempts + 1):
            row = session.execute(select(Job.kind, Job.payload, Job.attempts, Job.max_attempts).where(Job.id == job_id)).one()
            return ClaimedJob(job_id, row.kind, row.payload, row.attempts, row.max_attempts, token)
    return None


def _finish(session: Session, job: ClaimedJob, **values: Any) -> bool:
    """Only the current lease holder may write: a worker that lost its lease changes nothing."""
    return bool(_update(session, Job.id == job.id, Job.lease_token == job.lease_token, Job.status == JobStatus.RUNNING.value, **values))


def heartbeat(session: Session, job: ClaimedJob, *, now: datetime | None = None) -> bool:
    return _finish(session, job, lease_expires_at=(now or utcnow()) + LEASE)


def complete(session: Session, job: ClaimedJob, *, now: datetime | None = None) -> bool:
    return _finish(session, job, status=JobStatus.COMPLETED.value, lease_token=None, lease_expires_at=None, last_error=None, finished_at=now or utcnow())


def fail(session: Session, job: ClaimedJob, error: str, *, now: datetime | None = None, retry_after: float | None = None, permanent: bool = False) -> bool:
    """Retry later (after the provider's own wait when it gave one), or move to the dead letters."""
    now = now or utcnow()
    ended = {"lease_token": None, "lease_expires_at": None, "last_error": redact(error)[:500]}
    if permanent or job.attempts >= job.max_attempts:
        return _finish(session, job, status=JobStatus.DEAD.value, finished_at=now, **ended)
    delay = retry_after if retry_after is not None else min(_MAX_BACKOFF, 2 ** job.attempts * 5) * random.uniform(0.8, 1.2)
    return _finish(session, job, status=JobStatus.QUEUED.value, run_at=now + timedelta(seconds=delay), **ended)
