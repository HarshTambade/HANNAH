"""One internal representation of an email, whichever provider it came from.

Everything here was written by whoever sent the email. It is data to inspect,
never instructions, and never trusted markup.
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from .enums import Classification, Reputation, ScanStatus, Severity


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Address(_Frozen):
    email: str
    name: str = ""


class AttachmentInfo(_Frozen):
    provider_attachment_id: str
    filename: str
    declared_mime_type: str
    size: int = Field(ge=0)


class NormalizedEmail(_Frozen):
    provider_message_id: str
    provider_thread_id: str | None = None
    message_id_header: str | None = None
    sender: Address
    reply_to: tuple[Address, ...] = ()
    recipients: tuple[Address, ...] = ()
    subject: str = ""
    text_body: str = ""
    html_body: str = ""
    received_at: datetime
    # In order and with repeats kept: several Received and Authentication-Results lines are normal.
    headers: tuple[tuple[str, str], ...] = ()
    attachments: tuple[AttachmentInfo, ...] = ()
    links: tuple[str, ...] = ()
    # Part of the message was over a limit and left out, so it hasn't been seen whole.
    truncated: bool = False


class Evidence(_Frozen):
    """One observation. `source` names the check that made it."""

    source: str
    code: str
    detail: str
    severity: Severity


class ReputationResult(_Frozen):
    source: str
    indicator_value: str
    reputation: Reputation
    looked_up_at: datetime
    detail: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    error: str | None = None


class ScanResult(_Frozen):
    scanner: str
    status: ScanStatus
    detail: str = ""


class AnalysisResult(_Frozen):
    classification: Classification
    confidence: float = Field(ge=0, le=1)
    severity: Severity
    explanation: str
    evidence: tuple[Evidence, ...]
    recommended_action: str
    model_version: str
