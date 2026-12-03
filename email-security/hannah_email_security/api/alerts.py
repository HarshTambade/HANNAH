from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import update

from ..db.models import SecurityAlert, utcnow
from ..errors import ServiceError
from ..services import alerts, audit, settings
from .deps import Caller, DbSession, Person
from .mailboxes import Ctx

router = APIRouter(prefix="/api/v1")


@router.get("/alerts")
def list_alerts(caller: Caller, db: DbSession, state: Literal["open", "all"] = "open", limit: Annotated[int, Query(ge=1, le=200)] = 50) -> list[alerts.AlertOut]:
    query = alerts.visible(db, caller.user_id)
    if state == "open":
        query = query.where(SecurityAlert.acknowledged_at.is_(None))
    preferences = settings.read(db, caller.user_id).alert_preferences
    return [alerts.describe(db, row, preferences) for row in db.scalars(query.order_by(SecurityAlert.created_at.desc()).limit(limit))]


class ClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal["desktop", "android", "web"]


@router.post("/alerts/claim")
def claim(body: ClaimIn, caller: Caller, context: Ctx) -> list[alerts.AlertOut]:
    """The alerts this device should notify about now. Another device asking gets none of the same ones."""
    return alerts.claim(context, caller.user_id, body.channel)


@router.post("/alerts/{alert_id}/acknowledge")
def acknowledge(alert_id: str, person: Person, db: DbSession) -> alerts.AlertOut:
    row = db.scalar(alerts.visible(db, person.user_id).where(SecurityAlert.id == alert_id))
    if row is None:
        raise ServiceError(404, "That alert doesn't exist.", "not-found")
    if row.acknowledged_at is None:
        db.execute(update(SecurityAlert).where(SecurityAlert.id == alert_id).values(acknowledged_at=utcnow()))
        audit.record(db, user_id=person.user_id, actor=audit.actor_of(person), action="alert.acknowledged", target_type="security_alert", target_id=alert_id)
        db.commit()
        db.refresh(row)
    return alerts.describe(db, row, settings.read(db, person.user_id).alert_preferences)


@router.get("/reports/daily")
def daily(caller: Caller, db: DbSession) -> dict[str, object]:
    found = alerts.numbers(db, caller.user_id, utcnow() - timedelta(days=1))
    return {**found, "summary": alerts.summary_text(found)}
