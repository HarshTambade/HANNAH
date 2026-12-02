"""One representation for both providers, whatever the sender wrote."""
from __future__ import annotations

import random

import pytest
from fakes import b64, gmail_message, graph_message

from hannah_email_security.providers.http import CursorExpired, NotFound, ProviderError, ProviderHttp, RateLimited, ReauthorizationRequired, Rejected, Unauthorized
from hannah_email_security.providers.normalize import MAX_BODY, from_gmail, from_graph


def single(value: bytes, content_type: str) -> dict:
    return {"id": "m", "payload": {"mimeType": "text/plain", "headers": [{"name": "Content-Type", "value": content_type}], "body": {"data": b64(value)}}}


def test_gmail_and_graph_agree():
    for message in (from_gmail(gmail_message("m1")), from_graph(graph_message("m1"))):
        assert message.sender.email == "support@bank.example" and message.sender.name == "Bank Support"
        assert [item.email for item in message.reply_to] == ["evil@other.example"]
        assert message.subject == "Your statement" and message.message_id_header == "<m1@bank.example>"
        assert [value for name, value in message.headers if name == "Received"] == ["from a", "from b"]
        (attachment,) = message.attachments
        assert (attachment.filename, attachment.declared_mime_type, attachment.size) == ("invoice.pdf", "application/pdf", 1234)
        assert message.received_at.utcoffset().total_seconds() == 0 and not message.truncated


def test_gmail_bodies_and_stable_attachment_reference():
    message = from_gmail(gmail_message("m1"))
    assert message.text_body == "Hello plain" and "https://evil.example" in message.html_body
    assert message.attachments[0].provider_attachment_id == "1"


def test_graph_html_is_kept_unchanged_for_inspection():
    message = from_graph(graph_message("m1"))
    assert "<script>" in message.html_body and message.text_body == ""


@pytest.mark.parametrize(("raw", "content_type", "expected"), [
    ("Grüße".encode("latin-1"), "text/plain; charset=iso-8859-1", "Grüße"), ("नमस्ते".encode(), "text/plain", "नमस्ते"),
    (b"caf\xe9", "text/plain; charset=utf-8", "caf\ufffd"), (b"plain", "text/plain; charset=made-up", "plain"),
    (b"aGk=", "text/plain; charset=base64", "aGk="), (b"x" * 10, "text/plain; charset=zlib", "x" * 10), (rb"A", "text/plain; charset=unicode_escape", r"A"),
])
def test_text_encodings(raw, content_type, expected):
    assert from_gmail(single(raw, content_type)).text_body == expected


def gmail_headers(**headers) -> dict:
    return {"id": "m", "payload": {"headers": [{"name": name.replace("_", "-"), "value": value} for name, value in headers.items()]}}


def test_encoded_names_cant_smuggle_an_address():
    # Decodes to: "PayPal <service@paypal.com>, x"
    message = from_gmail(gmail_headers(From="=?utf-8?q?PayPal_=3Cservice=40paypal=2Ecom=3E=2C_x?= <evil@bad.example>", Subject="=?utf-8?b?4pyF?= ok"))
    assert message.sender.email == "evil@bad.example" and "service@paypal.com" in message.sender.name
    assert message.subject == "✅ ok"


@pytest.mark.parametrize("sender", ["", "no address here", "<>", "a@b <c@d> e@f", "\x00evil\x00@bad.example", "=?bad?x?y?=", "x" * 50_000, '"unclosed <a@b.example>', "\ud800@x.example", "=?utf-8?b?!!!?= <a@b.example>"])
def test_strange_senders_never_fail(sender):
    message = from_gmail(gmail_headers(From=sender))
    assert len(message.sender.email) <= 320 and "\x00" not in message.sender.email
    message.model_dump_json()


def test_unstorable_characters_are_replaced():
    message = from_gmail({**single(b"a\x00b", "text/plain"), "threadId": "t\x00"})
    assert message.text_body == "a\ufffdb" and "\x00" not in message.provider_thread_id
    assert "\x00" not in from_graph(graph_message("m", subject="a\x00b")).subject


def test_limits_are_applied_and_admitted():
    assert len(from_gmail(single(b"x" * (MAX_BODY + 5), "text/plain")).text_body) == MAX_BODY
    assert from_gmail(single(b"x" * (MAX_BODY + 5), "text/plain")).truncated
    assert from_graph(graph_message("m", attachments=[{"id": str(n)} for n in range(500)])).truncated
    deep = {"mimeType": "text/plain", "body": {"data": b64("deep")}}
    for _ in range(5000):
        deep = {"mimeType": "multipart/mixed", "parts": [deep]}
    assert from_gmail({"id": "m", "payload": deep}).truncated
    large = {"id": "m", "payload": {"mimeType": "text/html", "body": {"attachmentId": "a", "size": 9_000_000}}}
    assert from_gmail(large).truncated


def test_a_text_file_sent_as_an_attachment_is_an_attachment():
    message = from_gmail({"id": "m", "payload": {"parts": [{"mimeType": "text/html", "partId": "2", "headers": [{"name": "Content-Disposition", "value": "ATTACHMENT"}], "body": {"size": 3, "data": b64("x")}}]}})
    assert message.html_body == "" and message.attachments[0].provider_attachment_id == "2"


def test_damaged_messages_never_fail():
    generator = random.Random(7)

    def damage(value):
        if isinstance(value, dict):
            return {key: damage(item) for key, item in value.items() if key == "id" or generator.random() > 0.1}
        if isinstance(value, list):
            return [damage(item) for item in value]
        return value if generator.random() > 0.25 else generator.choice([None, 7, "", [], {}, "\x00", True, -1, 1e300])

    for _ in range(3000):
        for build, normalize in ((gmail_message, from_gmail), (graph_message, from_graph)):
            normalize({**damage(build("m1")), "id": "m1"}).model_dump_json()


# ---------- calls to providers ----------
def answered(status, body=None, text=None, **headers):
    import httpx
    return ProviderHttp(httpx.MockTransport(lambda request: httpx.Response(status, json=body, headers=headers) if text is None else httpx.Response(status, text=text, headers=headers)))


URL = "https://gmail.googleapis.com/x"


@pytest.mark.parametrize("url", [
    "https://evil.example/x", "http://graph.microsoft.com/x", "https://graph.microsoft.com.evil.example/", "https://graph.microsoft.com@evil.example/", "https://user@graph.microsoft.com/",
    "https://graph.microsoft.com:8443/", "https://169.254.169.254/", "https://localhost/", "file:///etc/passwd", "https://GRAPH.microsoft.com.", "//evil.example",
])
def test_a_token_is_never_sent_anywhere_else(url):
    import httpx
    sent = []
    http = ProviderHttp(httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200, json={})))
    with pytest.raises((Rejected, httpx.InvalidURL)):
        http.request("GET", url, token="t")
    assert sent == []


def test_redirects_are_not_followed():
    with pytest.raises(Rejected):
        answered(302, {}, location="https://evil.example").request("GET", URL, token="t")


@pytest.mark.parametrize(("status", "body", "expected"), [
    (401, {"error": {"code": 401}}, Unauthorized), (400, {"error": "invalid_grant"}, ReauthorizationRequired), (401, {"error": "invalid_client"}, Unauthorized),
    (404, {}, NotFound), (410, {}, CursorExpired), (429, {}, RateLimited), (403, {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}, RateLimited),
    (403, {"error": {"errors": [{"reason": "insufficientPermissions"}]}}, Rejected), (500, {}, ProviderError), (503, [], ProviderError), (400, {"error": None}, Rejected),
])
def test_provider_errors(status, body, expected):
    with pytest.raises(ProviderError) as caught:
        answered(status, body).request("GET", URL)
    assert type(caught.value) is expected


@pytest.mark.parametrize(("header", "low", "high"), [("30", 30, 30), ("999999", 21600, 21600), ("-5", None, None), ("nan", None, None), ("soon", None, None), ("Wed, 21 Oct 2099 07:28:00 GMT", 21600, 21600), ("Wed, 21 Oct 2015 07:28:00 GMT", None, None)])
def test_retry_after(header, low, high):
    with pytest.raises(RateLimited) as caught:
        answered(429, {}, **{"retry-after": header}).request("GET", URL)
    assert caught.value.retry_after is None if low is None else low <= caught.value.retry_after <= high


def test_error_text_holds_nothing_from_the_response():
    with pytest.raises(Rejected) as caught:
        answered(400, {"error": {"code": "my secret <b>", "message": "refresh-token-value"}}).request("GET", URL)
    assert "secret" not in str(caught.value) and "refresh-token-value" not in str(caught.value)


def test_invalid_and_oversized_answers(monkeypatch):
    with pytest.raises(ProviderError):
        answered(200, text="<html>").request("GET", URL)
    monkeypatch.setattr("hannah_email_security.providers.http.MAX_RESPONSE_BYTES", 10)
    with pytest.raises(Rejected):
        answered(200, text="x" * 100).request("GET", URL)
