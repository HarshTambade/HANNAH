from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from ..db.models import AuditLog
from ..domain.enums import ActorType
from ..logs import correlation_id
from ..security.identity import Identity
from ..security.redaction import redact_value


def record(session: Session, *, user_id: str | None, actor: ActorType, action: str, target_type: str, target_id: str | None = None, result: str = "ok", detail: dict[str, Any] | None = None) -> None:
    """Add an audit record to the caller's transaction, so a change and its record are saved together or not at all."""
    session.add(AuditLog(user_id=user_id, actor_type=actor.value, action=action, target_type=target_type, target_id=target_id, result=result, detail=redact_value(detail or {}), correlation_id=correlation_id.get()))


def actor_of(identity: Identity) -> ActorType:
    return ActorType.USER if identity.is_person else ActorType.API_KEY
