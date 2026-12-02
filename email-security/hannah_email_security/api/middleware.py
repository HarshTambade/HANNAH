"""Correlation ids, security headers, a body limit, unexpected errors and one log line per request."""
from __future__ import annotations

import json
import logging
import time
import uuid

from ..logs import correlation_id

log = logging.getLogger("emailsec.http")
_HEADERS = [
    (b"cache-control", b"no-store"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"),
]


async def _answer(send, status: int, error: str, code: str) -> None:
    body = json.dumps({"error": error, "code": code}).encode()
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class RequestMiddleware:
    def __init__(self, app, max_body_bytes: int):
        self.app, self.max_body_bytes = app, max_body_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        # Always our own id: a caller's would end up in the audit log.
        request_id = uuid.uuid4().hex
        reset = correlation_id.set(request_id)
        began, status = time.perf_counter(), 0

        async def sender(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": [*message.get("headers", []), *_HEADERS, (b"x-correlation-id", request_id.encode())]}
            await send(message)

        try:
            body = await self._read(receive)
            if body is None:
                return await _answer(sender, 413, "The request is too large.", "too-large")
            sent = False

            async def replay():
                nonlocal sent
                if sent:
                    return await receive()
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}

            await self.app(scope, replay, sender)
        except Exception:
            log.exception("unexpected error")
            if status:
                raise
            await _answer(sender, 500, "Something went wrong. It was logged.", "internal")
        finally:
            # The route's template, not the address: no ids and no query string.
            route = getattr(scope.get("route"), "path", "unmatched")
            log.info("request", extra={"fields": {"method": scope["method"], "route": route, "status": status, "ms": round((time.perf_counter() - began) * 1000, 1)}})
            correlation_id.reset(reset)

    async def _read(self, receive) -> bytes | None:
        """The whole body up to the limit, so a request without a declared length can't get around it."""
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return bytes(body)
            body += message.get("body", b"")
            if len(body) > self.max_body_bytes:
                return None
            if not message.get("more_body", False):
                return bytes(body)
