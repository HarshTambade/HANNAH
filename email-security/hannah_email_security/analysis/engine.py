"""Runs every check on one email. Reads no database and no network, except through the classifier it is given."""
from __future__ import annotations

from dataclasses import dataclass

from ..domain.enums import Provider
from ..domain.messages import AnalysisResult, Evidence, NormalizedEmail
from ..interfaces.ports import EmailClassifier
from . import authentication, content, decision, document, links
from .authentication import Authentication
from .document import Document
from .links import ParsedLink


@dataclass(frozen=True)
class Findings:
    email: NormalizedEmail
    auth: Authentication
    document: Document
    links: list[ParsedLink]
    evidence: list[Evidence]
    bulk: bool
    seen_whole: bool


def check(email: NormalizedEmail, provider: Provider, mailbox: str) -> Findings:
    names = {name.lower() for name, _ in email.headers}
    bulk = "list-unsubscribe" in names or "list-id" in names
    auth = authentication.read(email, provider)
    page = document.read(email.html_body, email.text_body)
    parsed, evidence = links.examine(page, sender_domain=auth.from_domain, bulk=bulk, authenticated=auth.aligned)
    # Both versions: a message can show a scanner one text and the reader another.
    text = page.text if not email.html_body else f"{page.text}\n{email.text_body}"
    evidence += authentication.examine(email, auth, mailbox=mailbox, bulk=bulk)
    evidence += content.examine_text(email.subject, text, page.hidden_text)
    evidence += content.examine_attachments(email.attachments, text)
    return Findings(email, auth, page, parsed, evidence, bulk, seen_whole=not email.truncated and not page.incomplete)


def analyze(findings: Findings, classifier: EmailClassifier | None, extra: list[Evidence] | None = None, *, unchecked: bool = False) -> AnalysisResult:
    """Raises the classifier's own errors, so the caller decides whether to try again or go on without it."""
    opinion = classifier.classify(findings.email, findings.document.text or findings.email.text_body, [item.host for item in findings.links if item.host], tuple(findings.evidence + (extra or []))) if classifier else None
    evidence = findings.evidence + (extra or [])
    # An attachment that couldn't be checked leaves part of the message unseen.
    return decision.decide(evidence, opinion, auth=findings.auth, bulk=findings.bulk, seen_whole=findings.seen_whole and not unchecked)
