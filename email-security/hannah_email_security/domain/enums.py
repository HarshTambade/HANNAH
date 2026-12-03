"""The vocabulary shared by every part of the service, stored as these exact strings."""
from __future__ import annotations

from enum import StrEnum


class Provider(StrEnum):
    GMAIL = "gmail"
    OUTLOOK = "outlook"


class ConnectionStatus(StrEnum):
    CONNECTED = "connected"
    REAUTHORIZATION_REQUIRED = "reauthorization_required"
    ERROR = "error"
    DISCONNECTED = "disconnected"


class ProcessingStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    ANALYZED = "analyzed"
    FAILED = "failed"


class Classification(StrEnum):
    LEGITIMATE = "legitimate"
    PROMOTIONAL = "promotional"
    TRANSACTIONAL = "transactional"
    NEWSLETTER = "newsletter"
    SPAM = "spam"
    SUSPICIOUS = "suspicious"
    PHISHING = "phishing"
    MALWARE_DELIVERY = "malware_delivery"
    IMPERSONATION = "impersonation"
    BUSINESS_EMAIL_COMPROMISE = "business_email_compromise"
    CREDENTIAL_THEFT = "credential_theft"
    FINANCIAL_FRAUD = "financial_fraud"
    UNKNOWN = "unknown"


class Severity(StrEnum):
    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Reputation(StrEnum):
    """UNKNOWN (no data) and ERROR (lookup failed) are never treated as CLEAN."""

    MALICIOUS = "malicious"
    SUSPICIOUS = "suspicious"
    CLEAN = "clean"
    UNKNOWN = "unknown"
    ERROR = "error"


class ScanStatus(StrEnum):
    PENDING = "pending"
    CLEAN = "clean"
    SUSPICIOUS = "suspicious"
    MALICIOUS = "malicious"
    UNSUPPORTED = "unsupported"
    ERROR = "error"
    # Looked at, nothing found, but no malware scanner or reputation service could vouch for it.
    UNVERIFIED = "unverified"


class IndicatorType(StrEnum):
    SENDER_EMAIL = "sender_email"
    SENDER_DOMAIN = "sender_domain"
    URL = "url"
    URL_HOSTNAME = "url_hostname"
    INFRASTRUCTURE_IP = "infrastructure_ip"
    FILE_SHA256 = "file_sha256"


class IndicatorStatus(StrEnum):
    OBSERVED = "observed"
    BLOCKED = "blocked"
    EXPIRED = "expired"
    REMOVED = "removed"


class QuarantineStatus(StrEnum):
    PENDING = "pending"
    QUARANTINED = "quarantined"
    RELEASED = "released"
    FAILED = "failed"
    DELETED = "deleted"


class ActionType(StrEnum):
    FLAG = "flag"
    QUARANTINE = "quarantine"
    RELEASE = "release"
    FILTER_SENDER = "filter_sender"
    FILTER_DOMAIN = "filter_domain"
    ALERT = "alert"
    REPORT = "report"
    DELETE = "delete"


class ActionStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    UNVERIFIED = "unverified"


class NotificationStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    SUPPRESSED = "suppressed"


class TrustStatus(StrEnum):
    UNKNOWN = "unknown"
    TRUSTED = "trusted"
    BLOCKED = "blocked"


class ActorType(StrEnum):
    USER = "user"
    API_KEY = "api_key"
    SYSTEM = "system"


class UncertainPolicy(StrEnum):
    FLAG = "flag"
    REVIEW_QUARANTINE = "review_quarantine"


class PushStatus(StrEnum):
    ACTIVE = "active"
    FAILED = "failed"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    DEAD = "dead"
