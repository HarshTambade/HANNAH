"""A person's own blocks: what may be blocked, and how a block counts against new mail.

Rules, from the specification and from how mail works:
- A sending server's address is never blocked outright. Mail servers are shared and
  change; a block of one only counts as a medium sign, and always ends.
- A domain everyone uses (gmail.com) or a well-known company's domain can't be blocked:
  that would catch everyone's mail. Their single addresses can be.
- Every block can be removed, and blocks of addresses end after a while.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..analysis import domains
from ..db.models import ThreatIndicator, utcnow
from ..domain.enums import IndicatorStatus, IndicatorType, Severity
from ..domain.messages import Evidence
from ..errors import ServiceError

SOURCE = "blocklist"
LONGEST = {IndicatorType.INFRASTRUCTURE_IP: timedelta(days=30)}
_EMAIL = re.compile(r"[^@\s<>]{1,64}@[^@\s<>]{1,253}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def normalize(kind: IndicatorType, value: str) -> str:
    """The value as it is stored, or an error a person can act on."""
    value = value.strip().lower()
    refuse = lambda why: ServiceError(422, why, "not-blockable")
    if kind is IndicatorType.SENDER_EMAIL:
        if not _EMAIL.fullmatch(value):
            raise refuse("That isn't an email address.")
        return value
    if kind is IndicatorType.SENDER_DOMAIN or kind is IndicatorType.URL_HOSTNAME:
        host = domains.to_unicode(value.removeprefix("@").strip("."))
        owner = domains.registrable(host)
        if "." not in host or domains.as_ip(host) is not None:
            raise refuse("That isn't a domain name.")
        if owner in domains.FREEMAIL or owner in domains.SHORTENERS:
            raise refuse(f"{owner} is used by millions of people, so it can't be blocked. Block the single address instead.")
        if domains.is_protected(owner):
            raise refuse(f"{owner} belongs to a well-known company, so it can't be blocked. Block the single address instead.")
        return host
    if kind is IndicatorType.INFRASTRUCTURE_IP:
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            raise refuse("That isn't an IP address.") from None
        if not address.is_global:
            raise refuse("That is a private address, not a sending server.")
        return str(address)
    if kind is IndicatorType.FILE_SHA256:
        if not _SHA256.fullmatch(value):
            raise refuse("A file is blocked by its SHA-256 hash: 64 characters, 0-9 and a-f.")
        return value
    raise refuse("Links are blocked by their host name.")


def checks(session: Session, user_id: str, *, sender: str, sending_ip: str | None, hosts: list[str], hashes: list[str]) -> list[Evidence]:
    """Evidence from the person's active blocks. A blocked sender or domain decides on its own; an address doesn't."""
    sender_domain = domains.registrable(domains.address_domain(sender)) if sender else ""
    wanted = [(IndicatorType.SENDER_EMAIL, sender.lower()), (IndicatorType.SENDER_DOMAIN, sender_domain), (IndicatorType.INFRASTRUCTURE_IP, sending_ip or "")]
    wanted += [(IndicatorType.URL_HOSTNAME, item) for item in {domains.registrable(host) for host in hosts} | set(hosts)]
    wanted += [(IndicatorType.FILE_SHA256, item) for item in hashes]
    wanted = [(kind, value) for kind, value in wanted if value]
    if not wanted:
        return []
    now = utcnow()
    rows = session.scalars(select(ThreatIndicator).where(
        ThreatIndicator.user_id == user_id, ThreatIndicator.status == IndicatorStatus.BLOCKED.value, or_(ThreatIndicator.expires_at.is_(None), ThreatIndicator.expires_at > now),
        or_(*[(ThreatIndicator.indicator_type == kind.value) & (ThreatIndicator.indicator_value == value) for kind, value in wanted]),
    )).all()
    found = []
    for row in rows:
        kind = IndicatorType(row.indicator_type)
        what = {IndicatorType.SENDER_EMAIL: "this sender", IndicatorType.SENDER_DOMAIN: f"the domain {row.indicator_value}", IndicatorType.INFRASTRUCTURE_IP: f"the sending server {row.indicator_value}", IndicatorType.URL_HOSTNAME: f"links to {row.indicator_value}", IndicatorType.FILE_SHA256: "an attached file"}[kind]
        code = "blocked_by_you" if kind in {IndicatorType.SENDER_EMAIL, IndicatorType.SENDER_DOMAIN, IndicatorType.FILE_SHA256} else "blocked_link" if kind is IndicatorType.URL_HOSTNAME else "blocked_server"
        found.append(Evidence(source=SOURCE, code=code, detail=f"You blocked {what}.", severity=Severity.MEDIUM if kind is IndicatorType.INFRASTRUCTURE_IP else Severity.HIGH))
    return found


def filter_criterion(kind: IndicatorType, value: str) -> str | None:
    """What a provider's own filter can match. Hosts, addresses and files can't be filtered by Gmail or Outlook rules."""
    return value if kind is IndicatorType.SENDER_EMAIL else f"@{value}" if kind is IndicatorType.SENDER_DOMAIN else None


def stored(kind: IndicatorType, value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest() if kind is IndicatorType.URL else value
