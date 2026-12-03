"""Analyzing stored emails and keeping the results.

The fixed checks always give a result. When the local model isn't available that
result is kept, and the job waits and tries again with the model.
"""
from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..analysis import decision, engine
from ..analysis.links import ParsedLink
from ..analysis.ollama import ModelUnavailable
from ..db.models import Email, EmailAccount, EmailAnalysis, EmailAttachment, EmailContent, EmailUrl, Job, SenderReputation, new_id, utcnow
from ..domain.enums import Classification, JobStatus, ProcessingStatus, Provider, Reputation, ScanStatus, Severity
from ..domain.messages import AnalysisResult, AttachmentInfo, Evidence
from ..intel.enrich import Enrichment
from . import blocklist, queue, response, settings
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
    found = _enrich(context, email, provider, findings)
    extra, unchecked = (found.evidence, found.unchecked) if found else ([], False)
    with context.sessions() as session:
        extra = extra + history(session, email.email_account_id, email.sender_email)
        owner = session.scalar(select(EmailAccount.user_id).where(EmailAccount.id == email.email_account_id))
        hashes = [item.sha256 for item in (found.attachments if found else []) if item.sha256]
        extra = extra + blocklist.checks(session, owner, sender=email.sender_email, sending_ip=findings.auth.sending_ip, hosts=[item.host for item in findings.links if item.host], hashes=hashes)
    try:
        result = engine.analyze(findings, context.classifier, extra, unchecked=unchecked)
    except ModelUnavailable:
        _keep(context, email, findings, engine.analyze(findings, None, extra, unchecked=unchecked), found, provisional=True)
        raise
    _keep(context, email, findings, result, found, provisional=False)


def _enrich(context: Context, email: Email, provider: str, findings: engine.Findings) -> Enrichment | None:
    if context.intel is None:
        return None
    with context.sessions() as session:
        account = session.get(EmailAccount, email.email_account_id)
        privacy = settings.read(session, account.user_id).privacy_settings if account else None
    if account is None:
        raise AccountGone
    limit = context.intel.max_attachment_bytes

    def download(item: AttachmentInfo) -> bytes:
        try:
            return context.mailbox(account.id, provider).attachment(email.provider_message_id, item.provider_attachment_id, limit)
        except AccountGone:
            raise ValueError("the mailbox was disconnected") from None

    return context.intel.enrich(findings, download, lookups=privacy.threat_intelligence_lookups, expand=privacy.expand_short_links)


def _keep(context: Context, email: Email, findings: engine.Findings, result: AnalysisResult, found: Enrichment | None, *, provisional: bool) -> None:
    with context.sessions() as session:
        # Locked: one analysis of an email is written at a time.
        if session.scalar(select(Email.id).where(Email.id == email.id).with_for_update()) is None:
            raise AccountGone
        latest = latest_for(session, email.id)
        if provisional and latest is not None:
            return  # nothing new to say; a result with the model must not be replaced by one without
        analysis_id = new_id()
        session.add(EmailAnalysis(
            id=analysis_id, email_id=email.id, classification=result.classification.value, severity=result.severity.value, confidence_score=result.confidence, authentication_results=findings.auth.as_dict(),
            suspicious_indicators=[item.model_dump(mode="json") for item in result.evidence], explanation=result.explanation, recommended_action=result.recommended_action, model_version=result.model_version[:120],
        ))
        if latest is None or found is not None:
            session.execute(delete(EmailUrl).where(EmailUrl.email_id == email.id))
            session.add_all(_urls(context, email.id, findings.links, found))
        if found is not None:
            for check in found.attachments:
                session.execute(update(EmailAttachment).where(EmailAttachment.email_id == email.id, EmailAttachment.provider_reference == check.reference).values(
                    sha256=check.sha256, detected_mime_type=check.mime, scan_status=check.status.value, scan_result={"scanners": check.scanners, "found": check.codes}).execution_options(synchronize_session=False))
        if latest is None:
            _sender(session, email, result)
        session.execute(update(Email).where(Email.id == email.id).values(processing_status=ProcessingStatus.ANALYZED.value).execution_options(synchronize_session=False))
        # What happens next is decided from this result, in its own job.
        response.request(session, email.email_account_id, analysis_id)
        session.commit()


def _urls(context: Context, email_id: str, links: list[ParsedLink], found: Enrichment | None) -> list[EmailUrl]:
    unique = {item.link.url: item for item in links if item.scheme in {"http", "https"}}
    rows = []
    for url, item in list(unique.items())[:MAX_URLS]:
        reputation, status, where = (found.links.get(url) if found else None) or (Reputation.UNKNOWN, ScanStatus.PENDING, None)
        # Where a short link goes is sealed like the link itself.
        redirect = {"hops": len(where.get("hops", [])), "final_host": where.get("final_host"), "error": where.get("error")} if where else None
        rows.append(EmailUrl(email_id=email_id, original_url_encrypted=context.vault.seal(url, owner=email_id, purpose="url"), normalized_domain=item.domain[:253], reputation=reputation.value, threat_status=status.value, redirect_result=redirect))
    return rows


_SIGNAL = {Classification.LEGITIMATE: 1.0, Classification.TRANSACTIONAL: 1.0, Classification.NEWSLETTER: 0.5, Classification.PROMOTIONAL: 0.5, Classification.SPAM: -0.3, Classification.SUSPICIOUS: -0.5}


def _sender(session: Session, email: Email, result: AnalysisResult) -> None:
    """A moving score per sender and person, from what their messages turned out to be. Only ever used against a sender, never for one."""
    if not email.sender_email:
        return
    signal = -1.0 if result.classification in decision.MALICIOUS else _SIGNAL.get(result.classification)
    if signal is None:
        return
    user_id = session.scalar(select(EmailAccount.user_id).where(EmailAccount.id == email.email_account_id))
    row = session.scalar(select(SenderReputation).where(SenderReputation.user_id == user_id, SenderReputation.sender_email == email.sender_email))
    if row is None:
        try:
            with session.begin_nested():
                session.add(SenderReputation(user_id=user_id, sender_email=email.sender_email, sender_domain=email.sender_email.rpartition("@")[2][:253], reputation_score=round(signal * 0.5, 3)))
        except IntegrityError:
            pass
        return
    row.reputation_score = round(max(-1.0, min(1.0, 0.7 * row.reputation_score + 0.3 * signal)), 3)


def history(session: Session, account_id: str, sender: str) -> list[Evidence]:
    """What earlier messages from this sender turned out to be."""
    user_id = session.scalar(select(EmailAccount.user_id).where(EmailAccount.id == account_id))
    row = session.scalar(select(SenderReputation).where(SenderReputation.user_id == user_id, SenderReputation.sender_email == sender)) if sender else None
    if row is not None and (row.trust_status == "blocked" or row.reputation_score <= -0.5):
        return [Evidence(source="history", code="sender_history", detail=f"Earlier messages from {sender} were judged harmful.", severity=Severity.MEDIUM)]
    return []


def latest_for(session: Session, email_id: str) -> EmailAnalysis | None:
    return session.scalar(select(EmailAnalysis).where(EmailAnalysis.email_id == email_id).order_by(EmailAnalysis.analyzed_at.desc(), EmailAnalysis.id.desc()).limit(1))


def awaiting_model(row: EmailAnalysis) -> bool:
    return row.model_version == decision.NO_MODEL
