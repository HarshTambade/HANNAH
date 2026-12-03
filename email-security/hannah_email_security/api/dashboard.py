"""What the security dashboard reads: figures, trends, scanned attachments and links, and what is set up.

Every figure counts each email once, by its latest analysis, and only the caller's own mail.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..analysis import decision
from ..db.models import Email, EmailAccount, EmailAnalysis, EmailAttachment, EmailUrl, QuarantinedEmail, SecurityAction, SecurityAlert, ThreatIndicator, utcnow
from ..domain.enums import ActionType, Classification, IndicatorStatus, Provider, QuarantineStatus, ScanStatus
from ..intel.scanners import ClamAV
from ..providers import oauth
from ..security.redaction import MaskedText
from ..services import push
from .deps import Caller, DbSession

router = APIRouter(prefix="/api/v1")
Days = Annotated[int, Query(ge=1, le=365)]
_PHISHING = {Classification.PHISHING.value, Classification.CREDENTIAL_THEFT.value, Classification.IMPERSONATION.value, Classification.BUSINESS_EMAIL_COMPROMISE.value, Classification.FINANCIAL_FRAUD.value}
_BENIGN = {item.value for item in decision.BENIGN}


def _latest(session: Session, user_id: str, since: datetime):
    """(email id, when HANNAH got it, classification, recommended action) by each email's latest analysis.

    Periods count from when HANNAH got an email: a sender can set the date an email says it was sent.
    """
    newest = (select(EmailAnalysis.email_id, func.max(EmailAnalysis.analyzed_at).label("at")).join(Email, Email.id == EmailAnalysis.email_id).join(EmailAccount, Email.email_account_id == EmailAccount.id)
              .where(EmailAccount.user_id == user_id, Email.created_at >= since).group_by(EmailAnalysis.email_id).subquery())
    return session.execute(select(Email.id, Email.created_at, EmailAnalysis.classification, EmailAnalysis.recommended_action)
                           .join(newest, (EmailAnalysis.email_id == newest.c.email_id) & (EmailAnalysis.analyzed_at == newest.c.at)).join(Email, Email.id == EmailAnalysis.email_id)).all()


def _mine(user_id: str):
    return select(Email.id).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(EmailAccount.user_id == user_id)


class Overview(BaseModel):
    days: int
    analyzed: int
    legitimate: int
    suspicious: int
    phishing: int
    malware: int
    unknown: int
    quarantined: int
    blocked_indicators: int
    false_positive_reports: int
    pending_reviews: int
    open_alerts: int
    accounts: int
    accounts_needing_attention: int


@router.get("/analytics/overview")
def overview(caller: Caller, db: DbSession, days: Days = 30) -> Overview:
    rows = _latest(db, caller.user_id, utcnow() - timedelta(days=days))
    mine = _mine(caller.user_id)
    review = {email_id for email_id, _, _, action in rows if action == decision.REVIEW}
    acknowledged = set(db.scalars(select(SecurityAlert.email_id).where(SecurityAlert.email_id.in_(review), SecurityAlert.acknowledged_at.is_not(None)))) if review else set()
    held_for_review = db.scalar(select(func.count()).select_from(QuarantinedEmail).where(QuarantinedEmail.email_id.in_(mine), QuarantinedEmail.kind == "review", QuarantinedEmail.quarantine_status == QuarantineStatus.QUARANTINED.value))
    accounts = db.scalars(select(EmailAccount.connection_status).where(EmailAccount.user_id == caller.user_id)).all()
    return Overview(
        days=days, analyzed=len(rows),
        legitimate=sum(kind in _BENIGN for _, _, kind, _ in rows), suspicious=sum(kind == Classification.SUSPICIOUS.value for _, _, kind, _ in rows),
        phishing=sum(kind in _PHISHING for _, _, kind, _ in rows), malware=sum(kind == Classification.MALWARE_DELIVERY.value for _, _, kind, _ in rows),
        unknown=sum(kind == Classification.UNKNOWN.value for _, _, kind, _ in rows),
        quarantined=db.scalar(select(func.count()).select_from(QuarantinedEmail).where(QuarantinedEmail.email_id.in_(mine), QuarantinedEmail.quarantine_status == QuarantineStatus.QUARANTINED.value)),
        blocked_indicators=db.scalar(select(func.count()).select_from(ThreatIndicator).where(ThreatIndicator.user_id == caller.user_id, ThreatIndicator.status == IndicatorStatus.BLOCKED.value, (ThreatIndicator.expires_at.is_(None)) | (ThreatIndicator.expires_at > utcnow()))),
        # A release where the person said HANNAH was wrong.
        false_positive_reports=db.scalar(select(func.count()).select_from(SecurityAction).where(SecurityAction.email_id.in_(mine), SecurityAction.action_type == ActionType.REPORT.value, SecurityAction.action_reason.like("%isn't a threat%"))),
        pending_reviews=len(review - acknowledged) + held_for_review,
        open_alerts=db.scalar(select(func.count()).select_from(SecurityAlert).where(SecurityAlert.user_id == caller.user_id, SecurityAlert.acknowledged_at.is_(None))),
        accounts=len(accounts), accounts_needing_attention=sum(status != "connected" for status in accounts),
    )


class TrendDay(BaseModel):
    day: date
    analyzed: int
    legitimate: int
    suspicious: int
    threats: int
    unknown: int


@router.get("/analytics/threat-trends")
def trends(caller: Caller, db: DbSession, days: Days = 30) -> list[TrendDay]:
    today = utcnow().date()
    first = today - timedelta(days=days - 1)
    found = {first + timedelta(days=offset): TrendDay(day=first + timedelta(days=offset), analyzed=0, legitimate=0, suspicious=0, threats=0, unknown=0) for offset in range(days)}
    since = datetime.combine(first, datetime.min.time()).replace(tzinfo=utcnow().tzinfo)
    for _, received, kind, _ in _latest(db, caller.user_id, since):
        bucket = found.get(received.date())
        if bucket is None:
            continue
        bucket.analyzed += 1
        if kind in _BENIGN:
            bucket.legitimate += 1
        elif kind == Classification.SUSPICIOUS.value:
            bucket.suspicious += 1
        elif kind == Classification.UNKNOWN.value or kind == Classification.SPAM.value:
            bucket.unknown += 1
        else:
            bucket.threats += 1
    return list(found.values())


class ScannedAttachment(BaseModel):
    id: str
    email_id: str
    subject: MaskedText
    sender_email: str
    filename: str
    file_size: int
    detected_mime_type: str | None
    sha256: str | None
    scan_status: ScanStatus
    scanners: dict[str, str]
    found: list[str]
    received_at: datetime


@router.get("/attachments")
def attachments(caller: Caller, db: DbSession, status: ScanStatus | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[ScannedAttachment]:
    query = select(EmailAttachment, Email).join(Email, EmailAttachment.email_id == Email.id).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(EmailAccount.user_id == caller.user_id)
    if status is not None:
        query = query.where(EmailAttachment.scan_status == status.value)
    rows = db.execute(query.order_by(Email.received_at.desc(), EmailAttachment.id).limit(limit)).all()
    return [ScannedAttachment(id=item.id, email_id=email.id, subject=email.subject, sender_email=email.sender_email, filename=item.filename, file_size=item.file_size, detected_mime_type=item.detected_mime_type, sha256=item.sha256,
                              scan_status=item.scan_status, scanners=(item.scan_result or {}).get("scanners", {}), found=(item.scan_result or {}).get("found", []), received_at=email.received_at) for item, email in rows]


class ScannedDomain(BaseModel):
    domain: str
    links: int
    emails: int
    worst_reputation: str
    worst_status: str
    last_seen: datetime


_WORST = ["malicious", "suspicious", "error", "unverified", "unknown", "pending", "unsupported", "clean"]


@router.get("/urls")
def urls(caller: Caller, db: DbSession, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[ScannedDomain]:
    """Link destinations by domain. Full addresses are sealed and never listed: they can hold personal tokens."""
    rows = db.execute(select(EmailUrl.normalized_domain, EmailUrl.reputation, EmailUrl.threat_status, Email.id, Email.received_at).join(Email, EmailUrl.email_id == Email.id)
                      .join(EmailAccount, Email.email_account_id == EmailAccount.id).where(EmailAccount.user_id == caller.user_id).order_by(Email.received_at.desc()).limit(5000)).all()
    grouped: dict[str, dict] = {}
    for domain, reputation, status, email_id, received in rows:
        entry = grouped.setdefault(domain, {"domain": domain, "links": 0, "emails": set(), "reputation": "clean", "status": "clean", "last_seen": received})
        entry["links"] += 1
        entry["emails"].add(email_id)
        entry["reputation"] = min(entry["reputation"], reputation, key=_WORST.index)
        entry["status"] = min(entry["status"], status, key=_WORST.index)
        entry["last_seen"] = max(entry["last_seen"], received)
    ordered = sorted(grouped.values(), key=lambda item: (_WORST.index(item["status"]), _WORST.index(item["reputation"]), -item["last_seen"].timestamp()))
    return [ScannedDomain(domain=item["domain"], links=item["links"], emails=len(item["emails"]), worst_reputation=item["reputation"], worst_status=item["status"], last_seen=item["last_seen"]) for item in ordered[:limit]]


class Integration(BaseModel):
    name: str
    configured: bool
    note: str


@router.get("/integrations/status")
def status(request: Request, caller: Caller) -> list[Integration]:
    """What this server has set up. Names and yes or no only; never a key or an address."""
    config = request.app.state.config
    clamav = config.clamav_address and ClamAV(config.clamav_address, timeout=2).available()
    keys = {"VirusTotal": config.virustotal_api_key, "URLhaus": config.urlhaus_auth_key, "AbuseIPDB": config.abuseipdb_api_key, "Google Safe Browsing": config.safe_browsing_api_key}
    return [
        Integration(name="Gmail", configured=oauth.configured(config, Provider.GMAIL), note="Instant notifications on" if push.enabled(config, "gmail") else "Checked every few minutes"),
        Integration(name="Outlook", configured=oauth.configured(config, Provider.OUTLOOK), note="Instant notifications on" if push.enabled(config, "outlook") else "Checked every few minutes"),
        Integration(name="Local model", configured=bool(config.ollama_url), note=config.ollama_model if config.ollama_url else "Fixed checks only"),
        *[Integration(name=name, configured=bool(key.get_secret_value()), note="Indicators only are sent" if key.get_secret_value() else "No key") for name, key in keys.items()],
        Integration(name="ClamAV", configured=bool(config.clamav_address), note="Reachable" if clamav else "Not reachable" if config.clamav_address else "Not set up"),
        Integration(name="YARA rules", configured=bool(config.yara_rules_dir), note="Set up" if config.yara_rules_dir else "Not set up"),
        Integration(name="Automatic actions", configured=not config.automation_disabled, note="Turned off for everyone by the operator" if config.automation_disabled else "On, within each person's settings"),
    ]
