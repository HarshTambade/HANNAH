"""Alerts: what each one says, who is told, on which device, and the daily summary.

What is sent off the dashboard, to a lock screen or a loudspeaker, is shortened and
has every number of four digits or more hidden: a subject can hold a one-time code.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..db.models import Email, EmailAccount, EmailAnalysis, QuarantinedEmail, SecurityAction, SecurityAlert, User, utcnow
from ..domain.enums import ActionStatus, ActionType, Classification, NotificationStatus, ProcessingStatus, QuarantineStatus, Severity
from ..security.redaction import mask_codes, redact
from . import queue, settings
from .context import Context

SUMMARY = "daily_summary"
_ORDER = list(Severity)
_DIGITS = re.compile(r"\d[\d\s-]{2,}\d")
_PHRASE = {
    Classification.PHISHING: "tries to trick you into signing in or clicking a link", Classification.CREDENTIAL_THEFT: "asks for a password or a code",
    Classification.MALWARE_DELIVERY: "carries a dangerous file", Classification.IMPERSONATION: "pretends to be someone else",
    Classification.BUSINESS_EMAIL_COMPROMISE: "asks for money or new bank details while pretending to be someone you know", Classification.FINANCIAL_FRAUD: "is a money scam",
    Classification.SUSPICIOUS: "looks suspicious", Classification.UNKNOWN: "couldn't be judged with confidence", Classification.SPAM: "is spam",
}


def hide_numbers(text: str) -> str:
    """For a lock screen or speech: every run of four or more digits hidden, not only those next to the word "code"."""
    return _DIGITS.sub(lambda match: "••••" if sum(char.isdigit() for char in match.group()) >= 4 else match.group(), mask_codes(redact(text)))


class Deliver(BaseModel):
    dashboard: bool
    desktop: bool
    android: bool
    voice: bool


class AlertOut(BaseModel):
    id: str
    kind: str
    severity: Severity
    title: str
    created_at: datetime
    acknowledged_at: datetime | None
    notification_status: NotificationStatus
    email_id: str | None
    subject: str | None
    sender: str | None
    account: str | None
    category: str | None
    confidence: float | None
    reason: str
    evidence: list[str]
    action_taken: str
    next_step: str
    quarantine_id: str | None
    # Shortened and with numbers hidden: for a lock screen.
    notification_text: str
    # For speaking aloud: no subject, no address, no numbers.
    spoken: str
    deliver: Deliver


def _action_taken(actions: list[SecurityAction], held: QuarantinedEmail | None) -> tuple[str, str]:
    """What HANNAH did, and what the person should do now."""
    if held is not None and held.quarantine_status == QuarantineStatus.QUARANTINED.value:
        what = "Held for your review in quarantine." if held.kind == "review" else "Quarantined: moved out of your inbox."
        return what, "Release it from quarantine if you expected this email; otherwise there is nothing to do." if held.kind != "review" else "Review it: release it if it is genuine, or report it."
    if held is not None and held.quarantine_status == QuarantineStatus.RELEASED.value:
        return "You released it from quarantine.", "Nothing to do."
    failed = next((item for item in reversed(actions) if item.action_type == ActionType.QUARANTINE.value and item.action_status in {ActionStatus.FAILED.value, ActionStatus.UNVERIFIED.value}), None)
    if failed is not None:
        return f"Couldn't quarantine it. {failed.action_reason}"[:300], "Don't open it, its links or its attachments. Turn on protection for this mailbox, or quarantine it yourself."
    if any(item.action_type == ActionType.FLAG.value for item in actions):
        return "Marked as suspicious; it is still in your inbox.", "Don't open its links or attachments. If it claims to be from someone you know, check with them another way."
    return "Nothing yet.", "Review it in HANNAH."


def _deliver(alert: SecurityAlert, preferences: settings.AlertPreferences) -> Deliver:
    severity = Severity(alert.severity)
    if alert.kind == SUMMARY:
        return Deliver(dashboard=True, desktop=preferences.desktop and preferences.daily_summary, android=preferences.android and preferences.daily_summary, voice=False)
    loud = _ORDER.index(severity) >= _ORDER.index(preferences.minimum_severity)
    # Only the worst are spoken.
    return Deliver(dashboard=preferences.dashboard, desktop=loud and preferences.desktop, android=loud and preferences.android, voice=loud and preferences.voice and severity in {Severity.HIGH, Severity.CRITICAL})


def describe(session: Session, alert: SecurityAlert, preferences: settings.AlertPreferences) -> AlertOut:
    deliver = _deliver(alert, preferences)
    if alert.email_id is None:
        text = hide_numbers(alert.description)
        return AlertOut(id=alert.id, kind=alert.kind, severity=alert.severity, title=alert.title, created_at=alert.created_at, acknowledged_at=alert.acknowledged_at, notification_status=alert.notification_status, email_id=None, subject=None, sender=None, account=None,
                        category=None, confidence=None, reason=alert.description, evidence=[], action_taken="", next_step="", quarantine_id=None, notification_text=text[:240], spoken=f"HANNAH security summary. {text}"[:400], deliver=deliver)
    email, mailbox = session.execute(select(Email, EmailAccount.email_address).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(Email.id == alert.email_id)).one()
    analysis = session.scalar(select(EmailAnalysis).where(EmailAnalysis.email_id == email.id).order_by(EmailAnalysis.analyzed_at.desc(), EmailAnalysis.id.desc()).limit(1))
    actions = session.scalars(select(SecurityAction).where(SecurityAction.email_id == email.id).order_by(SecurityAction.created_at)).all()
    held = session.scalar(select(QuarantinedEmail).where(QuarantinedEmail.email_id == email.id).order_by(QuarantinedEmail.quarantine_timestamp.desc()).limit(1))
    taken, next_step = _action_taken(actions, held)
    category = Classification(analysis.classification) if analysis else None
    evidence = [mask_codes(item.get("detail", "")) for item in (analysis.suspicious_indicators if analysis else []) if item.get("severity") in {"low", "medium", "high", "critical"}][:5]
    reason = mask_codes(analysis.explanation.split("\n", 1)[0]) if analysis else alert.description
    who = email.sender_name or email.sender_email.rpartition("@")[2] or "an unknown sender"
    phrase = _PHRASE.get(category, "needs your attention") if category else "needs your attention"
    spoken_action = next((said for start, said in (("Quarantined", "I quarantined"), ("Held for", "I'm holding"), ("Marked as", "I marked as suspicious"), ("Couldn't", "I couldn't quarantine")) if taken.startswith(start)), "I found")
    spoken = hide_numbers(f"HANNAH security alert. {spoken_action} an email from {who} that {phrase}. Please don't open its links or attachments.")
    return AlertOut(
        id=alert.id, kind=alert.kind, severity=alert.severity, title=mask_codes(alert.title), created_at=alert.created_at, acknowledged_at=alert.acknowledged_at, notification_status=alert.notification_status,
        email_id=email.id, subject=mask_codes(email.subject), sender=email.sender_email, account=mailbox, category=category.value if category else None, confidence=analysis.confidence_score if analysis else None,
        reason=reason, evidence=evidence, action_taken=taken, next_step=next_step, quarantine_id=held.id if held is not None and held.quarantine_status == QuarantineStatus.QUARANTINED.value else None,
        notification_text=hide_numbers(f"{taken} From {who}: {email.subject}")[:240], spoken=spoken[:400], deliver=deliver,
    )


def visible(session: Session, user_id: str):
    return select(SecurityAlert).where(SecurityAlert.user_id == user_id)


def claim(context: Context, user_id: str, channel: str) -> list[AlertOut]:
    """Alerts this device should show now. Each is given to one device only, so a person isn't told twice."""
    with context.sessions() as session:
        preferences = settings.read(session, user_id).alert_preferences
        rows = session.scalars(visible(session, user_id).where(SecurityAlert.notification_status == NotificationStatus.PENDING.value, SecurityAlert.acknowledged_at.is_(None)).order_by(SecurityAlert.created_at).limit(20)).all()
        out = []
        for row in rows:
            described = describe(session, row, preferences)
            wanted = described.deliver.desktop if channel == "desktop" else described.deliver.android if channel == "android" else described.deliver.dashboard
            if not (described.deliver.desktop or described.deliver.android or described.deliver.voice):
                # Below what the person wants to be told about: it stays on the dashboard only.
                session.execute(update(SecurityAlert).where(SecurityAlert.id == row.id, SecurityAlert.notification_status == NotificationStatus.PENDING.value).values(notification_status=NotificationStatus.SUPPRESSED.value))
                continue
            if not wanted:
                continue
            taken = session.execute(update(SecurityAlert).where(SecurityAlert.id == row.id, SecurityAlert.notification_status == NotificationStatus.PENDING.value).values(notification_status=NotificationStatus.SENT.value, notified_at=utcnow()))
            if taken.rowcount:
                out.append(described.model_copy(update={"notification_status": NotificationStatus.SENT}))
        session.commit()
        return out


# ---------- the daily summary ----------
def numbers(session: Session, user_id: str, since: datetime) -> dict[str, int]:
    accounts = select(EmailAccount.id).where(EmailAccount.user_id == user_id)
    emails = select(Email.id).where(Email.email_account_id.in_(accounts), Email.created_at >= since)
    latest = select(EmailAnalysis.email_id, func.max(EmailAnalysis.analyzed_at).label("at")).where(EmailAnalysis.email_id.in_(emails)).group_by(EmailAnalysis.email_id).subquery()
    results = session.execute(select(EmailAnalysis.classification, EmailAnalysis.recommended_action).join(latest, (EmailAnalysis.email_id == latest.c.email_id) & (EmailAnalysis.analyzed_at == latest.c.at))).all()
    from ..analysis import decision
    return {
        "analyzed": len(results), "threats": sum(Classification(kind) in decision.MALICIOUS for kind, _ in results), "suspicious": sum(kind == Classification.SUSPICIOUS.value for kind, _ in results),
        "review": sum(action == "review" for _, action in results),
        "quarantined": session.scalar(select(func.count()).select_from(QuarantinedEmail).where(QuarantinedEmail.email_id.in_(select(Email.id).where(Email.email_account_id.in_(accounts))), QuarantinedEmail.quarantine_timestamp >= since, QuarantinedEmail.quarantine_status == QuarantineStatus.QUARANTINED.value)),
        "not_read": session.scalar(select(func.count()).select_from(Email).where(Email.id.in_(emails), Email.processing_status == ProcessingStatus.FAILED.value)),
        "open_alerts": session.scalar(select(func.count()).select_from(SecurityAlert).where(SecurityAlert.user_id == user_id, SecurityAlert.acknowledged_at.is_(None), SecurityAlert.kind != SUMMARY)),
    }


def summary_text(found: dict[str, int]) -> str:
    parts = [f"{found['analyzed']} email{'s' if found['analyzed'] != 1 else ''} checked", f"{found['threats']} threat{'s' if found['threats'] != 1 else ''}", f"{found['suspicious']} suspicious", f"{found['quarantined']} quarantined"]
    tail = []
    if found["review"]:
        tail.append(f"{found['review']} waiting for your review")
    if found["not_read"]:
        tail.append(f"{found['not_read']} couldn't be checked")
    if found["open_alerts"]:
        tail.append(f"{found['open_alerts']} open alert{'s' if found['open_alerts'] != 1 else ''}")
    return "In the last 24 hours: " + ", ".join(parts) + "." + (" " + "; ".join(tail).capitalize() + "." if tail else "")


def schedule_summaries(session: Session, now: datetime | None = None) -> int:
    now = now or utcnow()
    queued = 0
    for user_id in session.scalars(select(User.id)).all():
        preferences = settings.read(session, user_id).alert_preferences
        if preferences.daily_summary and now.hour >= preferences.daily_summary_hour_utc:
            queued += queue.enqueue(session, SUMMARY, f"summary:{user_id}:{now.date().isoformat()}", {"user_id": user_id, "day": now.date().isoformat()})
    return queued


def write_summary(context: Context, user_id: str, day: str) -> None:
    with context.sessions() as session:
        if session.get(User, user_id) is None:
            return
        end = datetime.fromisoformat(day).replace(tzinfo=UTC) + timedelta(days=1)
        found = numbers(session, user_id, min(end, utcnow()) - timedelta(days=1))
        if not found["analyzed"] and not found["open_alerts"]:
            return  # nothing to say
        session.add(SecurityAlert(user_id=user_id, email_id=None, kind=SUMMARY, severity=Severity.INFO.value, title=f"Email security summary for {day}", description=summary_text(found), notification_status=NotificationStatus.PENDING.value))
        session.commit()
