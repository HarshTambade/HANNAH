"""Google's and Microsoft's servers, as far as this service uses them. They check what they are sent."""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx

GMAIL_SCOPES = "openid email https://www.googleapis.com/auth/gmail.readonly"
GRAPH_SCOPES = "openid User.Read Mail.Read"


def b64(text: str | bytes) -> str:
    return base64.urlsafe_b64encode(text if isinstance(text, bytes) else text.encode()).decode().rstrip("=")


def answer(status: int, body=None, **headers) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers) if body is not None else httpx.Response(status, headers=headers)


def error(status: int, reason: str, **headers) -> httpx.Response:
    return answer(status, {"error": {"code": status, "errors": [{"reason": reason}]}}, **headers)


class FakeProviders:
    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.codes: dict[str, dict] = {}
        self.refresh_tokens: dict[str, str] = {}  # token -> "gmail" | "outlook"
        self.access_tokens: dict[str, str] = {}
        self.serial = 0
        self.gmail_scopes, self.graph_scopes = GMAIL_SCOPES, GRAPH_SCOPES
        self.give_refresh = True
        self.gmail_owner = {"sub": "g-1", "email": "Alice@gmail.example"}
        self.graph_owner = {"id": "m-1", "mail": None, "userPrincipalName": "alice@outlook.example"}
        self.gmail: dict[str, dict] = {}
        self.history: list[tuple[int, str, list[str]]] = []
        self.history_id = 100
        self.oldest_history = 100
        self.graph: dict[str, dict] = {}
        self.graph_order: list[str] = []
        self.delta_expired = False
        self.page_size = 500
        self.subscriptions: dict[str, dict] = {}
        self.watching = False
        self.revoked: list[str] = []
        self.override = None  # callable(request) -> Response | None
        self.jwks: dict = {"keys": []}
        # (message id, Gmail part number or Graph attachment id) -> bytes
        self.files: dict[tuple[str, str], bytes] = {}

    # ---------- what a test does ----------
    def deliver_gmail(self, message_id: str, labels=("INBOX",), **message) -> None:
        self.history_id += 10
        self.gmail[message_id] = message or gmail_message(message_id)
        self.history.append((self.history_id, message_id, list(labels)))

    def deliver_graph(self, message_id: str, **message) -> None:
        self.graph[message_id] = message or graph_message(message_id)
        self.graph_order.append(message_id)

    def expire_access_tokens(self) -> None:
        self.access_tokens.clear()

    def end_grant(self) -> None:
        self.access_tokens.clear()
        self.refresh_tokens.clear()

    def approve(self, authorize_url: str, code: str = "code-1") -> tuple[str, str]:
        """What a person's browser brings back after consenting: (state, code)."""
        query = dict(parse_qsl(urlsplit(authorize_url).query))
        assert query["code_challenge_method"] == "S256" and query["response_type"] == "code"
        self.codes[code] = query
        return query["state"], code

    def count(self, path: str, method: str = "GET") -> int:
        return sum(1 for request in self.calls if request.method == method and request.url.path.startswith(path))

    # ---------- the servers ----------
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.override is not None:
            special = self.override(request)
            if special is not None:
                return special
        host, path = request.url.host, request.url.path
        if host == "oauth2.googleapis.com" and path == "/token":
            return self._token(request, "gmail")
        if host == "oauth2.googleapis.com" and path == "/revoke":
            self.revoked.append(parse_qs(request.content.decode())["token"][0])
            self.end_grant()
            return answer(200, {})
        if host == "login.microsoftonline.com" and path == "/common/oauth2/v2.0/token":
            return self._token(request, "outlook")
        if host == "www.googleapis.com" and path == "/oauth2/v3/certs":
            return answer(200, self.jwks)
        kind = self.access_tokens.get(request.headers.get("authorization", "").removeprefix("Bearer "))
        wanted = "outlook" if host == "graph.microsoft.com" else "gmail"
        if kind != wanted:
            return error(401, "authError")
        if host == "openidconnect.googleapis.com":
            return answer(200, self.gmail_owner)
        return self._gmail(request) if host == "gmail.googleapis.com" else self._graph(request)

    def _token(self, request: httpx.Request, kind: str) -> httpx.Response:
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        if form["client_id"] != f"{kind}-client" or form["client_secret"] != f"{kind}-secret":
            return answer(401, {"error": "invalid_client"})
        if form["grant_type"] == "authorization_code":
            query = self.codes.pop(form["code"], None)
            verified = query and b64(hashlib.sha256(form["code_verifier"].encode()).digest()) == query["code_challenge"]
            if not verified or form["redirect_uri"] != query["redirect_uri"]:
                return answer(400, {"error": "invalid_grant"})
        elif self.refresh_tokens.get(form["refresh_token"]) != kind:
            return answer(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
        self.serial += 1
        access = f"access-{kind}-{self.serial}"
        self.access_tokens[access] = kind
        body = {"access_token": access, "expires_in": 3600, "token_type": "Bearer", "scope": self.gmail_scopes if kind == "gmail" else self.graph_scopes}
        # Google gives a refresh token once; Microsoft replaces it every time.
        if self.give_refresh and (form["grant_type"] == "authorization_code" or kind == "outlook"):
            body["refresh_token"] = f"refresh-{kind}-{self.serial}"
            self.refresh_tokens[body["refresh_token"]] = kind
        return answer(200, body)

    def _gmail(self, request: httpx.Request) -> httpx.Response:
        path, query = request.url.path.removeprefix("/gmail/v1/users/me"), dict(request.url.params)
        if path == "/profile":
            return answer(200, {"historyId": str(self.history_id)})
        if path == "/history":
            start = int(query["startHistoryId"])
            if start < self.oldest_history:
                return error(404, "notFound")
            records = [item for item in self.history if item[0] > start]
            offset = int(query.get("pageToken", 0))
            page = records[offset:offset + self.page_size]
            body = {"historyId": str(self.history_id), "history": [{"id": str(number), "messagesAdded": [{"message": {"id": message_id, "labelIds": labels}}]} for number, message_id, labels in page]}
            if offset + self.page_size < len(records):
                body["nextPageToken"] = str(offset + self.page_size)
            return answer(200, body)
        if path == "/messages":
            assert query["q"].startswith("after:")
            ids = [message_id for _, message_id, labels in self.history if not {"SENT", "DRAFT", "SPAM", "TRASH"} & set(labels)]
            offset = int(query.get("pageToken", 0))
            body = {"messages": [{"id": item} for item in ids[offset:offset + self.page_size]]}
            if offset + self.page_size < len(ids):
                body["nextPageToken"] = str(offset + self.page_size)
            return answer(200, body)
        if "/attachments/" in path:
            message_id, _, attachment_id = path.removeprefix("/messages/").partition("/attachments/")
            data = self.files.get((message_id, attachment_id.removeprefix("aid-")))
            return answer(200, {"data": b64(data), "size": len(data)}) if data is not None else error(404, "notFound")
        if path.startswith("/messages/"):
            message = self.gmail.get(path.removeprefix("/messages/"))
            if not message:
                return error(404, "notFound")
            self.serial += 1
            copy = json.loads(json.dumps(message))
            stack = [copy.get("payload", {})]
            while stack:
                part = stack.pop()
                stack += part.get("parts", []) if isinstance(part.get("parts"), list) else []
                if isinstance(part.get("body"), dict) and "attachmentId" in part["body"]:
                    part["body"]["attachmentId"] = f"aid-{part.get('partId')}"
            return answer(200, copy)
        if path == "/watch" and request.method == "POST":
            assert json.loads(request.content) == {"topicName": "projects/p/topics/t"}
            self.watching = True
            return answer(200, {"historyId": str(self.history_id), "expiration": str(int((datetime.now(UTC) + timedelta(days=7)).timestamp() * 1000))})
        if path == "/stop" and request.method == "POST":
            self.watching = False
            return answer(204)
        raise AssertionError(f"unexpected {request.method} {request.url}")

    def _graph(self, request: httpx.Request) -> httpx.Response:
        path, query = request.url.path.removeprefix("/v1.0"), dict(request.url.params)
        base = "https://graph.microsoft.com/v1.0"
        if path == "/me":
            return answer(200, self.graph_owner)
        assert 'IdType="ImmutableId"' in request.headers["prefer"]
        if path == "/me/mailFolders/inbox/messages/delta":
            if "$deltatoken" in query:
                if self.delta_expired:
                    return answer(410, {"error": {"code": "syncStateNotFound"}})
                offset = int(query["$deltatoken"].split("+")[0])
            elif "$skiptoken" in query:
                offset = int(query["$skiptoken"])
            else:
                assert query["$filter"].startswith("receivedDateTime ge ") and query["changeType"] == "created"
                offset = 0
            page = self.graph_order[offset:offset + self.page_size]
            end = offset + len(page)
            body = {"value": [{"id": item} for item in page]}
            # %2B: the token must come back exactly as it was given.
            link = {"@odata.nextLink": f"{base}{path}?$skiptoken={end}"} if end < len(self.graph_order) else {"@odata.deltaLink": f"{base}{path}?$deltatoken={end}%2Bx"}
            return answer(200, {**body, **link})
        if path.startswith("/me/messages/"):
            message_id, _, rest = path.removeprefix("/me/messages/").partition("/")
            message = self.graph.get(message_id)
            if message is None:
                return answer(404, {"error": {"code": "ErrorItemNotFound"}})
            if rest.startswith("attachments/") and rest.endswith("/$value"):
                data = self.files.get((message_id, rest.split("/")[1]))
                return httpx.Response(200, content=data) if data is not None else answer(404, {"error": {"code": "ErrorItemNotFound"}})
            if rest == "attachments":
                return answer(200, {"value": message.get("attachments", [])})
            assert "outlook.allow-unsafe-html" in request.headers["prefer"]
            return answer(200, {key: value for key, value in message.items() if key != "attachments"})
        if path == "/subscriptions" and request.method == "POST":
            body = json.loads(request.content)
            assert body["notificationUrl"] == "https://mail.example/api/v1/webhooks/outlook" and body["changeType"] == "created"
            body["id"] = f"sub-{len(self.subscriptions) + 1}"
            self.subscriptions[body["id"]] = body
            return answer(201, body)
        if path.startswith("/subscriptions/"):
            subscription_id = path.removeprefix("/subscriptions/")
            if subscription_id not in self.subscriptions:
                return answer(404, {"error": {"code": "ResourceNotFound"}})
            if request.method == "DELETE":
                del self.subscriptions[subscription_id]
                return answer(204)
            self.subscriptions[subscription_id].update(json.loads(request.content))
            return answer(200, self.subscriptions[subscription_id])
        raise AssertionError(f"unexpected {request.method} {request.url}")


def gmail_message(message_id: str, **extra) -> dict:
    return {
        "id": message_id, "threadId": "t1", "internalDate": "1790000000000",
        "payload": {
            "mimeType": "multipart/mixed", "partId": "",
            "headers": [
                {"name": "From", "value": "Bank Support <Support@Bank.example>"}, {"name": "To", "value": "alice@gmail.example"}, {"name": "Reply-To", "value": "evil@other.example"},
                {"name": "Subject", "value": "Your statement"}, {"name": "Message-ID", "value": f"<{message_id}@bank.example>"},
                {"name": "Received", "value": "from a"}, {"name": "Received", "value": "from b"}, {"name": "Authentication-Results", "value": "mx.google.com; spf=pass"},
            ],
            "parts": [
                {"mimeType": "multipart/alternative", "partId": "0", "parts": [
                    {"mimeType": "text/plain", "partId": "0.0", "headers": [{"name": "Content-Type", "value": "text/plain; charset=utf-8"}], "body": {"data": b64("Hello plain")}},
                    {"mimeType": "text/html", "partId": "0.1", "headers": [{"name": "Content-Type", "value": 'text/html; charset="utf-8"'}], "body": {"data": b64("<p>Hello <a href='https://evil.example'>bank</a></p>")}},
                ]},
                {"mimeType": "application/pdf", "partId": "1", "filename": "invoice.pdf", "headers": [{"name": "Content-Disposition", "value": "attachment; filename=invoice.pdf"}], "body": {"attachmentId": "changes-every-time", "size": 1234}},
            ],
        }, **extra,
    }


def graph_message(message_id: str, **extra) -> dict:
    return {
        "id": message_id, "conversationId": "c1", "internetMessageId": f"<{message_id}@bank.example>",
        "from": {"emailAddress": {"name": "Bank Support", "address": "Support@Bank.example"}}, "sender": {"emailAddress": {"name": "x", "address": "x@y.example"}},
        "replyTo": [{"emailAddress": {"name": "", "address": "evil@other.example"}}], "toRecipients": [{"emailAddress": {"name": "Alice", "address": "alice@outlook.example"}}], "ccRecipients": [],
        "subject": "Your statement", "body": {"contentType": "html", "content": "<p>Hello</p><script>x()</script>"}, "receivedDateTime": "2026-11-29T10:00:00Z",
        "internetMessageHeaders": [{"name": "Received", "value": "from a"}, {"name": "Received", "value": "from b"}],
        "attachments": [{"@odata.type": "#microsoft.graph.fileAttachment", "id": "att-1", "name": "invoice.pdf", "contentType": "application/pdf", "size": 1234}], **extra,
    }
