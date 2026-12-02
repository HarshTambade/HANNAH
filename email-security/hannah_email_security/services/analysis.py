"""Analyzing stored emails and keeping the results.

The fixed checks always give a result. When the local model isn't available that
result is kept, and the job waits and tries again with the model.
"""
from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ..analysis import decision, engine
from ..analysis.links import ParsedLink
from ..analysis.ollama import ModelUnavailable
from ..db.models import Email, EmailAccount, EmailAnalysis, EmailContent, EmailUrl, Job, new_id, utcnow
from ..domain.enums import JobStatus, ProcessingStatus, Provider
from ..domain.messages import AnalysisResult
from . import queue
from .context import Context
from .sync import load_content
from .tokens import AccountGone

ANALYZE = "analyze"
ATTEMPTS = 60
MAX_URLS = 200


def request(session: Session, account_id: str, email_id: str, *, again: bool = False) -> bool:
    if again:
        waiting = session.scalar(select(Job).where(Job.kind == ANALYZE, Job.idempotency_key.startswith(f"{account_id}:{email_id}"), Job.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value])).limit(1))
        if waiting is not None:
            session.execute(update(Job).where(Job.id == waiting.id, Job.status == JobStatus.QUEUED.value).values(run_at=utcnow()).execution_options(synchronize_session=False))
            return False
    key = f"{account_id}:{email_id}:{new_id()}" if again else f"{account_id}:{email_id}"
    return queue.enqueue(session, ANALYZE, key, {"account_id": account_id, "email_id": email_id}, max_attempts=ATTEMPTS)


def request_waiting(session: Session, limit: int = 200) -> int:
    """Emails stored before there was an analysis, or whose job was lost."""
    rows = session.execute(
        select(Email.id, Email.email_account_id).join(EmailContent, EmailContent.email_id == Email.id).outerjoin(Job, (Job.kind == ANALYZE) & (Job.idempotency_key == Email.email_account_id + ":" + Email.id))
        .where(Email.processing_status == ProcessingStatus.PENDING.value, Job.id.is_(None)).limit(limit)).all()
    return sum(request(session, account_id, email_id) for email_id, account_id in rows)


def analyze_email(context: Context, email_id: str) -> None:
    with context.sessions() as session:
        row = session.execute(select(Email, EmailAccount.provider, EmailAccount.email_address).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(Email.id == email_id)).one_or_none()
        if row is None:
            raise AccountGone
        email, provider, mailbox = row
        content = load_content(context, session, email_id)
    if content is None:
        return  # past its retention; the purge has recorded it
    findings = engine.check(content, Provider(provider), mailbox)
    try:
        result = engine.analyze(findings, context.classifier)
    except ModelUnavailable:
        _keep(context, email, findings, engine.analyze(findings, None), provisional=True)
        raise
    _keep(context, email, findings, result, provisional=False)


def _keep(context: Context, email: Email, findings: engine.Findings, result: AnalysisResult, *, provisional: bool) -> None:
    with context.sessions() as session:
        # Locked: one analysis of an email is written at a time.
        if session.scalar(select(Email.id).where(Email.id == email.id).with_for_update()) is None:
            raise AccountGone
        latest = latest_for(session, email.id)
        if provisional and latest is not None:
            return  # nothing new to say; a result with the model must not be replaced by one without
        session.add(EmailAnalysis(
            email_id=email.id, classification=result.classification.value, severity=result.severity.value, confidence_score=result.confidence, authentication_results=findings.auth.as_dict(),
            suspicious_indicators=[item.model_dump(mode="json") for item in result.evidence], explanation=result.explanation, recommended_action=result.recommended_action, model_version=result.model_version[:120],
        ))
        if latest is None:
            session.execute(delete(EmailUrl).where(EmailUrl.email_id == email.id))
            session.add_all(_urls(context, email.id, findings.links))
        session.execute(update(Email).where(Email.id == email.id).values(processing_status=ProcessingStatus.ANALYZED.value).execution_options(synchronize_session=False))
        session.commit()


def _urls(context: Context, email_id: str, links: list[ParsedLink]) -> list[EmailUrl]:
    unique = {item.link.url: item for item in links if item.scheme in {"http", "https"}}
    return [EmailUrl(email_id=email_id, original_url_encrypted=context.vault.seal(url, owner=email_id, purpose="url"), normalized_domain=item.domain[:253]) for url, item in list(unique.items())[:MAX_URLS]]


def latest_for(session: Session, email_id: str) -> EmailAnalysis | None:
    return session.scalar(select(EmailAnalysis).where(EmailAnalysis.email_id == email_id).order_by(EmailAnalysis.analyzed_at.desc(), EmailAnalysis.id.desc()).limit(1))


def awaiting_model(row: EmailAnalysis) -> bool:
    return row.model_version == decision.NO_MODEL
