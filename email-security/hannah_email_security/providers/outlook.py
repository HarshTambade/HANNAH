"""Outlook through Microsoft Graph, with the Mail.Read permission. Watches the inbox."""
from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from ..domain.enums import Provider
from ..domain.messages import NormalizedEmail
from ..interfaces.ports import PushChannel, SyncPage
from .http import ProviderError, ProviderHttp, Rejected, Unauthorized
from .normalize import from_graph

BASE = "https://graph.microsoft.com/v1.0"
# Ids that stay the same when a message moves: quarantine moves messages.
_IDS = 'IdType="ImmutableId"'
_FIELDS = "id,conversationId,internetMessageId,from,sender,replyTo,toRecipients,ccRecipients,subject,body,receivedDateTime,internetMessageHeaders,hasAttachments"
PUSH_LIFETIME = timedelta(days=3)
MAX_BACKFILL = 5000


class OutlookClient:
    provider = Provider.OUTLOOK

    def __init__(self, http: ProviderHttp, token: Callable[[bool], str]):
        self._http, self._token = http, token

    def _call(self, method: str, url: str, *, prefer: str = _IDS, **options):
        headers = {"Prefer": prefer}
        try:
            return self._http.request(method, url, token=self._token(False), headers=headers, **options)
        except Unauthorized:
            return self._http.request(method, url, token=self._token(True), headers=headers, **options)

    def changes(self, cursor: str) -> Iterator[SyncPage]:
        yield from self._pages(json.loads(cursor)["delta"], None)

    def backfill(self, since: datetime) -> Iterator[SyncPage]:
        start = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        yield from self._pages(f"{BASE}/me/mailFolders/inbox/messages/delta", {"changeType": "created", "$select": "id", "$filter": f"receivedDateTime ge {start}"})

    def _pages(self, url: str, params: dict | None) -> Iterator[SyncPage]:
        seen, filtered = 0, params is not None
        while True:
            # The address Graph gives for the next page carries its own query; adding one would replace it.
            body = self._call("GET", url, **({"params": params} if params else {}))
            ids = tuple(item["id"] for item in body.get("value", []) if "@removed" not in item)
            seen += len(ids)
            following, delta = body.get("@odata.nextLink"), body.get("@odata.deltaLink")
            if delta:
                # Graph itself stops a filtered listing at 5,000 messages.
                yield SyncPage(ids, json.dumps({"delta": delta}), truncated=filtered and seen >= MAX_BACKFILL)
                return
            if not following:
                raise ProviderError("Graph gave no position to continue from.")
            yield SyncPage(ids, None)
            url, params = following, None

    def fetch(self, message_id: str) -> NormalizedEmail:
        url = f"{BASE}/me/messages/{quote(message_id, safe='')}"
        # Unchanged HTML: Graph otherwise removes what a security check has to see. It is only ever read, never shown.
        body = self._call("GET", url, prefer=f"{_IDS}, outlook.allow-unsafe-html", params={"$select": _FIELDS})
        if body.get("id") != message_id:
            raise Rejected("Graph answered with another message.")
        attachments, following, params = [], f"{url}/attachments", {"$select": "id,name,contentType,size"}
        while following and len(attachments) < 500:
            page = self._call("GET", following, **({"params": params} if params else {}))
            attachments += page.get("value", [])
            following, params = page.get("@odata.nextLink"), None
        return from_graph({**body, "attachments": attachments})

    def attachment(self, message_id: str, reference: str, limit: int) -> bytes:
        return self._call("GET", f"{BASE}/me/messages/{quote(message_id, safe='')}/attachments/{quote(reference, safe='')}/$value", raw=True, limit=limit)

    def open_push(self, *, url: str, client_state: str, **_options) -> PushChannel:
        body = self._call("POST", f"{BASE}/subscriptions", json_body={
            "changeType": "created", "resource": "me/mailFolders('inbox')/messages", "notificationUrl": url, "lifecycleNotificationUrl": url,
            "clientState": client_state, "expirationDateTime": self._expiry(),
        })
        return self._channel(body)

    def renew_push(self, channel_id: str, **_options) -> PushChannel:
        return self._channel(self._call("PATCH", f"{BASE}/subscriptions/{quote(channel_id, safe='')}", json_body={"expirationDateTime": self._expiry()}))

    def close_push(self, channel_id: str) -> None:
        self._call("DELETE", f"{BASE}/subscriptions/{quote(channel_id, safe='')}")

    @staticmethod
    def _expiry() -> str:
        return (datetime.now(UTC) + PUSH_LIFETIME).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def _channel(body: dict) -> PushChannel:
        return PushChannel(str(body["id"]), datetime.fromisoformat(body["expirationDateTime"]).astimezone(UTC))
