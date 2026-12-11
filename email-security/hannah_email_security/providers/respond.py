"""Changing a mailbox: quarantine, restore, flag, move to the bin, filters. Never a permanent delete.

Each change records exactly what it changed, so that it can be undone exactly.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from urllib.parse import quote

from ..domain.enums import Provider
from .http import NotFound, ProviderError, ProviderHttp, Unauthorized

QUARANTINE_NAME = "HANNAH Quarantine"
FLAG_NAME = "HANNAH Suspicious"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
GRAPH = "https://graph.microsoft.com/v1.0/me"
_IDS = 'IdType="ImmutableId"'


class _Client:
    def __init__(self, http: ProviderHttp, token: Callable[[bool], str]):
        self._http, self._token = http, token

    def _call(self, method: str, url: str, **options):
        headers = options.pop("headers", {})
        try:
            return self._http.request(method, url, token=self._token(False), headers=headers, **options)
        except Unauthorized:
            return self._http.request(method, url, token=self._token(True), headers=headers, **options)


class GmailResponder(_Client):
    provider = Provider.GMAIL

    def _label(self, name: str) -> str:
        labels = self._call("GET", f"{GMAIL}/labels").get("labels", [])
        found = next((item["id"] for item in labels if item.get("name") == name), None)
        if found:
            return found
        return self._call("POST", f"{GMAIL}/labels", json_body={"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"})["id"]

    def _labels_of(self, message_id: str) -> list[str]:
        return self._call("GET", f"{GMAIL}/messages/{quote(message_id, safe='')}", params={"format": "minimal"}).get("labelIds", [])

    def _modify(self, message_id: str, add: list[str], remove: list[str]) -> None:
        if add or remove:
            self._call("POST", f"{GMAIL}/messages/{quote(message_id, safe='')}/modify", json_body={"addLabelIds": add, "removeLabelIds": remove})

    def prepare(self, message_id: str) -> str:
        """What quarantine will change, worked out before anything is changed, so it is saved first."""
        label = self._label(QUARANTINE_NAME)
        # Only what the message has is taken away, and given back on release.
        removed = [item for item in self._labels_of(message_id) if item in {"INBOX", "UNREAD", "IMPORTANT", "STARRED"}]
        return json.dumps({"label": label, "removed": removed})

    def apply(self, message_id: str, reference: str) -> None:
        details = json.loads(reference)
        self._modify(message_id, [details["label"]], details["removed"])

    def is_quarantined(self, message_id: str, reference: str) -> bool:
        # One reading: two could each see a different moment of the message.
        labels = self._labels_of(message_id)
        return json.loads(reference)["label"] in labels and "INBOX" not in labels

    def restore(self, message_id: str, reference: str) -> None:
        details = json.loads(reference)
        self._modify(message_id, details["removed"], [details["label"]])

    def is_restored(self, message_id: str, reference: str) -> bool:
        labels = self._labels_of(message_id)
        details = json.loads(reference)
        return details["label"] not in labels and all(item in labels for item in details["removed"] if item == "INBOX")

    def flag(self, message_id: str) -> str:
        label = self._label(FLAG_NAME)
        self._modify(message_id, [label], [])
        return json.dumps({"label": label})

    def unflag(self, message_id: str, reference: str) -> None:
        self._modify(message_id, [], [json.loads(reference)["label"]])

    def to_bin(self, message_id: str) -> None:
        # Gmail keeps the bin for 30 days.
        self._call("POST", f"{GMAIL}/messages/{quote(message_id, safe='')}/trash")

    def add_filter(self, criterion: str) -> str:
        label = self._label(QUARANTINE_NAME)
        return self._call("POST", f"{GMAIL}/settings/filters", json_body={"criteria": {"from": criterion}, "action": {"addLabelIds": [label], "removeLabelIds": ["INBOX"]}})["id"]

    def remove_filter(self, filter_id: str) -> None:
        try:
            self._call("DELETE", f"{GMAIL}/settings/filters/{quote(filter_id, safe='')}")
        except NotFound:
            pass  # removed by the person in Gmail already


class OutlookResponder(_Client):
    provider = Provider.OUTLOOK

    def _call(self, method: str, url: str, **options):
        return super()._call(method, url, headers={"Prefer": _IDS}, **options)

    def _folder(self) -> str:
        # The name is fixed, so it can't change the query.
        found = self._call("GET", f"{GRAPH}/mailFolders", params={"$filter": f"displayName eq '{QUARANTINE_NAME}'", "$select": "id"}).get("value", [])
        if found:
            return found[0]["id"]
        return self._call("POST", f"{GRAPH}/mailFolders", json_body={"displayName": QUARANTINE_NAME})["id"]

    def _state(self, message_id: str) -> dict:
        return self._call("GET", f"{GRAPH}/messages/{quote(message_id, safe='')}", params={"$select": "parentFolderId,categories"})

    def prepare(self, message_id: str) -> str:
        """What quarantine will change, worked out before anything is changed, so it is saved first."""
        return json.dumps({"folder": self._folder(), "from": self._state(message_id)["parentFolderId"]})

    def apply(self, message_id: str, reference: str) -> None:
        details = json.loads(reference)
        if self._state(message_id)["parentFolderId"] != details["folder"]:
            # Immutable ids: the message keeps its id when it moves.
            self._call("POST", f"{GRAPH}/messages/{quote(message_id, safe='')}/move", json_body={"destinationId": details["folder"]})

    def is_quarantined(self, message_id: str, reference: str) -> bool:
        return self._state(message_id)["parentFolderId"] == json.loads(reference)["folder"]

    def restore(self, message_id: str, reference: str) -> None:
        details = json.loads(reference)
        target = details["from"] if details["from"] != details["folder"] else "inbox"
        try:
            self._call("POST", f"{GRAPH}/messages/{quote(message_id, safe='')}/move", json_body={"destinationId": target})
        except NotFound:
            # The folder it came from is gone.
            self._call("POST", f"{GRAPH}/messages/{quote(message_id, safe='')}/move", json_body={"destinationId": "inbox"})

    def is_restored(self, message_id: str, reference: str) -> bool:
        return self._state(message_id)["parentFolderId"] != json.loads(reference)["folder"]

    def flag(self, message_id: str) -> str:
        categories = self._state(message_id).get("categories", [])
        if FLAG_NAME not in categories:
            self._call("PATCH", f"{GRAPH}/messages/{quote(message_id, safe='')}", json_body={"categories": [*categories, FLAG_NAME]})
        return json.dumps({"category": FLAG_NAME})

    def unflag(self, message_id: str, reference: str) -> None:
        categories = self._state(message_id).get("categories", [])
        self._call("PATCH", f"{GRAPH}/messages/{quote(message_id, safe='')}", json_body={"categories": [item for item in categories if item != FLAG_NAME]})

    def to_bin(self, message_id: str) -> None:
        # Deleted Items, from where the person can still recover it.
        self._call("POST", f"{GRAPH}/messages/{quote(message_id, safe='')}/move", json_body={"destinationId": "deleteditems"})

    def add_filter(self, criterion: str) -> str:
        condition = {"senderContains": [criterion]} if criterion.startswith("@") else {"fromAddresses": [{"emailAddress": {"address": criterion}}]}
        return self._call("POST", f"{GRAPH}/mailFolders/inbox/messageRules", json_body={
            "displayName": f"HANNAH: {criterion}"[:250], "sequence": 1, "isEnabled": True, "conditions": condition, "actions": {"moveToFolder": self._folder(), "stopProcessingRules": True},
        })["id"]

    def remove_filter(self, filter_id: str) -> None:
        try:
            self._call("DELETE", f"{GRAPH}/mailFolders/inbox/messageRules/{quote(filter_id, safe='')}")
        except NotFound:
            pass


def responder(http: ProviderHttp, provider: Provider, token: Callable[[bool], str]) -> GmailResponder | OutlookResponder:
    return (GmailResponder if provider is Provider.GMAIL else OutlookResponder)(http, token)


__all__ = ["FLAG_NAME", "QUARANTINE_NAME", "GmailResponder", "OutlookResponder", "ProviderError", "responder"]
