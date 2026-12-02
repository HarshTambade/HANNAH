from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select

from ..db.models import AuditLog
from ..services import settings as settings_service
from .deps import Caller, DbSession, Person

router = APIRouter(prefix="/api/v1")


class SettingsOut(settings_service.SecuritySettings):
    # The operator's emergency switch. While true, automatic quarantine is off whatever the setting says.
    automation_disabled_by_operator: bool


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    actor_type: str
    action: str
    target_type: str
    target_id: str | None
    result: str
    detail: dict
    timestamp: datetime
    correlation_id: str


def _settings_out(request: Request, value: settings_service.SecuritySettings) -> SettingsOut:
    return SettingsOut(**value.model_dump(), automation_disabled_by_operator=request.app.state.config.automation_disabled)


@router.get("/settings/security")
def get_settings(request: Request, caller: Caller, db: DbSession) -> SettingsOut:
    return _settings_out(request, settings_service.read(db, caller.user_id))


@router.patch("/settings/security")
def patch_settings(request: Request, patch: settings_service.SecuritySettingsPatch, person: Person, db: DbSession) -> SettingsOut:
    updated = settings_service.update(db, person, patch)
    db.commit()
    return _settings_out(request, updated)


@router.get("/audit-logs")
def list_audit(caller: Caller, db: DbSession, limit: Annotated[int, Query(ge=1, le=200)] = 50, before: AwareDatetime | None = None) -> list[AuditOut]:
    query = select(AuditLog).where(AuditLog.user_id == caller.user_id)
    if before is not None:
        query = query.where(AuditLog.timestamp < before)
    return [AuditOut.model_validate(row) for row in db.scalars(query.order_by(AuditLog.timestamp.desc(), AuditLog.id.desc()).limit(limit))]
