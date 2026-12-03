"""Looking indicators up, with a cache shared by everyone and a pace each service allows."""
from __future__ import annotations

import hashlib
import threading
import time
from datetime import timedelta
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from ..db.models import ReputationCache, ThreatIndicator, utcnow
from ..domain.enums import IndicatorStatus, IndicatorType, Reputation
from ..domain.messages import ReputationResult
from ..interfaces.ports import ReputationSource
from ..providers.http import ProviderError, RateLimited
from .sources import failed

# How long an answer is kept. A failure isn't kept: the next email asks again.
_KEEP = {Reputation.MALICIOUS: timedelta(hours=24), Reputation.SUSPICIOUS: timedelta(hours=12), Reputation.CLEAN: timedelta(hours=12), Reputation.UNKNOWN: timedelta(hours=6)}
_LONGEST_WAIT = 20.0


def link_for_lookup(url: str) -> str:
    """Scheme, host and path. The query and fragment often carry a person's own tokens, so they never leave this system."""
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme.lower(), (parts.hostname or "").lower() + (f":{parts.port}" if parts.port else ""), parts.path or "/", "", ""))


def cache_key(kind: IndicatorType, value: str) -> str:
    return hashlib.sha256(f"{kind.value}:{value}".encode()).hexdigest()


def stored_value(kind: IndicatorType, value: str) -> str:
    """What is kept: a hash for links, so no full address is stored with the shared intelligence."""
    return hashlib.sha256(value.encode()).hexdigest() if kind is IndicatorType.URL else value[:320]


class Pace:
    """Requests per minute for one service, shared by this process's threads."""

    def __init__(self, per_minute: float, clock=time.monotonic, sleep=time.sleep):
        self._gap, self._next, self._clock, self._sleep, self._lock = 60.0 / per_minute, 0.0, clock, sleep, threading.Lock()

    def wait(self, longest: float = _LONGEST_WAIT) -> bool:
        with self._lock:
            now = self._clock()
            delay = max(0.0, self._next - now)
            if delay > longest:
                return False
            self._next = max(now, self._next) + self._gap
        if delay:
            self._sleep(delay)
        return True

    def hold(self, seconds: float) -> None:
        with self._lock:
            self._next = max(self._next, self._clock() + seconds)


class Reputations:
    def __init__(self, sessions: sessionmaker[Session], sources: list[tuple[ReputationSource, Pace]]):
        self._sessions, self._sources = sessions, sources

    @property
    def configured(self) -> list[str]:
        return [source.name for source, _ in self._sources]

    def lookup(self, kind: IndicatorType, value: str) -> list[ReputationResult]:
        return [self._one(source, pace, kind, value) for source, pace in self._sources if kind in source.supports]

    def _one(self, source: ReputationSource, pace: Pace, kind: IndicatorType, value: str) -> ReputationResult:
        key = cache_key(kind, value)
        with self._sessions() as session:
            cached = session.scalar(select(ReputationCache).where(ReputationCache.source == source.name, ReputationCache.key == key, ReputationCache.expires_at > utcnow()))
        if cached is not None:
            return ReputationResult(source=source.name, indicator_value=value, reputation=Reputation(cached.reputation), looked_up_at=cached.looked_up_at, detail={**cached.detail, "cached": True})
        if not pace.wait():
            return ReputationResult(source=source.name, indicator_value=value, reputation=Reputation.ERROR, looked_up_at=utcnow(), error="Not looked up: the service's request limit for this minute was reached.")
        try:
            found = source.lookup(kind, value)
        except RateLimited as error:
            pace.hold(error.retry_after or 60)
            return failed(source.name, value, error)
        except ProviderError as error:
            return failed(source.name, value, error)
        except (KeyError, TypeError, ValueError, AttributeError):
            return failed(source.name, value, ProviderError(f"{source.name} gave an answer that couldn't be read."))
        self._keep(source.name, kind, key, found)
        return found

    def _keep(self, name: str, kind: IndicatorType, key: str, found: ReputationResult) -> None:
        if found.reputation is Reputation.ERROR:
            return
        values = {"reputation": found.reputation.value, "detail": found.detail, "looked_up_at": found.looked_up_at, "expires_at": utcnow() + _KEEP[found.reputation]}
        with self._sessions() as session:
            if not session.execute(update(ReputationCache).where(ReputationCache.source == name, ReputationCache.key == key).values(**values)).rowcount:
                try:
                    with session.begin_nested():
                        session.add(ReputationCache(source=name, key=key, indicator_type=kind.value, **values))
                except IntegrityError:
                    pass
            if found.reputation is Reputation.MALICIOUS:
                _remember(session, kind, stored_value(kind, found.indicator_value), name)
            session.commit()


def _remember(session: Session, kind: IndicatorType, value: str, source: str) -> None:
    """Shared intelligence: seen as malicious by a service. Observed, not blocked; blocking is a person's or a rule's decision."""
    row = session.scalar(select(ThreatIndicator).where(ThreatIndicator.user_id.is_(None), ThreatIndicator.indicator_type == kind.value, ThreatIndicator.indicator_value == value))
    if row is not None:
        row.last_seen, row.reputation = utcnow(), Reputation.MALICIOUS.value
        if source not in row.evidence_source.split(","):
            row.evidence_source = f"{row.evidence_source},{source}"[:120]
        return
    try:
        with session.begin_nested():
            session.add(ThreatIndicator(indicator_type=kind.value, indicator_value=value, reputation=Reputation.MALICIOUS.value, evidence_source=source, confidence=0.8, status=IndicatorStatus.OBSERVED.value))
    except IntegrityError:
        pass
