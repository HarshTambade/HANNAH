"""Gmail through its official API, with the gmail.readonly permission."""
from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from urllib.parse import quote

from ..domain.enums import Provider
from ..domain.messages import NormalizedEmail
from ..interfaces.ports import PushChannel, SyncPage
from .http import CursorExpired, NotFound, ProviderError, ProviderHttp, Rejected, Unauthorized
from .normalize import from_gmail

BASE = "https://gmail.googleapis.com/gmail/v1/users/me"
# The person's own messages, and what Gmail already keeps away from them.
_SKIPPED = frozenset({"SENT", "DRAFT", "SPAM", "TRASH", "CHAT"})
MAX_BACKFILL = 5000


def _decode(data: str) -> bytes:
    import base64
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


class GmailClient:
    provider = Provider.GMAIL

    def __init__(self, http: ProviderHttp, token: Callable[[bool], str]):
        self._http, self._token = http, token

    def _call(self, method: str, path: str, **options):
        try:
            return self._http.request(method, BASE + path, token=self._token(False), **options)
        except Unauthorized:
            return self._http.request(method, BASE + path, token=self._token(True), **options)

    def changes(self, cursor: str) -> Iterator[SyncPage]:
        params = {"startHistoryId": json.loads(cursor)["history"], "historyTypes": "messageAdded", "maxResults": 500}
        while True:
            try:
                body = self._call("GET", "/history", params=params)
            except NotFound:
                raise CursorExpired("Gmail no longer keeps this history.") from None
            ids = [
                added["message"]["id"] for record in body.get("history", []) for added in record.get("messagesAdded", [])
                if not _SKIPPED.intersection(added["message"].get("labelIds", []))
            ]
            following = body.get("nextPageToken")
            yield SyncPage(tuple(dict.fromkeys(ids)), None if following else self._cursor(body.get("historyId")))
            if not following:
                return
            params["pageToken"] = following

    def backfill(self, since: datetime) -> Iterator[SyncPage]:
        # The history id first: whatever arrives during the listing is then seen twice, not missed.
        cursor = self._cursor(self._call("GET", "/profile").get("historyId"))
        params = {"q": f"after:{int(since.astimezone(UTC).timestamp())} -in:sent -in:drafts -in:chats", "maxResults": 500}
        seen = 0
        while True:
            body = self._call("GET", "/messages", params=params)
            ids = tuple(item["id"] for item in body.get("messages", []))
            seen += len(ids)
            following = body.get("nextPageToken")
            done = not following or seen >= MAX_BACKFILL
            yield SyncPage(ids, cursor if done else None, truncated=bool(following) and done)
            if done:
                return
            params["pageToken"] = following

    @staticmethod
    def _cursor(history_id) -> str:
        if not str(history_id or "").isdigit():
            raise ProviderError("Gmail gave no history position.")
        return json.dumps({"history": str(history_id)})

    def fetch(self, message_id: str) -> NormalizedEmail:
        body = self._call("GET", f"/messages/{quote(message_id, safe='')}", params={"format": "full"})
        if body.get("id") != message_id:
            raise Rejected("Gmail answered with another message.")
        return from_gmail(body)

    def attachment(self, message_id: str, reference: str, limit: int) -> bytes:
        """`reference` is the part number: Gmail's attachment ids change with every request, so a new one is asked for."""
        message = self._call("GET", f"/messages/{quote(message_id, safe='')}", params={"format": "full"})
        stack = [message.get("payload") or {}]
        while stack:
            part = stack.pop()
            stack += [child for child in part.get("parts") or [] if isinstance(child, dict)]
            if part.get("partId") == reference:
                body = part.get("body") or {}
                if body.get("data"):
                    return _decode(body["data"])
                if not body.get("attachmentId"):
                    break
                found = self._call("GET", f"/messages/{quote(message_id, safe='')}/attachments/{quote(body['attachmentId'], safe='')}", limit=limit * 2)
                return _decode(found.get("data", ""))
        raise NotFound("The attachment isn't in the message any more.")

    def open_push(self, *, topic: str, **_options) -> PushChannel:
        body = self._call("POST", "/watch", json_body={"topicName": topic})
        return PushChannel("watch", datetime.fromtimestamp(int(body["expiration"]) / 1000, UTC))

    def renew_push(self, channel_id: str, **options) -> PushChannel:
        return self.open_push(**options)

    def close_push(self, channel_id: str) -> None:
        self._call("POST", "/stop")
