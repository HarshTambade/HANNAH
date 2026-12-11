"""Reputation services. Each gets an indicator (a hash, a host, an address, a link without its query) and nothing else.

A missing record is UNKNOWN, a failed lookup is ERROR: neither ever means clean.
"""
from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import quote

from ..domain.enums import IndicatorType, Reputation
from ..domain.messages import ReputationResult
from ..providers.http import NotFound, ProviderError, ProviderHttp

HOSTS = frozenset({"www.virustotal.com", "urlhaus-api.abuse.ch", "api.abuseipdb.com", "safebrowsing.googleapis.com"})


def result(source: str, value: str, reputation: Reputation, **detail: Any) -> ReputationResult:
    clean = {key: item for key, item in detail.items() if isinstance(item, (str, int, float, bool)) or item is None}
    return ReputationResult(source=source, indicator_value=value, reputation=reputation, looked_up_at=datetime.now(UTC), detail=clean)


def failed(source: str, value: str, error: ProviderError) -> ReputationResult:
    return ReputationResult(source=source, indicator_value=value, reputation=Reputation.ERROR, looked_up_at=datetime.now(UTC), error=str(error)[:200])


class VirusTotal:
    name = "virustotal"
    supports = frozenset({IndicatorType.URL, IndicatorType.URL_HOSTNAME, IndicatorType.SENDER_DOMAIN, IndicatorType.INFRASTRUCTURE_IP, IndicatorType.FILE_SHA256})
    _PATHS: ClassVar[dict[IndicatorType, str]] = {IndicatorType.URL_HOSTNAME: "domains", IndicatorType.SENDER_DOMAIN: "domains", IndicatorType.INFRASTRUCTURE_IP: "ip_addresses", IndicatorType.FILE_SHA256: "files"}

    def __init__(self, http: ProviderHttp, key: str):
        self._http, self._key = http, key

    def lookup(self, kind: IndicatorType, value: str) -> ReputationResult:
        # A link is looked up by its id; it is never submitted for scanning.
        item = base64.urlsafe_b64encode(value.encode()).decode().rstrip("=") if kind is IndicatorType.URL else value
        path = "urls" if kind is IndicatorType.URL else self._PATHS[kind]
        try:
            # Quoted: a host from an email can hold "/", "?" or "..", which must not change what is asked.
            body = self._http.request("GET", f"https://www.virustotal.com/api/v3/{path}/{quote(item, safe='')}", headers={"x-apikey": self._key})
        except NotFound:
            return result(self.name, value, Reputation.UNKNOWN, note="not in VirusTotal")
        stats = (body.get("data") or {}).get("attributes", {}).get("last_analysis_stats") or {}
        bad, doubtful, engines = int(stats.get("malicious", 0)), int(stats.get("suspicious", 0)), sum(int(count) for count in stats.values() if isinstance(count, int))
        reputation = Reputation.MALICIOUS if bad >= 3 else Reputation.SUSPICIOUS if bad or doubtful >= 2 else Reputation.CLEAN if engines else Reputation.UNKNOWN
        return result(self.name, value, reputation, malicious=bad, suspicious=doubtful, engines=engines)


class UrlHaus:
    name = "urlhaus"
    supports = frozenset({IndicatorType.URL, IndicatorType.URL_HOSTNAME, IndicatorType.FILE_SHA256})

    def __init__(self, http: ProviderHttp, key: str):
        self._http, self._key = http, key

    def lookup(self, kind: IndicatorType, value: str) -> ReputationResult:
        path, field = {IndicatorType.URL: ("url", "url"), IndicatorType.URL_HOSTNAME: ("host", "host"), IndicatorType.FILE_SHA256: ("payload", "sha256_hash")}[kind]
        body = self._http.request("POST", f"https://urlhaus-api.abuse.ch/v1/{path}/", form={field: value}, headers={"Auth-Key": self._key})
        status = body.get("query_status")
        if status in {"no_results", "invalid_url", "invalid_host"}:
            return result(self.name, value, Reputation.UNKNOWN, note="not listed by URLhaus")
        if status != "ok":
            raise ProviderError(f"URLhaus answered {str(status)[:40]}.")
        if kind is IndicatorType.URL_HOSTNAME:
            online = sum(1 for item in body.get("urls", []) if isinstance(item, dict) and item.get("url_status") == "online")
            listed = any(value not in {None, "not listed"} for value in (body.get("blacklists") or {}).values())
            return result(self.name, value, Reputation.MALICIOUS if online or listed else Reputation.SUSPICIOUS, malware_urls=int(body.get("url_count") or 0), online=online)
        return result(self.name, value, Reputation.MALICIOUS, threat=str(body.get("threat") or body.get("file_type") or "")[:60], status=str(body.get("url_status") or "")[:20])


class AbuseIpDb:
    """Mail servers are shared, so an address's reputation is a hint about the sender, never a verdict."""

    name = "abuseipdb"
    supports = frozenset({IndicatorType.INFRASTRUCTURE_IP})

    def __init__(self, http: ProviderHttp, key: str):
        self._http, self._key = http, key

    def lookup(self, kind: IndicatorType, value: str) -> ReputationResult:
        body = self._http.request("GET", "https://api.abuseipdb.com/api/v2/check", params={"ipAddress": value, "maxAgeInDays": 90}, headers={"Key": self._key})
        data = body.get("data") or {}
        score = int(data.get("abuseConfidenceScore") or 0)
        if data.get("isWhitelisted"):
            return result(self.name, value, Reputation.CLEAN, score=score, note="on AbuseIPDB's allow list")
        reputation = Reputation.SUSPICIOUS if score >= 50 else Reputation.CLEAN if int(data.get("totalReports") or 0) == 0 else Reputation.UNKNOWN
        return result(self.name, value, reputation, score=score, reports=int(data.get("totalReports") or 0), usage=str(data.get("usageType") or "")[:60])


class SafeBrowsing:
    name = "safebrowsing"
    supports = frozenset({IndicatorType.URL})

    def __init__(self, http: ProviderHttp, key: str):
        self._http, self._key = http, key

    def lookup(self, kind: IndicatorType, value: str) -> ReputationResult:
        body = self._http.request("POST", "https://safebrowsing.googleapis.com/v4/threatMatches:find", params={"key": self._key}, json_body={
            "client": {"clientId": "hannah-email-security", "clientVersion": "0.4"},
            "threatInfo": {"threatTypes": ["MALWARE", "SOCIAL_ENGINEERING", "UNWANTED_SOFTWARE", "POTENTIALLY_HARMFUL_APPLICATION"], "platformTypes": ["ANY_PLATFORM"], "threatEntryTypes": ["URL"], "threatEntries": [{"url": value}]},
        })
        matches = body.get("matches") or []
        # Safe Browsing lists only what is bad; no match isn't a statement that a link is good.
        return result(self.name, value, Reputation.MALICIOUS, threat=str(matches[0].get("threatType", ""))[:60]) if matches else result(self.name, value, Reputation.UNKNOWN, note="not listed by Safe Browsing")
