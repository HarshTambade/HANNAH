"""The tables. Change them with a migration, never by hand.

Additions to the specification: `threat_indicators.user_id` (empty means shared
intelligence) and `sender_reputation.user_id`, without which one person's block
would apply to everyone; `audit_logs.detail`; `jobs`, the durable queue; `email_contents`,
`oauth_requests` and `mail_subscriptions`; and the columns that track a sync.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, MetaData, String, Text, UniqueConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from ..domain import enums


def new_id() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(UTC)


class UtcDateTime(TypeDecorator):
    """Always timezone-aware UTC, also on SQLite, which drops the zone."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Times must carry a time zone.")
        return value.astimezone(UTC)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_N_name)s",
        "pk": "pk_%(table_name)s",
    })


def one_of(column: str, enum: type) -> CheckConstraint:
    return CheckConstraint(f"{column} IN ({', '.join(repr(item.value) for item in enum)})", name=column)


def unique_where(name: str, *columns: str, where: str) -> Index:
    return Index(name, *columns, unique=True, postgresql_where=text(where), sqlite_where=text(where))


def _pk() -> Any:
    return mapped_column(String(64), primary_key=True, default=new_id)


def _fk(target: str, *, index: bool = True, ondelete: str = "CASCADE") -> Any:
    return mapped_column(String(64), ForeignKey(target, ondelete=ondelete), index=index)


def _now() -> Any:
    return mapped_column(UtcDateTime, default=utcnow)


def _touched() -> Any:
    return mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)


class User(Base):
    """A HANNAH account seen by this service. The id is HANNAH's own; sign-in stays in HANNAH."""

    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = _now()


class EmailAccount(Base):
    __tablename__ = "email_accounts"
    __table_args__ = (UniqueConstraint("user_id", "provider", "provider_account_id"), one_of("provider", enums.Provider), one_of("connection_status", enums.ConnectionStatus))
    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _fk("users.id", index=False)
    provider: Mapped[str] = mapped_column(String(16))
    email_address: Mapped[str] = mapped_column(String(320))
    provider_account_id: Mapped[str] = mapped_column(String(255))
    encrypted_refresh_token: Mapped[str | None] = mapped_column(Text)
    encrypted_access_token: Mapped[str | None] = mapped_column(Text)
    token_expiry: Mapped[datetime | None] = mapped_column(UtcDateTime)
    sync_cursor: Mapped[str | None] = mapped_column(Text)
    granted_scopes: Mapped[str] = mapped_column(Text, default="", server_default="")
    last_synced_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_error: Mapped[str | None] = mapped_column(String(200))
    connection_status: Mapped[str] = mapped_column(String(32), default=enums.ConnectionStatus.CONNECTED.value)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _touched()


class Email(Base):
    __tablename__ = "emails"
    __table_args__ = (
        UniqueConstraint("email_account_id", "provider_message_id"),
        Index("ix_emails_account_received", "email_account_id", "received_at"),
        one_of("processing_status", enums.ProcessingStatus),
    )
    id: Mapped[str] = _pk()
    email_account_id: Mapped[str] = _fk("email_accounts.id", index=False)
    provider_message_id: Mapped[str] = mapped_column(String(255))
    provider_thread_id: Mapped[str | None] = mapped_column(String(255))
    # Text, not a bounded length: senders write this, and a too-long one must not stop processing.
    message_id_header: Mapped[str | None] = mapped_column(Text)
    sender_email: Mapped[str] = mapped_column(String(320), index=True)
    sender_name: Mapped[str] = mapped_column(Text, default="")
    reply_to: Mapped[str | None] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text, default="")
    received_at: Mapped[datetime] = mapped_column(UtcDateTime)
    normalized_content_reference: Mapped[str | None] = mapped_column(String(255))
    processing_status: Mapped[str] = mapped_column(String(16), default=enums.ProcessingStatus.PENDING.value)
    created_at: Mapped[datetime] = _now()


class EmailContent(Base):
    """The sealed message, kept only as long as the person's retention setting says."""

    __tablename__ = "email_contents"
    email_id: Mapped[str] = mapped_column(String(64), ForeignKey("emails.id", ondelete="CASCADE"), primary_key=True)
    sealed: Mapped[str] = mapped_column(Text)
    stored_at: Mapped[datetime] = _now()


class ReputationCache(Base):
    """What a reputation service said, kept for a while. Shared by everyone: indicators are public facts.

    `key` is a hash, so no link or address is stored here.
    """

    __tablename__ = "reputation_cache"
    __table_args__ = (UniqueConstraint("source", "key"), one_of("reputation", enums.Reputation), one_of("indicator_type", enums.IndicatorType))
    id: Mapped[str] = _pk()
    source: Mapped[str] = mapped_column(String(40))
    key: Mapped[str] = mapped_column(String(64))
    indicator_type: Mapped[str] = mapped_column(String(32))
    reputation: Mapped[str] = mapped_column(String(16))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    looked_up_at: Mapped[datetime] = _now()
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)


class OAuthRequest(Base):
    """One attempt to connect a mailbox. Single use, ten minutes."""

    __tablename__ = "oauth_requests"
    __table_args__ = (one_of("provider", enums.Provider),)
    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _fk("users.id")
    provider: Mapped[str] = mapped_column(String(16))
    # Emptied by the callback, so a state works once.
    state_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    sealed_verifier: Mapped[str] = mapped_column(Text)
    # Set by the callback: the tokens, waiting for the person who started to claim them.
    completion_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    sealed_result: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)


class MailSubscription(Base):
    """The provider's push channel for one mailbox."""

    __tablename__ = "mail_subscriptions"
    __table_args__ = (one_of("status", enums.PushStatus),)
    email_account_id: Mapped[str] = mapped_column(String(64), ForeignKey("email_accounts.id", ondelete="CASCADE"), primary_key=True)
    channel_id: Mapped[str] = mapped_column(String(255), default="", index=True)
    client_state_hash: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    renew_at: Mapped[datetime] = mapped_column(UtcDateTime)
    status: Mapped[str] = mapped_column(String(16), default=enums.PushStatus.ACTIVE.value)


class EmailAnalysis(Base):
    __tablename__ = "email_analysis"
    __table_args__ = (
        one_of("classification", enums.Classification), one_of("severity", enums.Severity),
        CheckConstraint("confidence_score >= 0 AND confidence_score <= 1", name="confidence_range"),
        Index("ix_email_analysis_email_time", "email_id", "analyzed_at"),
    )
    id: Mapped[str] = _pk()
    email_id: Mapped[str] = _fk("emails.id", index=False)
    classification: Mapped[str] = mapped_column(String(32), index=True)
    severity: Mapped[str] = mapped_column(String(16))
    confidence_score: Mapped[float] = mapped_column(Float)
    authentication_results: Mapped[dict] = mapped_column(JSON, default=dict)
    suspicious_indicators: Mapped[list] = mapped_column(JSON, default=list)
    explanation: Mapped[str] = mapped_column(Text, default="")
    recommended_action: Mapped[str] = mapped_column(String(64), default="")
    model_version: Mapped[str] = mapped_column(String(120), default="")
    analyzed_at: Mapped[datetime] = _now()


class EmailUrl(Base):
    __tablename__ = "email_urls"
    __table_args__ = (one_of("reputation", enums.Reputation), one_of("threat_status", enums.ScanStatus))
    id: Mapped[str] = _pk()
    email_id: Mapped[str] = _fk("emails.id")
    # Links often carry personal tokens (password resets), so the full address is sealed.
    original_url_encrypted: Mapped[str] = mapped_column(Text)
    normalized_domain: Mapped[str] = mapped_column(String(253), index=True)
    reputation: Mapped[str] = mapped_column(String(16), default=enums.Reputation.UNKNOWN.value)
    redirect_result: Mapped[dict | None] = mapped_column(JSON)
    threat_status: Mapped[str] = mapped_column(String(16), default=enums.ScanStatus.PENDING.value)


class EmailAttachment(Base):
    __tablename__ = "email_attachments"
    __table_args__ = (one_of("scan_status", enums.ScanStatus), CheckConstraint("file_size >= 0", name="size"))
    id: Mapped[str] = _pk()
    email_id: Mapped[str] = _fk("emails.id")
    provider_reference: Mapped[str] = mapped_column(Text, default="", server_default="")
    filename: Mapped[str] = mapped_column(Text)
    detected_mime_type: Mapped[str | None] = mapped_column(String(255))
    file_size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    scan_status: Mapped[str] = mapped_column(String(16), default=enums.ScanStatus.PENDING.value)
    scan_result: Mapped[dict | None] = mapped_column(JSON)
    quarantine_reference: Mapped[str | None] = mapped_column(String(255))


class ThreatIndicator(Base):
    __tablename__ = "threat_indicators"
    __table_args__ = (
        one_of("indicator_type", enums.IndicatorType), one_of("reputation", enums.Reputation), one_of("status", enums.IndicatorStatus),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        # An infrastructure IP is never blocked without an end date: mail servers are shared and move.
        CheckConstraint("indicator_type <> 'infrastructure_ip' OR status <> 'blocked' OR expires_at IS NOT NULL", name="ip_block_expires"),
        # Two indexes because an empty user_id doesn't count as equal in a unique constraint.
        unique_where("uq_threat_indicators_user", "user_id", "indicator_type", "indicator_value", where="user_id IS NOT NULL"),
        unique_where("uq_threat_indicators_shared", "indicator_type", "indicator_value", where="user_id IS NULL"),
        Index("ix_threat_indicators_lookup", "indicator_type", "indicator_value", "status"),
    )
    id: Mapped[str] = _pk()
    user_id: Mapped[str | None] = _fk("users.id", index=False)
    indicator_type: Mapped[str] = mapped_column(String(32))
    # A URL is stored as the SHA-256 of its normalized form: short enough to index, and no personal tokens.
    indicator_value: Mapped[str] = mapped_column(String(320))
    reputation: Mapped[str] = mapped_column(String(16), default=enums.Reputation.UNKNOWN.value)
    threat_category: Mapped[str | None] = mapped_column(String(64))
    evidence_source: Mapped[str] = mapped_column(String(120))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    first_seen: Mapped[datetime] = _now()
    last_seen: Mapped[datetime] = _now()
    expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime, index=True)
    status: Mapped[str] = mapped_column(String(16), default=enums.IndicatorStatus.OBSERVED.value)
    note: Mapped[str] = mapped_column(String(500), default="", server_default="")
    # Mailbox account id -> the provider's filter or rule made for this block.
    provider_filters: Mapped[dict] = mapped_column(JSON, default=dict, server_default=text("'{}'"))


class QuarantinedEmail(Base):
    __tablename__ = "quarantined_emails"
    __table_args__ = (
        one_of("quarantine_status", enums.QuarantineStatus),
        CheckConstraint("kind IN ('automatic', 'review', 'manual')", name="kind"),
        # One open quarantine per email; released ones stay as history.
        unique_where("uq_quarantined_emails_open", "email_id", where="quarantine_status IN ('pending', 'quarantined')"),
    )
    id: Mapped[str] = _pk()
    email_id: Mapped[str] = _fk("emails.id")
    quarantine_reason: Mapped[str] = mapped_column(Text)
    quarantine_timestamp: Mapped[datetime] = _now()
    quarantine_status: Mapped[str] = mapped_column(String(16), default=enums.QuarantineStatus.PENDING.value, index=True)
    released_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # automatic, review (held because HANNAH wasn't sure) or manual
    kind: Mapped[str] = mapped_column(String(16), default="automatic", server_default="automatic")
    # What quarantine changed in the mailbox, saved before it is changed, so release puts back exactly that.
    provider_reference: Mapped[str | None] = mapped_column(Text)
    released_by: Mapped[str | None] = _fk("users.id", index=False, ondelete="SET NULL")


class SecurityAlert(Base):
    __tablename__ = "security_alerts"
    __table_args__ = (one_of("severity", enums.Severity), one_of("notification_status", enums.NotificationStatus), CheckConstraint("kind IN ('email', 'daily_summary')", name="kind"), Index("ix_security_alerts_user_time", "user_id", "created_at"))
    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _fk("users.id", index=False)
    email_id: Mapped[str | None] = _fk("emails.id")
    severity: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text)
    notification_status: Mapped[str] = mapped_column(String(16), default=enums.NotificationStatus.PENDING.value)
    # email (about one email) or daily_summary
    kind: Mapped[str] = mapped_column(String(16), default="email", server_default="email")
    # When a device was given it to show. One device only, so nobody is told twice.
    notified_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    created_at: Mapped[datetime] = _now()
    acknowledged_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


class SecurityAction(Base):
    __tablename__ = "security_actions"
    __table_args__ = (one_of("action_type", enums.ActionType), one_of("action_status", enums.ActionStatus))
    id: Mapped[str] = _pk()
    email_id: Mapped[str] = _fk("emails.id")
    action_type: Mapped[str] = mapped_column(String(32))
    action_status: Mapped[str] = mapped_column(String(16), default=enums.ActionStatus.PENDING.value)
    action_reason: Mapped[str] = mapped_column(Text, default="")
    evidence_reference: Mapped[str | None] = _fk("email_analysis.id", index=False, ondelete="SET NULL")
    created_at: Mapped[datetime] = _now()
    completed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


class SenderReputation(Base):
    __tablename__ = "sender_reputation"
    __table_args__ = (UniqueConstraint("user_id", "sender_email"), one_of("trust_status", enums.TrustStatus), CheckConstraint("reputation_score >= -1 AND reputation_score <= 1", name="score_range"))
    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _fk("users.id", index=False)
    sender_email: Mapped[str] = mapped_column(String(320))
    sender_domain: Mapped[str] = mapped_column(String(253), index=True)
    reputation_score: Mapped[float] = mapped_column(Float, default=0.0)
    trust_status: Mapped[str] = mapped_column(String(16), default=enums.TrustStatus.UNKNOWN.value)
    last_updated: Mapped[datetime] = _touched()


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (one_of("actor_type", enums.ActorType), Index("ix_audit_logs_user_time", "user_id", "timestamp"))
    id: Mapped[str] = _pk()
    user_id: Mapped[str | None] = _fk("users.id", index=False)
    actor_type: Mapped[str] = mapped_column(String(16))
    action: Mapped[str] = mapped_column(String(80))
    target_type: Mapped[str] = mapped_column(String(40))
    target_id: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[str] = mapped_column(String(16))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    timestamp: Mapped[datetime] = _now()
    correlation_id: Mapped[str] = mapped_column(String(64), default="", index=True)


class UserSecuritySettings(Base):
    __tablename__ = "user_security_settings"
    __table_args__ = (UniqueConstraint("user_id"), one_of("uncertain_email_policy", enums.UncertainPolicy))
    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _fk("users.id", index=False)
    automatic_quarantine_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    uncertain_email_policy: Mapped[str] = mapped_column(String(24), default=enums.UncertainPolicy.FLAG.value)
    alert_preferences: Mapped[dict] = mapped_column(JSON, default=dict)
    privacy_settings: Mapped[dict] = mapped_column(JSON, default=dict)
    retention_settings: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = _touched()


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (UniqueConstraint("kind", "idempotency_key"), one_of("status", enums.JobStatus), Index("ix_jobs_due", "status", "run_at"))
    id: Mapped[str] = _pk()
    kind: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(255))
    # Ids only. Never email content or credentials.
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default=enums.JobStatus.QUEUED.value)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    run_at: Mapped[datetime] = _now()
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = _now()
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
