"""Each person's security settings. A missing row means the safe defaults."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db.models import User, UserSecuritySettings
from ..domain.enums import Severity, UncertainPolicy
from ..security.identity import Identity
from . import audit


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AlertPreferences(_Strict):
    dashboard: bool = True
    desktop: bool = True
    android: bool = False
    voice: bool = False
    daily_summary: bool = True
    # The hour of the day, in UTC, after which the summary of the last 24 hours is written.
    daily_summary_hour_utc: int = Field(default=8, ge=0, le=23)
    minimum_severity: Severity = Severity.MEDIUM


class PrivacySettings(_Strict):
    """Anything that would send more than an indicator off this system is off until someone turns it on."""

    threat_intelligence_lookups: bool = True
    # Ask a known link-shortening service where its link goes. The destination itself is never opened.
    expand_short_links: bool = True
    share_email_content_with_cloud_ai: bool = False
    upload_attachments_for_analysis: bool = False


class RetentionSettings(_Strict):
    email_content_days: int = Field(default=7, ge=0, le=90)
    analysis_days: int = Field(default=365, ge=30, le=1095)
    audit_days: int = Field(default=730, ge=365, le=3650)


class SecuritySettings(_Strict):
    automatic_quarantine_enabled: bool = True
    uncertain_email_policy: UncertainPolicy = UncertainPolicy.FLAG
    alert_preferences: AlertPreferences = Field(default_factory=AlertPreferences)
    privacy_settings: PrivacySettings = Field(default_factory=PrivacySettings)
    retention_settings: RetentionSettings = Field(default_factory=RetentionSettings)


# Partial models: only what was sent changes. A field can be left out but not set to null.
class AlertPreferencesPatch(_Strict):
    dashboard: bool = None
    desktop: bool = None
    android: bool = None
    voice: bool = None
    daily_summary: bool = None
    daily_summary_hour_utc: int = Field(default=None, ge=0, le=23)
    minimum_severity: Severity = None


class PrivacySettingsPatch(_Strict):
    threat_intelligence_lookups: bool = None
    expand_short_links: bool = None
    share_email_content_with_cloud_ai: bool = None
    upload_attachments_for_analysis: bool = None


class RetentionSettingsPatch(_Strict):
    email_content_days: int = Field(default=None, ge=0, le=90)
    analysis_days: int = Field(default=None, ge=30, le=1095)
    audit_days: int = Field(default=None, ge=365, le=3650)


class SecuritySettingsPatch(_Strict):
    automatic_quarantine_enabled: bool = None
    uncertain_email_policy: UncertainPolicy = None
    alert_preferences: AlertPreferencesPatch = None
    privacy_settings: PrivacySettingsPatch = None
    retention_settings: RetentionSettingsPatch = None


_GROUPS = ("alert_preferences", "privacy_settings", "retention_settings")


def _row(session: Session, user_id: str, *, lock: bool = False) -> UserSecuritySettings | None:
    query = select(UserSecuritySettings).where(UserSecuritySettings.user_id == user_id)
    return session.scalar(query.with_for_update().execution_options(populate_existing=True) if lock else query)


def _to_settings(row: UserSecuritySettings | None) -> SecuritySettings:
    if row is None:
        return SecuritySettings()
    return SecuritySettings(
        automatic_quarantine_enabled=row.automatic_quarantine_enabled, uncertain_email_policy=UncertainPolicy(row.uncertain_email_policy),
        **{group: getattr(row, group) or {} for group in _GROUPS},
    )


def read(session: Session, user_id: str) -> SecuritySettings:
    return _to_settings(_row(session, user_id))


def _ensure(session: Session, row: Any) -> None:
    """Insert a row unless another request just did."""
    try:
        with session.begin_nested():
            session.add(row)
    except IntegrityError:
        pass


def ensure_user(session: Session, identity: Identity) -> None:
    if session.get(User, identity.user_id) is None:
        _ensure(session, User(id=identity.user_id, display_name=identity.display_name))


def update(session: Session, identity: Identity, patch: SecuritySettingsPatch) -> SecuritySettings:
    ensure_user(session, identity)
    if _row(session, identity.user_id) is None:
        _ensure(session, UserSecuritySettings(user_id=identity.user_id, **SecuritySettings().model_dump(mode="json")))
    row = _row(session, identity.user_id, lock=True)
    before = _to_settings(row).model_dump(mode="json")
    sent = patch.model_dump(mode="json", exclude_unset=True)
    merged = {**before, **{key: {**before[key], **value} if key in _GROUPS else value for key, value in sent.items()}}
    after = SecuritySettings.model_validate(merged).model_dump(mode="json")
    changes = {key: {"from": before[key], "to": after[key]} for key in after if after[key] != before[key]}
    if changes:
        for key in changes:
            setattr(row, key, after[key])
        audit.record(session, user_id=identity.user_id, actor=audit.actor_of(identity), action="settings.updated", target_type="user_security_settings", target_id=row.id, detail=changes)
    return SecuritySettings.model_validate(after)
