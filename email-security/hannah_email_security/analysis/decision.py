"""From evidence to a classification. Plain code, no model.

The limits on the model's opinion, which an email's author may have influenced:
- it can never confirm a threat: only evidence from at least two kinds of check can;
- it can never remove or outweigh evidence;
- calling a message legitimate needs its agreement and clean checks and a verified sender.

`confidence` is how settled the rules are. It isn't a probability, and nothing has
been measured that would make it one.
"""
from __future__ import annotations

from ..domain.enums import Classification, Severity
from ..domain.messages import AnalysisResult, Evidence
from ..interfaces.ports import ClassifierOpinion
from .authentication import Authentication

RULES_VERSION = "rules-1"
NO_MODEL = f"{RULES_VERSION}; no model"
NONE, WARN, REVIEW, QUARANTINE = "none", "warn", "review", "quarantine"

BENIGN = frozenset({Classification.LEGITIMATE, Classification.PROMOTIONAL, Classification.TRANSACTIONAL, Classification.NEWSLETTER})
MALICIOUS = frozenset({
    Classification.PHISHING, Classification.MALWARE_DELIVERY, Classification.IMPERSONATION, Classification.BUSINESS_EMAIL_COMPROMISE, Classification.CREDENTIAL_THEFT, Classification.FINANCIAL_FRAUD,
})
_MODEL_HEARD = 0.7
_ORDER = {Severity.INFO: 0, Severity.LOW: 1, Severity.MEDIUM: 2, Severity.HIGH: 3, Severity.CRITICAL: 4}


def _kind(codes: set[str], opinion: ClassifierOpinion | None) -> Classification:
    identity = bool(codes & {"own_domain_spoofed", "protected_domain_spoofed", "address_in_name", "name_borrowed", "sender_lookalike", "sender_typo", "sender_borrowed", "mixed_scripts", "reply_elsewhere"})
    deceptive = bool(codes & {"lookalike_domain", "typo_domain", "borrowed_name", "text_mismatch", "hidden_host", "ip_address", "unsafe_scheme", "form"})
    if codes & {"runs_code", "double_extension", "reversed_name", "malware_found", "disguised_program", "file_is_program", "program_inside", "hidden_macros", "remote_template", "pdf_launch", "pdf_autorun", "rule_match"}:
        return Classification.MALWARE_DELIVERY
    if "password_form" in codes or ("code_request" in codes and (identity or deceptive)):
        return Classification.CREDENTIAL_THEFT
    if codes & {"payment_change", "money_request"} and identity and not deceptive:
        return Classification.BUSINESS_EMAIL_COMPROMISE
    if deceptive or codes & {"credential_request", "web_page", "page_asks_password", "bad_reputation"}:
        return Classification.PHISHING
    if codes & {"payment_change", "money_request", "advance_fee", "extortion", "call_number"}:
        return Classification.FINANCIAL_FRAUD
    if identity:
        return Classification.IMPERSONATION
    return opinion.classification if opinion and opinion.classification in MALICIOUS else Classification.PHISHING


def decide(evidence: list[Evidence], opinion: ClassifierOpinion | None, *, auth: Authentication, bulk: bool, seen_whole: bool) -> AnalysisResult:
    unique = {(item.source, item.code): item for item in sorted(evidence, key=lambda item: _ORDER[item.severity])}
    evidence = sorted(unique.values(), key=lambda item: -_ORDER[item.severity])
    strong = {item.source for item in evidence if item.severity in {Severity.HIGH, Severity.CRITICAL}}
    medium = {item.source for item in evidence if item.severity is Severity.MEDIUM} - strong
    codes = {item.code for item in evidence if _ORDER[item.severity] >= _ORDER[Severity.LOW]}
    heard = opinion is not None and opinion.confidence >= _MODEL_HEARD
    accused = heard and opinion.classification in MALICIOUS
    cleared = heard and opinion.classification in BENIGN
    version = f"{RULES_VERSION}; {opinion.model_version}" if opinion else NO_MODEL

    def result(classification: Classification, confidence: float, severity: Severity, action: str, reason: str) -> AnalysisResult:
        return AnalysisResult(classification=classification, confidence=round(confidence, 2), severity=severity, explanation=_explain(reason, evidence, opinion), evidence=tuple(evidence), recommended_action=action, model_version=version)

    if "blocked_by_you" in codes:
        # The person's own decision, made earlier: it needs no second opinion.
        kind = _kind(codes - {"blocked_by_you"}, opinion) if len(codes) > 1 else Classification.SUSPICIOUS
        return result(kind, 0.95, Severity.HIGH, QUARANTINE, "You blocked this sender, domain or file.")
    if len(strong) >= 2 or (strong and len(medium) >= 2):
        kind = _kind(codes, opinion)
        severity = Severity.CRITICAL if kind is Classification.MALWARE_DELIVERY and len(strong) >= 2 else Severity.HIGH
        return result(kind, min(0.97, 0.75 + 0.07 * len(strong) + 0.03 * len(medium) + (0.03 if accused else 0)), severity, QUARANTINE, "Several independent checks found strong signs of a threat.")
    if strong or len(medium) >= 2 or (medium and accused):
        return result(Classification.SUSPICIOUS, 0.65 if strong else 0.55, Severity.MEDIUM, WARN, "There are signs of a threat, but not enough to be sure.")
    if accused:
        return result(Classification.SUSPICIOUS, 0.45, Severity.MEDIUM, REVIEW, "The local model is suspicious of this message. No other check found a strong sign, so this isn't certain.")
    if opinion is not None and opinion.classification is Classification.SUSPICIOUS:
        return result(Classification.SUSPICIOUS, 0.4, Severity.LOW, REVIEW, "The local model is unsure about this message.")
    if heard and opinion.classification is Classification.SPAM:
        return result(Classification.SPAM, min(0.8, opinion.confidence), Severity.LOW, NONE if not medium else REVIEW, "This looks like unwanted bulk mail.")
    if cleared and auth.aligned and seen_whole and (not medium or opinion.confidence >= 0.85):
        kind = opinion.classification
        if kind is Classification.LEGITIMATE and bulk:
            kind = Classification.NEWSLETTER
        return result(kind, min(0.9 if not medium else 0.6, opinion.confidence), Severity.INFO if not medium else Severity.LOW, NONE, "The sender is verified and no check found a sign of a threat." if not medium else "The sender is verified. One check found something unusual.")
    if opinion is None and not medium:
        return result(Classification.UNKNOWN, 0.2, Severity.INFO, NONE, "The fixed checks found nothing, but the local model hasn't read this message yet. It isn't confirmed safe.")
    missing = "the sender isn't verified" if not auth.aligned else "part of the message or an attachment couldn't be checked" if not seen_whole else "the checks don't agree"
    return result(Classification.UNKNOWN, 0.3, Severity.LOW, REVIEW if medium or not cleared else WARN, f"I can't tell whether this message is safe: {missing}. Don't open its links or attachments until you have checked it.")


def _explain(reason: str, evidence: list[Evidence], opinion: ClassifierOpinion | None) -> str:
    lines = [reason]
    shown = [item for item in evidence if _ORDER[item.severity] >= _ORDER[Severity.LOW]][:8]
    if shown:
        lines += ["Found:"] + [f"- {item.detail}" for item in shown]
    if opinion is not None and opinion.reasons:
        lines += [f"The local model's opinion ({opinion.classification.value.replace('_', ' ')}):"] + [f"- {item}" for item in opinion.reasons[:5]]
    return "\n".join(lines)
