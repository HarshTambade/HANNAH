"""Deletes what each person's retention settings say shouldn't be kept."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import delete, select, update

from ..db.models import AuditLog, Email, EmailAccount, EmailAnalysis, EmailContent, Job, OAuthRequest, User, utcnow
from ..domain.enums import JobStatus, ProcessingStatus
from . import settings
from .context import Context

# A setting of 0 days still leaves time to analyze a message.
_SHORTEST = timedelta(days=1)
_JOBS = timedelta(days=30)


def purge(context: Context, now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    removed = {"content": 0, "analysis": 0, "audit": 0, "jobs": 0, "connections": 0}
    with context.sessions() as session:
        removed["connections"] = session.execute(delete(OAuthRequest).where(OAuthRequest.expires_at <= now)).rowcount
        removed["jobs"] = session.execute(delete(Job).where(Job.finished_at <= now - _JOBS, Job.status.in_([JobStatus.COMPLETED.value, JobStatus.DEAD.value]))).rowcount
        session.commit()
        people = session.scalars(select(User.id)).all()
    for user_id in people:
        with context.sessions() as session:
            keep = settings.read(session, user_id).retention_settings
            theirs = select(Email.id).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(EmailAccount.user_id == user_id)
            old = select(EmailContent.email_id).where(EmailContent.email_id.in_(theirs), EmailContent.stored_at <= now - max(_SHORTEST, timedelta(days=keep.email_content_days)))
            # Never analyzed and now unreadable: recorded as failed, so it can't be mistaken for safe.
            session.execute(update(Email).where(Email.id.in_(old), Email.processing_status.in_([ProcessingStatus.PENDING.value, ProcessingStatus.PROCESSING.value])).values(processing_status=ProcessingStatus.FAILED.value).execution_options(synchronize_session=False))
            session.execute(update(Email).where(Email.id.in_(old)).values(normalized_content_reference=None).execution_options(synchronize_session=False))
            removed["content"] += session.execute(delete(EmailContent).where(EmailContent.email_id.in_(old)).execution_options(synchronize_session=False)).rowcount
            removed["analysis"] += session.execute(delete(EmailAnalysis).where(EmailAnalysis.email_id.in_(theirs), EmailAnalysis.analyzed_at <= now - timedelta(days=keep.analysis_days)).execution_options(synchronize_session=False)).rowcount
            removed["audit"] += session.execute(delete(AuditLog).where(AuditLog.user_id == user_id, AuditLog.timestamp <= now - timedelta(days=keep.audit_days)).execution_options(synchronize_session=False)).rowcount
            session.commit()
    return removed
