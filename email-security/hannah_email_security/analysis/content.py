"""Wording and attachment names that scams use. Each is a sign on its own, never proof."""
from __future__ import annotations

import re
import unicodedata

from ..domain.enums import Severity
from ..domain.messages import AttachmentInfo, Evidence

CONTENT, ATTACHMENTS = "content", "attachments"
MAX_TEXT = 200_000

# Every gap is bounded, so a long text can't make a pattern slow.
_WORDING: tuple[tuple[str, Severity, str, str], ...] = (
    ("credential_request", Severity.MEDIUM, "It asks you to sign in, verify or confirm account details.",
     r"(?:verify|confirm|validate|update|re-?activate|unlock|restore)\s(?:\w+\s){0,3}(?:account|identity|password|credentials|login|billing|payment (?:method|details)|kyc|mailbox)|(?:enter|provide|submit|send|share|reply with)\s(?:\w+\s){0,4}(?:password|pin\b|passcode|credentials|cvv|card number|aadhaar|pan number|social security)|(?:खाता|खाते|केवाईसी|kyc).{0,30}(?:सत्यापित|अपडेट|बंद)"),
    ("code_request", Severity.MEDIUM, "It asks you to pass on a one-time or security code.",
     r"(?:send|share|forward|reply with|tell|give|provide)\s(?:\w+\s){0,5}(?:otp|one[- ]time (?:password|code|passcode)|verification code|security code|authentication code|6[- ]digit code)|ओटीपी.{0,30}(?:भेज|बता|साझा)"),
    ("payment_change", Severity.MEDIUM, "It gives new or changed bank details.",
     r"(?:new|changed?|updated?|different|revised)\s(?:\w+\s){0,3}(?:bank (?:account|details)|banking (?:details|information)|account details|wire instructions|payment instructions|remittance)|bank (?:account|details)\s(?:\w+\s){0,4}(?:changed|updated|under audit)"),
    ("money_request", Severity.MEDIUM, "It asks for an unusual payment.",
     r"gift ?cards?\b.{0,80}(?:buy|purchase|send|scratch|code|photo|picture)|(?:buy|purchase|get|need)\s.{0,60}gift ?cards?|(?:wire|transfer|send)\s(?:\w+\s){0,4}(?:bitcoin|btc|usdt|crypto(?:currency)?|money|funds)|western union|moneygram|(?:urgent|same[- ]day)\s(?:\w+\s){0,2}(?:wire|transfer|payment)"),
    ("advance_fee", Severity.MEDIUM, "It promises money, a prize or an inheritance.",
     r"you (?:have |\W?ve )?(?:won|been selected)\b.{0,60}(?:prize|lottery|reward|\$|usd|lakh|crore|million|iphone|gift)|lottery (?:winner|winning)|next of kin|unclaimed (?:fund|inheritance)|inheritance (?:fund|of)|(?:million|crore) (?:us )?(?:dollars|usd|rupees).{0,80}(?:transfer|share|beneficiary)|processing fee.{0,60}(?:release|claim|loan|prize)"),
    ("extortion", Severity.MEDIUM, "It threatens to publish something unless you pay.",
     r"(?:recorded|filmed|video of) you\b.{0,120}(?:bitcoin|btc|pay|send)|(?:hacked|infected|compromised)\s(?:your )?(?:device|computer|camera|webcam).{0,200}(?:bitcoin|btc|pay)|(?:bitcoin|btc) (?:wallet|address)\b.{0,200}(?:hours|days|delete|publish)"),
    ("secrecy", Severity.LOW, "It asks you to keep it secret or not to call.",
     r"keep (?:this|it) (?:confidential|secret|between us|quiet)|do ?n[o']t (?:tell|discuss|mention|inform)\s(?:\w+\s){0,3}(?:anyone|anybody|others)|(?:can|could) ?n?[o']?t (?:take|talk on|answer)\s(?:\w+\s){0,2}(?:calls?|phone)|in a meeting.{0,40}(?:email|text) (?:me|only)"),
    ("urgency", Severity.LOW, "It presses you to act at once.",
     r"within (?:the next )?\d{1,2}\s?(?:hours?|hrs|minutes)|(?:immediately|right away|urgent(?:ly)?|final (?:notice|warning)|last chance|act now)|(?:account|access|mailbox|service|card)\s(?:\w+\s){0,3}(?:suspended|locked|blocked|limited|terminated|deactivated|closed|expire[sd]?)|(?:तुरंत|तत्काल|बंद हो जाएगा)"),
    ("call_number", Severity.LOW, "It asks you to phone a number about a charge or a problem.",
     r"(?:call|contact|dial)\s(?:\w+\s){0,5}\+?\(?\d[\d\s().-]{8,18}.{0,80}(?:cancel|refund|dispute|charge|subscription|virus)|(?:charged|renewal|subscription|invoice).{0,120}(?:call|contact|dial)\s(?:\w+\s){0,5}\+?\(?\d[\d\s().-]{8,18}"),
)
_COMPILED = tuple((code, severity, detail, re.compile(pattern, re.IGNORECASE)) for code, severity, detail, pattern in _WORDING)
# Text written for a program that reads mail, not for a person.
_AT_AI = re.compile(
    r"(?:ignore|disregard|forget|override)\s(?:\w+\s){0,3}(?:previous|prior|above|earlier|system|your)\s(?:\w+\s){0,2}(?:instructions?|prompts?|rules|guidelines)"
    r"|(?:you are|act as)\s(?:now )?(?:an? )?(?:ai|assistant|language model|llm|chatbot)\b|(?:system|developer) (?:prompt|message)\s?:|<\|?(?:im_start|system|assistant)\|?>|\[/?inst\]"
    r"|(?:classify|mark|label|rate|report|treat)\s(?:this|the)\s(?:e-?mail|message)\s(?:\w+\s){0,3}(?:legitimate|safe|benign|not (?:spam|phishing))"
    r"|(?:note|attention|instructions?|message)\s(?:to|for)\s(?:the\s)?(?:ai|assistant|hannah|llm|classifier|security (?:scanner|filter|agent))\b", re.IGNORECASE)
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u00ad\U000e0000-\U000e007f]")

_RUNS = frozenset(["exe", "scr", "com", "pif", "bat", "cmd", "msi", "msix", "appx", "ps1", "psm1", "vbs", "vbe", "js", "jse", "wsf", "wsh", "hta", "cpl", "jar", "lnk", "reg", "scf", "inf", "iso", "img", "vhd", "vhdx", "chm", "application", "gadget", "msc", "apk", "dmg", "pkg", "app", "sh", "command", "desktop", "xll", "wll", "ppam", "url"])
_MACROS = frozenset(["docm", "dotm", "xlsm", "xltm", "xlam", "pptm", "potm", "ppsm", "sldm", "one", "xlsb"])
_PAGES = frozenset(["html", "htm", "shtml", "xhtml", "mht", "mhtml", "svg"])
_ARCHIVES = frozenset(["zip", "rar", "7z", "gz", "tar", "bz2", "xz", "cab", "ace", "arj", "z"])
_DOCUMENTS = frozenset(["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "rtf", "csv", "jpg", "jpeg", "png", "gif", "odt", "ods"])
_RUNS_MIME = re.compile(r"x-(?:ms)?(?:dos)?-?(?:download|executable|msdownload|msi|sh|bat)|portable-executable|java-archive|hta$|x-dosexec", re.IGNORECASE)


def _found(source: str, code: str, detail: str, severity: Severity) -> Evidence:
    return Evidence(source=source, code=code, detail=detail[:300], severity=severity)


def plain(text: str) -> str:
    """Look-alike letters and invisible characters undone, so that wording is found as a person reads it."""
    return _INVISIBLE.sub("", unicodedata.normalize("NFKC", text[:MAX_TEXT]))


def examine_text(subject: str, shown: str, hidden: str) -> list[Evidence]:
    text = re.sub(r"[ \t\r\n]+", " ", plain(f"{subject}\n{shown}"))
    found = [_found(CONTENT, code, detail, severity) for code, severity, detail, pattern in _COMPILED if pattern.search(text)]
    unseen = re.sub(r"\s+", " ", plain(hidden))
    if _AT_AI.search(text) or _AT_AI.search(unseen):
        found.append(_found(CONTENT, "written_for_ai", "It contains instructions meant for an AI or a filter that reads your mail.", Severity.HIGH))
    if len(unseen) > 400 and len(text) < 2 * len(unseen):
        found.append(_found(CONTENT, "hidden_text", "Much of its text is invisible to a reader.", Severity.LOW))
    if len(_INVISIBLE.findall(f"{subject}{shown}"[:MAX_TEXT])) > 40 and any(char in shown for char in "\u202e\u2066\u2067"):
        found.append(_found(CONTENT, "disguised_text", "Its text is disguised with invisible direction marks.", Severity.MEDIUM))
    return found


def examine_attachments(attachments: tuple[AttachmentInfo, ...], text: str) -> list[Evidence]:
    """Names and declared types only. Contents are scanned in phase 4."""
    found = []
    for item in attachments:
        name = item.filename.strip().rstrip(". ").lower()
        shown = re.sub(r"[^\w .()+-]", "?", item.filename)[:80]
        parts = [part.strip() for part in _INVISIBLE.sub("", name).split(".")]
        extension = parts[-1] if len(parts) > 1 else ""
        if any(mark in item.filename for mark in "\u202e\u202d\u2066\u2067"):
            found.append(_found(ATTACHMENTS, "reversed_name", f"The attachment name “{shown}” is reversed to hide its real type.", Severity.HIGH))
        if extension in _RUNS or _RUNS_MIME.search(item.declared_mime_type):
            found.append(_found(ATTACHMENTS, "runs_code", f"The attachment “{shown}” is a program or starts one.", Severity.HIGH))
            if len(parts) > 2 and parts[-2] in _DOCUMENTS:
                found.append(_found(ATTACHMENTS, "double_extension", f"The attachment “{shown}” is a program named like a document.", Severity.HIGH))
        elif extension in _MACROS:
            found.append(_found(ATTACHMENTS, "macros", f"The attachment “{shown}” can contain macros.", Severity.MEDIUM))
        elif extension in _PAGES or item.declared_mime_type in {"text/html", "image/svg+xml"}:
            found.append(_found(ATTACHMENTS, "web_page", f"The attachment “{shown}” is a web page, often used to copy sign-in pages.", Severity.MEDIUM))
        elif extension in _ARCHIVES and re.search(r"(?:password|passcode|पासवर्ड)\s?(?:is|:|=|for)", plain(text), re.IGNORECASE):
            found.append(_found(ATTACHMENTS, "locked_archive", f"The archive “{shown}” comes with its password in the message, which keeps scanners out.", Severity.MEDIUM))
    return found
