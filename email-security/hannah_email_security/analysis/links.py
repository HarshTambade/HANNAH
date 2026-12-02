"""What an address shows about itself. Nothing is looked up or opened; that is phase 4."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from ..domain.enums import Severity
from ..domain.messages import Evidence
from . import domains
from .document import Document, Link

SOURCE = "links"
_WEB = frozenset({"http", "https"})
_SHOWN_DOMAIN = re.compile(r"(?:https?://)?((?:[\w-]{1,63}\.){1,8}[a-z]{2,24})(?:[/:?#]\S*)?", re.IGNORECASE)
_SIGN_IN = re.compile(r"log[-_]?in|sign[-_]?in|verif(?:y|ication)|account|secure|password|passwd|credential|webscr|update|unlock|confirm|kyc|otp", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedLink:
    link: Link
    scheme: str
    host: str  # unicode, lower case; "" when there is none
    domain: str


def parse(link: Link) -> ParsedLink | None:
    """None when no browser would open it."""
    raw = link.url.strip().replace("\\", "/")
    if raw.startswith("//"):
        raw = f"https:{raw}"
    if raw.lower().startswith("www."):
        raw = f"http://{raw}"
    try:
        parts = urlsplit(raw)
        host = unquote(parts.hostname or "").strip(".").lower()
        _ = parts.port
    except ValueError:
        return None
    host = domains.to_unicode(host.translate({0x3002: ".", 0xFF0E: ".", 0xFF61: "."}))
    if parts.scheme.lower() in _WEB and (not host or len(host) > 253 or any(char.isspace() for char in host)):
        return None
    return ParsedLink(link, parts.scheme.lower(), host, domains.registrable(host))


def _found(code: str, detail: str, severity: Severity) -> Evidence:
    return Evidence(source=SOURCE, code=code, detail=detail[:300], severity=severity)


def examine(document: Document, *, sender_domain: str, bulk: bool, authenticated: bool) -> tuple[list[ParsedLink], list[Evidence]]:
    parsed, evidence = [], []
    for link in document.links:
        item = parse(link)
        if item is None:
            evidence.append(_found("invalid_link", "A link's address isn't valid.", Severity.LOW))
            continue
        parsed.append(item)
        if item.scheme in {"javascript", "vbscript", "data", "file", "blob"}:
            evidence.append(_found("unsafe_scheme", f"A link uses “{item.scheme}:”, which runs or carries content instead of opening a page.", Severity.HIGH))
            continue
        if item.scheme not in _WEB:
            continue
        evidence += _about(item, sender_domain=sender_domain, bulk=bulk, authenticated=authenticated)
    if document.has_password_field:
        evidence.append(_found("password_form", "The message itself asks for a password in a form.", Severity.HIGH))
    elif document.has_form:
        evidence.append(_found("form", "The message contains a form that sends what is typed into it.", Severity.MEDIUM))
    if document.has_script:
        evidence.append(_found("script", "The message contains script code. Mail programs don't run it.", Severity.LOW))
    return parsed, evidence


def _about(item: ParsedLink, *, sender_domain: str, bulk: bool, authenticated: bool) -> list[Evidence]:
    found, host = [], item.host
    parts = urlsplit(item.link.url.replace("\\", "/"))
    if parts.username is not None and "@" in parts.netloc:
        found.append(_found("hidden_host", f"A link is written to look like another address but opens {host}.", Severity.HIGH))
    if domains.as_ip(host) is not None:
        found.append(_found("ip_address", f"A link opens a bare IP address ({host}) instead of a named site.", Severity.MEDIUM))
    if any(domains.mixed_scripts(label) for label in host.split(".")):
        found.append(_found("mixed_scripts", f"The address {host} mixes alphabets, which imitates other names.", Severity.HIGH))
    elif "xn--" in item.link.url.lower() or not host.isascii():
        found.append(_found("international_name", f"The address {host} uses letters outside English. Often legitimate.", Severity.LOW))
    if domains.registrable(host) in domains.SHORTENERS:
        found.append(_found("shortened", f"A shortened link ({host}) hides where it goes.", Severity.LOW))
    try:
        port = parts.port
    except ValueError:
        port = None
    if port not in {None, 80, 443}:
        found.append(_found("unusual_port", f"A link to {host} uses the unusual port {port}.", Severity.LOW))
    copied = domains.imitates(host)
    if copied is not None:
        if copied.kind == "lookalike":
            found.append(_found("lookalike_domain", f"{host} is written to look like {copied.brand.name}.", Severity.HIGH))
        elif copied.kind == "typo":
            found.append(_found("typo_domain", f"{host} is one letter away from {copied.brand.name}.", Severity.MEDIUM))
        else:
            found.append(_found("borrowed_name", f"{host} uses the name {copied.brand.name} but doesn't belong to it.", Severity.LOW if copied.brand.ambiguous else Severity.HIGH if _SIGN_IN.search(item.link.url) else Severity.MEDIUM))
    # The text shows one site and the link opens another.
    shown = _SHOWN_DOMAIN.fullmatch(item.link.text.strip()) if item.link.origin == "anchor" else None
    if shown is not None:
        named = domains.to_unicode(shown.group(1).lower())
        if domains.has_known_suffix(named) and not domains.related(named, host):
            protected = domains.is_protected(domains.registrable(named))
            # Newsletters route their own links through a counting service.
            counting = bulk and authenticated and (not protected or domains.related(named, sender_domain))
            found.append(_found("text_mismatch", f"A link shows {named} but opens {host}.", Severity.LOW if counting else Severity.HIGH if protected else Severity.MEDIUM))
    return found
