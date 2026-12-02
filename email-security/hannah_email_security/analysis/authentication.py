"""SPF, DKIM and DMARC as the receiving provider recorded them, and who the message claims to be from.

A sender can write any header, including a fake "Authentication-Results". Only
lines the receiving provider added count: headers are added on top, so those are
above the first "Received" line written by somebody else.

A failed check is a sign, not proof: forwarding and mailing lists break SPF and DKIM.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import asdict, dataclass

from ..domain.enums import Provider, Severity
from ..domain.messages import Evidence, NormalizedEmail
from . import domains

AUTH, IDENTITY = "authentication", "identity"
_BY = re.compile(r"\bby\s+([A-Za-z0-9.:-]{1,253})", re.IGNORECASE)
_COMMENT = re.compile(r"\([^()]*\)")
_RESULT = re.compile(r"\b(spf|dkim|dmarc|compauth)\s*=\s*([a-z]{3,12})", re.IGNORECASE)
_PROPERTY = re.compile(r"\b(header\.from|header\.d|header\.i|smtp\.mailfrom|smtp\.helo)\s*=\s*\"?([^\s;\"]{1,320})", re.IGNORECASE)
_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}")
_RESULTS = frozenset({"pass", "fail", "softfail", "neutral", "none", "permerror", "temperror", "policy", "bestguesspass"})


@dataclass(frozen=True)
class Authentication:
    trusted: bool
    spf: str = "unknown"
    dkim: str = "unknown"
    dmarc: str = "unknown"
    aligned: bool = False
    sending_ip: str | None = None
    from_domain: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _ours(provider: Provider, host: str) -> bool:
    host = host.lower().strip(".")
    if provider is Provider.GMAIL:
        try:
            # Google writes its own internal hops as addresses of this range.
            return ipaddress.ip_address(host) in ipaddress.ip_network("2002::/16")
        except ValueError:
            return host == "mx.google.com" or host.endswith((".google.com", ".googlemail.com"))
    return host.endswith((".outlook.com", ".office365.com", ".exchangelabs.com", ".hotmail.com"))


def _provider_headers(email: NormalizedEmail, provider: Provider) -> tuple[list[tuple[str, str]], str | None]:
    """The headers the receiving provider wrote, and the "Received" line of the hop that brought the message in."""
    own, arrival = [], None
    for name, value in email.headers:
        if name.lower() == "received":
            by = _BY.search(_COMMENT.sub(" ", value))
            if by is None or not _ours(provider, by.group(1)):
                break
            if value.lower().lstrip().startswith("from"):
                arrival = value
        own.append((name.lower(), value))
    return own, arrival


def _sending_ip(arrival: str | None, spf: str) -> str | None:
    for text in (spf, arrival or ""):
        for candidate in re.findall(r"\[?([0-9A-Fa-f:.]{7,45})\]?", text):
            try:
                address = ipaddress.ip_address(candidate.strip("."))
            except ValueError:
                continue
            if address.is_global:
                return str(address)
    return None


def read(email: NormalizedEmail, provider: Provider) -> Authentication:
    from_domain = domains.address_domain(email.sender.email)
    own, arrival = _provider_headers(email, provider)
    line = None
    for name, value in own:
        # Gmail names itself; Outlook's own line starts with its result.
        if name == "authentication-results" and (value.lower().lstrip().startswith("mx.google.com") if provider is Provider.GMAIL else re.match(r"\s*(?:[\w.-]+\.(?:outlook|office365)\.com\s*;)?\s*spf=", value, re.IGNORECASE)):
            line = value
            break
    if line is None or arrival is None:
        return Authentication(trusted=False, sending_ip=_sending_ip(arrival, ""), from_domain=from_domain)
    results: dict[str, list[str]] = {}
    aligned = False
    # One method per part; comments may hold anything, so they are removed first.
    spf_comment = " ".join(re.findall(r"sender IP is ([0-9A-Fa-f:.]{3,45})|designates ([0-9A-Fa-f:.]{3,45})", line)[0]) if re.search(r"sender IP is|designates", line) else ""
    for part in _COMMENT.sub(" ", line).split(";"):
        for method, result in _RESULT.findall(part):
            if result.lower() in _RESULTS:
                results.setdefault(method.lower(), []).append(result.lower())
                values = {key.lower(): value.lower() for key, value in _PROPERTY.findall(part)}
                claimed = values.get("header.d") or values.get("header.i", "").rpartition("@")[2] if method.lower() == "dkim" else values.get("smtp.mailfrom", "").rpartition("@")[2] if method.lower() == "spf" else ""
                if result.lower() == "pass" and claimed and from_domain and domains.registrable(domains.to_unicode(claimed)) == domains.registrable(from_domain):
                    aligned = True

    def best(method: str) -> str:
        values = results.get(method, [])
        # Several DKIM signatures: one good one is enough.
        return "pass" if "pass" in values else values[0] if values else "unknown"

    dmarc = best("dmarc")
    return Authentication(True, best("spf"), best("dkim"), dmarc, aligned or dmarc == "pass", _sending_ip(arrival, spf_comment), from_domain)


def _found(source: str, code: str, detail: str, severity: Severity) -> Evidence:
    return Evidence(source=source, code=code, detail=detail[:300], severity=severity)


def examine(email: NormalizedEmail, auth: Authentication, *, mailbox: str, bulk: bool) -> list[Evidence]:
    found, domain = [], auth.from_domain
    owner = domains.registrable(domain)
    if not auth.trusted:
        found.append(_found(AUTH, "not_available", "The provider recorded no usable authentication result.", Severity.INFO))
    elif auth.dmarc == "fail" or (auth.dmarc in {"unknown", "none"} and not auth.aligned and "fail" in {auth.spf, auth.dkim}):
        own = bool(domain) and owner == domains.registrable(domains.address_domain(mailbox)) and owner not in domains.FREEMAIL
        if auth.dmarc == "fail" and own:
            found.append(_found(AUTH, "own_domain_spoofed", f"The message claims to come from your own domain {owner}, but isn't authorized by it.", Severity.HIGH))
        elif auth.dmarc == "fail" and domains.is_protected(owner) and owner not in domains.FREEMAIL:
            found.append(_found(AUTH, "protected_domain_spoofed", f"The message claims to come from {owner}, but isn't authorized by it.", Severity.HIGH))
        else:
            found.append(_found(AUTH, "not_authorized", f"{owner or 'The sender domain'} didn't authorize this message (SPF {auth.spf}, DKIM {auth.dkim}, DMARC {auth.dmarc}). Forwarding can also cause this.", Severity.MEDIUM))
    elif not auth.aligned:
        found.append(_found(AUTH, "not_aligned", f"No check ties this message to {owner or 'its sender domain'} (SPF {auth.spf}, DKIM {auth.dkim}, DMARC {auth.dmarc}).", Severity.LOW))

    if not domain:
        found.append(_found(IDENTITY, "no_sender", "The message has no readable sender address.", Severity.MEDIUM))
    senders = [value for name, value in email.headers if name.lower() == "from"]
    if len(senders) > 1 or (len(senders) == 1 and len(set(_ADDRESS.findall(senders[0].rpartition("<")[2]))) > 1):
        found.append(_found(IDENTITY, "several_senders", "The message names more than one sender.", Severity.MEDIUM))
    written = _ADDRESS.search(email.sender.name)
    if written and not domains.related(domains.address_domain(written.group().lower()), domain):
        found.append(_found(IDENTITY, "address_in_name", f"The sender's name shows {written.group().lower()}, but the address is at {domain}.", Severity.HIGH))
    for brand in domains.brands_named(email.sender.name):
        if owner not in brand.domains:
            free = owner in domains.FREEMAIL
            severity = (Severity.MEDIUM if free else Severity.LOW) if brand.ambiguous else (Severity.HIGH if free else Severity.MEDIUM)
            found.append(_found(IDENTITY, "name_borrowed", f"The sender calls itself {brand.name}, but writes from {domain}.", severity))
            break
    copied = domains.imitates(domain) if domain else None
    if copied is not None:
        severity = {"lookalike": Severity.HIGH, "typo": Severity.MEDIUM, "borrowed": Severity.LOW if copied.brand.ambiguous else Severity.MEDIUM}[copied.kind]
        found.append(_found(IDENTITY, f"sender_{copied.kind}", f"The sender domain {domain} {'is written to look like' if copied.kind == 'lookalike' else 'is one letter away from' if copied.kind == 'typo' else 'uses the name of'} {copied.brand.name}.", severity))
    if any(domains.mixed_scripts(label) for label in domain.split(".")):
        found.append(_found(IDENTITY, "mixed_scripts", f"The sender domain {domain} mixes alphabets.", Severity.HIGH))
    for reply in email.reply_to[:5]:
        other = domains.address_domain(reply.email)
        if other and domain and not domains.related(other, domain):
            to_free = domains.registrable(other) in domains.FREEMAIL and owner not in domains.FREEMAIL
            found.append(_found(IDENTITY, "reply_elsewhere", f"Replies go to {other}, not to {domain}.", Severity.MEDIUM if to_free and not bulk else Severity.LOW))
            break
    for name, value in email.headers:
        if name.lower() == "return-path":
            bounce = domains.address_domain(value.strip().strip("<>"))
            if bounce and domain and not domains.related(bounce, domain):
                found.append(_found(IDENTITY, "bounces_elsewhere", f"Bounces go to {bounce}. Mailing services do this too.", Severity.INFO if auth.aligned else Severity.LOW))
            break
    return found
