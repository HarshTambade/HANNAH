"""Quarantine, threats and blocks. Reading is open to a developer key; every change needs a signed-in person."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select

from ..analysis import decision
from ..db.models import Email, EmailAccount, EmailAnalysis, QuarantinedEmail, SecurityAction, ThreatIndicator
from ..domain.enums import ActionStatus, ActionType, Classification, IndicatorStatus, IndicatorType, QuarantineStatus, Severity
from ..errors import ServiceError
from ..security.redaction import MaskedText
from ..services import analysis, response
from .deps import Caller, DbSession, Person
from .mailboxes import AnalysisOut, Ctx, get_analysis

router = APIRouter(prefix="/api/v1")


class QuarantineOut(BaseModel):
    id: str
    email_id: str
    email_account_id: str
    sender_email: str
    subject: MaskedText
    received_at: datetime
    quarantine_reason: str
    quarantine_timestamp: datetime
    quarantine_status: QuarantineStatus
    kind: str
    released_at: datetime | None


def _quarantine_out(row: QuarantinedEmail, email: Email) -> QuarantineOut:
    return QuarantineOut(id=row.id, email_id=email.id, email_account_id=email.email_account_id, sender_email=email.sender_email, subject=email.subject, received_at=email.received_at, quarantine_reason=row.quarantine_reason,
                         quarantine_timestamp=row.quarantine_timestamp, quarantine_status=row.quarantine_status, kind=row.kind, released_at=row.released_at)


@router.get("/quarantine")
def list_quarantine(caller: Caller, db: DbSession, status: QuarantineStatus | None = QuarantineStatus.QUARANTINED, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[QuarantineOut]:
    query = select(QuarantinedEmail, Email).join(Email, QuarantinedEmail.email_id == Email.id).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(EmailAccount.user_id == caller.user_id)
    if status is not None:
        query = query.where(QuarantinedEmail.quarantine_status == status.value)
    return [_quarantine_out(row, email) for row, email in db.execute(query.order_by(QuarantinedEmail.quarantine_timestamp.desc()).limit(limit)).all()]


def _one(context, quarantine_id: str) -> QuarantineOut:
    with context.sessions() as session:
        row, email = session.execute(select(QuarantinedEmail, Email).join(Email, QuarantinedEmail.email_id == Email.id).where(QuarantinedEmail.id == quarantine_id)).one()
        return _quarantine_out(row, email)


class ReleaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Tells HANNAH it was wrong about this sender.
    not_a_threat: StrictBool = False


@router.post("/quarantine/{quarantine_id}/release")
def release(quarantine_id: str, person: Person, context: Ctx, body: ReleaseIn | None = None) -> QuarantineOut:
    response.release(context, person, quarantine_id, not_a_threat=(body or ReleaseIn()).not_a_threat)
    return _one(context, quarantine_id)


@router.post("/quarantine/{quarantine_id}/report")
def report(quarantine_id: str, person: Person, context: Ctx) -> dict[str, object]:
    return response.report(context, person, quarantine_id)


@router.post("/quarantine/{quarantine_id}/delete")
def delete(quarantine_id: str, person: Person, context: Ctx) -> QuarantineOut:
    """To the mailbox's bin, where the provider keeps it for a while. Never deleted for good."""
    response.to_bin(context, person, quarantine_id)
    return _one(context, quarantine_id)


@router.post("/emails/{email_id}/quarantine")
def quarantine_email(email_id: str, person: Person, context: Ctx) -> QuarantineOut:
    row = response.quarantine_by_person(context, person, email_id)
    return _one(context, row.id)


# ---------- threats ----------
class ActionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    action_type: ActionType
    action_status: ActionStatus
    action_reason: str
    created_at: datetime
    completed_at: datetime | None


class ThreatOut(BaseModel):
    email_id: str
    email_account_id: str
    sender_email: str
    subject: MaskedText
    received_at: datetime
    classification: Classification
    severity: Severity
    recommended_action: str
    analyzed_at: datetime


class ThreatDetail(ThreatOut):
    analysis: AnalysisOut
    actions: list[ActionOut]
    quarantine: QuarantineOut | None


_THREATS = [item.value for item in (*decision.MALICIOUS, Classification.SUSPICIOUS)]


@router.get("/threats")
def list_threats(caller: Caller, db: DbSession, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[ThreatOut]:
    """Emails whose latest analysis found a threat or a sign of one."""
    rows = db.execute(select(Email, EmailAnalysis).join(EmailAccount, Email.email_account_id == EmailAccount.id).join(EmailAnalysis, EmailAnalysis.email_id == Email.id)
                      .where(EmailAccount.user_id == caller.user_id).order_by(EmailAnalysis.analyzed_at.desc()).limit(limit * 4)).all()
    out, seen = [], set()
    for email, row in rows:
        if email.id in seen:
            continue
        seen.add(email.id)
        if row.classification in _THREATS:
            out.append(ThreatOut(email_id=email.id, email_account_id=email.email_account_id, sender_email=email.sender_email, subject=email.subject, received_at=email.received_at, classification=row.classification, severity=row.severity, recommended_action=row.recommended_action, analyzed_at=row.analyzed_at))
    return out[:limit]


@router.get("/threats/{email_id}")
def get_threat(email_id: str, caller: Caller, db: DbSession) -> ThreatDetail:
    found = get_analysis(email_id, caller, db)
    email = db.get(Email, email_id)
    latest = analysis.latest_for(db, email_id)
    actions = db.scalars(select(SecurityAction).where(SecurityAction.email_id == email_id).order_by(SecurityAction.created_at)).all()
    held = db.scalar(select(QuarantinedEmail).where(QuarantinedEmail.email_id == email_id).order_by(QuarantinedEmail.quarantine_timestamp.desc()).limit(1))
    return ThreatDetail(email_id=email.id, email_account_id=email.email_account_id, sender_email=email.sender_email, subject=email.subject, received_at=email.received_at, classification=latest.classification, severity=latest.severity,
                        recommended_action=latest.recommended_action, analyzed_at=latest.analyzed_at, analysis=found, actions=[ActionOut.model_validate(item) for item in actions], quarantine=_quarantine_out(held, email) if held else None)


# ---------- blocks ----------
class IndicatorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    indicator_type: IndicatorType
    indicator_value: str
    status: IndicatorStatus
    evidence_source: str
    threat_category: str | None
    note: str
    first_seen: datetime
    last_seen: datetime
    expires_at: datetime | None
    provider_filters: int = 0

    @classmethod
    def of(cls, row: ThreatIndicator):
        fields = {name: getattr(row, name) for name in cls.model_fields if name != "provider_filters"}
        return cls(**fields, provider_filters=len(row.provider_filters or {}))


@router.get("/threat-indicators")
def list_indicators(caller: Caller, db: DbSession, status: IndicatorStatus | None = None, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> list[IndicatorOut]:
    query = select(ThreatIndicator).where(ThreatIndicator.user_id == caller.user_id)
    if status is not None:
        query = query.where(ThreatIndicator.status == status.value)
    return [IndicatorOut.of(row) for row in db.scalars(query.order_by(ThreatIndicator.last_seen.desc()).limit(limit))]


class BlockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    indicator_type: Literal["sender_email", "sender_domain", "url_hostname", "infrastructure_ip", "file_sha256"]
    value: str = Field(min_length=1, max_length=320)
    # Empty: until removed. Required for a sending server's address.
    days: int | None = Field(default=None, ge=1, le=3650)
    # Also create the provider's own filter where HANNAH may (senders and domains only).
    provider_filter: StrictBool = True
    note: str = Field(default="", max_length=500)


@router.post("/threat-indicators/block", status_code=201)
def block(body: BlockIn, person: Person, context: Ctx) -> IndicatorOut:
    return IndicatorOut.of(response.block(context, person, IndicatorType(body.indicator_type), body.value, days=body.days, provider_filter=body.provider_filter, note=body.note))


@router.delete("/threat-indicators/{indicator_id}")
def unblock(indicator_id: str, person: Person, context: Ctx) -> IndicatorOut:
    row = response.unblock(context, person, indicator_id)
    if row.status != IndicatorStatus.REMOVED.value:
        raise ServiceError(500, "The block wasn't removed.", "internal")
    return IndicatorOut.of(row)
