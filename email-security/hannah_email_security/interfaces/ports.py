"""What the service needs from the outside. Adapters implement these; the analysis engine sees nothing else.

Adapters: MailProvider (Gmail, Outlook), EmailClassifier (Ollama), ReputationSource (VirusTotal,
URLhaus, AbuseIPDB, Safe Browsing), FileScanner (ClamAV). Still to come: MailResponder 5, Notifier 6.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Iterator  # noqa: F401 - MailResponder
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ..domain.enums import Classification, IndicatorType, Provider
from ..domain.messages import Evidence, NormalizedEmail, ReputationResult, ScanResult


@dataclass(frozen=True)
class SyncPage:
    message_ids: tuple[str, ...]
    # On the last page only. Saved only after every id is stored, so a crash repeats work instead of losing it.
    next_cursor: str | None
    # The provider had more than a bounded listing returns.
    truncated: bool = False


@dataclass(frozen=True)
class PushChannel:
    channel_id: str
    expires_at: datetime


class MailProvider(Protocol):
    """Reading one mailbox. Needs read-only permission. Raises providers.http errors."""

    provider: Provider

    def changes(self, cursor: str) -> Iterator[SyncPage]: ...
    def backfill(self, since: datetime) -> Iterator[SyncPage]: ...
    def fetch(self, message_id: str) -> NormalizedEmail: ...
    def attachment(self, message_id: str, reference: str, limit: int) -> bytes: ...
    def open_push(self, **options: str) -> PushChannel: ...
    def renew_push(self, channel_id: str, **options: str) -> PushChannel: ...
    def close_push(self, channel_id: str) -> None: ...


class MailResponder(Protocol):
    """Changing a mailbox. Separate, because its permission is asked for only when protection is turned on.

    Automatic responses use only these; there is no permanent delete here, by design.
    """

    provider: Provider

    async def quarantine(self, account_id: str, message_id: str) -> str: ...
    async def restore(self, account_id: str, message_id: str, reference: str) -> None: ...
    async def is_quarantined(self, account_id: str, message_id: str) -> bool: ...


@dataclass(frozen=True)
class ClassifierOpinion:
    """A model's opinion. Input to the decision engine, which is deterministic code; never a decision."""

    classification: Classification
    confidence: float
    reasons: tuple[str, ...]
    model_version: str


class EmailClassifier(Protocol):
    def classify(self, email: NormalizedEmail, text: str, hosts: list[str], evidence: tuple[Evidence, ...]) -> ClassifierOpinion: ...


class ReputationSource(Protocol):
    name: str
    supports: frozenset[IndicatorType]

    def lookup(self, kind: IndicatorType, value: str) -> ReputationResult: ...


class FileScanner(Protocol):
    name: str

    def scan(self, data: bytes) -> ScanResult: ...


class Notifier(Protocol):
    name: str

    async def send(self, user_id: str, alert_id: str) -> None: ...
