"""Gmail's and Graph's messages as one NormalizedEmail.

The sender controls almost every byte, so nothing here may fail on strange input:
a message that can't be read cleanly is still a message someone received.
"""
from __future__ import annotations

import base64
import binascii
import codecs
import re
from datetime import UTC, datetime
from email.header import decode_header, make_header
from email.utils import getaddresses
from typing import Any

from ..domain.messages import Address, AttachmentInfo, NormalizedEmail

MAX_BODY = 1_000_000
MAX_HEADERS = 300
MAX_HEADER = 16_000
MAX_ADDRESSES = 200
MAX_ATTACHMENTS = 200
MAX_DEPTH = 30
# NUL can't be stored by PostgreSQL; lone surrogates can't be encoded.
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


class _Limits:
    def __init__(self) -> None:
        self.hit = False

    def text(self, value: Any, limit: int) -> str:
        cleaned = _UNSTORABLE.sub("\ufffd", value if isinstance(value, str) else "")
        if len(cleaned) > limit:
            self.hit = True
        return cleaned[:limit]

    def items(self, values: list, limit: int) -> list:
        if len(values) > limit:
            self.hit = True
        return values[:limit]


def _decoded(value: str) -> str:
    if "=?" not in value:
        return value
    try:
        return str(make_header(decode_header(value)))
    except (ValueError, LookupError, UnicodeError):
        return value


def _addresses(limits: _Limits, values: list[str]) -> tuple[Address, ...]:
    found = []
    # Parsed before decoding: a decoded name may contain a comma or a second address.
    for name, email in getaddresses([limits.text(value, MAX_HEADER) for value in values]):
        if name or email:
            found.append(Address(email=limits.text(email.strip().lower(), 320), name=limits.text(_decoded(name), 500)))
    return tuple(limits.items(found, MAX_ADDRESSES))


def _base64url(data: Any) -> bytes:
    if not isinstance(data, str):
        return b""
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        return b""


def _charset(content_type: str) -> str:
    match = re.search(r"charset\s*=\s*\"?([^\s\";]+)", content_type, re.IGNORECASE)
    try:
        codec = codecs.lookup(match.group(1)) if match else None
    except (LookupError, ValueError):
        codec = None
    # Python also has "codecs" that aren't text encodings, and ones that unpack or run away.
    return codec.name if codec and codec._is_text_encoding and codec.name not in {"idna", "punycode", "unicode_escape", "raw_unicode_escape", "undefined", "mbcs", "oem"} else "utf-8"


def _integer(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _headers(limits: _Limits, raw: Any) -> tuple[tuple[str, str], ...]:
    pairs = [(item.get("name"), item.get("value")) for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    return tuple((limits.text(name, 200), limits.text(value, MAX_HEADER)) for name, value in limits.items(pairs, MAX_HEADERS) if isinstance(name, str))


def _named(headers: tuple[tuple[str, str], ...], name: str) -> list[str]:
    return [value for key, value in headers if key.lower() == name]


def from_gmail(message: dict[str, Any]) -> NormalizedEmail:
    limits = _Limits()
    payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
    headers = _headers(limits, payload.get("headers"))
    text, html, attachments = [], [], []
    stack: list[tuple[dict, int]] = [(payload, 0)]
    while stack:
        part, depth = stack.pop()
        if depth > MAX_DEPTH:
            limits.hit = True
            continue
        children = part.get("parts")
        stack.extend((child, depth + 1) for child in reversed(children if isinstance(children, list) else []) if isinstance(child, dict))
        mime = limits.text(part.get("mimeType"), 255).lower()
        body = part.get("body") if isinstance(part.get("body"), dict) else {}
        own = _headers(_Limits(), part.get("headers"))
        filename = limits.text(_decoded(part["filename"]) if isinstance(part.get("filename"), str) else "", 1000)
        attached = " ".join(_named(own, "content-disposition")).strip().lower().startswith("attachment")
        if filename or attached or (body.get("attachmentId") and not mime.startswith(("text/plain", "text/html"))):
            # The part's number, not Gmail's attachmentId, which changes with every request.
            attachments.append(AttachmentInfo(provider_attachment_id=limits.text(part.get("partId"), 100), filename=filename, declared_mime_type=mime, size=_integer(body.get("size"))))
        elif mime in {"text/plain", "text/html"}:
            if body.get("attachmentId"):
                limits.hit = True  # a body so long that Gmail keeps it apart
            decoded = _base64url(body.get("data")).decode(_charset(" ".join(_named(own, "content-type"))), "replace")
            (text if mime == "text/plain" else html).append(decoded)
    senders = _addresses(limits, _named(headers, "from"))
    subject = " ".join(_named(headers, "subject")[:1])
    try:
        received = datetime.fromtimestamp(int(message.get("internalDate")) / 1000, UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        received = datetime.now(UTC)
    return NormalizedEmail(
        provider_message_id=str(message["id"]), provider_thread_id=limits.text(message.get("threadId"), 255) or None,
        message_id_header=" ".join(_named(headers, "message-id")[:1]) or None,
        sender=senders[0] if senders else Address(email=""),
        reply_to=_addresses(limits, _named(headers, "reply-to")),
        recipients=_addresses(limits, [*_named(headers, "to"), *_named(headers, "cc")]),
        subject=limits.text(_decoded(subject), 2000), text_body=limits.text("\n".join(text), MAX_BODY), html_body=limits.text("\n".join(html), MAX_BODY),
        received_at=received, headers=headers, attachments=tuple(limits.items(attachments, MAX_ATTACHMENTS)), truncated=limits.hit,
    )


def _graph_addresses(limits: _Limits, raw: Any) -> tuple[Address, ...]:
    found = []
    for item in raw if isinstance(raw, list) else [raw]:
        address = item.get("emailAddress") if isinstance(item, dict) else None
        if isinstance(address, dict):
            found.append(Address(email=limits.text(address.get("address"), 320).strip().lower(), name=limits.text(address.get("name"), 500)))
    return tuple(limits.items(found, MAX_ADDRESSES))


def from_graph(message: dict[str, Any]) -> NormalizedEmail:
    limits = _Limits()
    body = message.get("body") if isinstance(message.get("body"), dict) else {}
    content = limits.text(body.get("content"), MAX_BODY)
    is_html = str(body.get("contentType", "")).lower() == "html"
    attachments = [
        AttachmentInfo(provider_attachment_id=limits.text(item.get("id"), 500), filename=limits.text(item.get("name"), 1000), declared_mime_type=limits.text(item.get("contentType"), 255).lower(), size=_integer(item.get("size")))
        for item in (message.get("attachments") if isinstance(message.get("attachments"), list) else []) if isinstance(item, dict)
    ]
    # `from` is who the message says it is from; `sender` is the mailbox that sent it.
    senders = _graph_addresses(limits, message.get("from")) or _graph_addresses(limits, message.get("sender"))
    try:
        received = datetime.fromisoformat(message["receivedDateTime"])
        received = received if received.tzinfo else received.replace(tzinfo=UTC)
    except (KeyError, TypeError, ValueError):
        received = datetime.now(UTC)
    return NormalizedEmail(
        provider_message_id=str(message["id"]), provider_thread_id=limits.text(message.get("conversationId"), 255) or None,
        message_id_header=limits.text(message.get("internetMessageId"), MAX_HEADER) or None,
        sender=senders[0] if senders else Address(email=""),
        reply_to=_graph_addresses(limits, message.get("replyTo")),
        recipients=(*_graph_addresses(limits, message.get("toRecipients")), *_graph_addresses(limits, message.get("ccRecipients"))),
        subject=limits.text(message.get("subject"), 2000), text_body="" if is_html else content, html_body=content if is_html else "",
        received_at=received.astimezone(UTC), headers=_headers(limits, message.get("internetMessageHeaders")), attachments=tuple(limits.items(attachments, MAX_ATTACHMENTS)), truncated=limits.hit,
    )
