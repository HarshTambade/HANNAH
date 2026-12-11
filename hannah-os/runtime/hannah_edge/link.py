"""The hub's link to HANNAH: HTTPS requests the hub opens, each one signed. Nothing connects in."""
from __future__ import annotations

import ipaddress
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import PROTOCOL, __version__
from .protocol import sign_request

SYNC_PATH = "/api/hubs/device/sync"
ENROLL_PATH = "/api/hubs/enroll"


class LinkError(Exception):
    def __init__(self, message: str, status: int = 0, reason: str = ""):
        super().__init__(message)
        self.status = status
        self.reason = reason


def check_server_url(url: str, allow_insecure: bool = False) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LinkError("The server address must start with https://")
    if parsed.scheme == "http":
        try:
            loopback = parsed.hostname == "localhost" or ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            loopback = False
        if not loopback and not allow_insecure:
            raise LinkError("Refusing an unencrypted link to another computer. Use https://, or --allow-insecure on a closed development network.")
    return url.rstrip("/")


MAX_ANSWER = 8 * 1024 * 1024


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """The link never follows a redirect: urllib would send the signed headers on to wherever it points,
    https:// to http:// included."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "The server redirected the hub; redirects aren't followed.", headers, fp)


def _post(url: str, body: str, headers: dict, timeout: float) -> dict:
    request = urllib.request.Request(url, data=body.encode("utf-8"), method="POST", headers={"Content-Type": "application/json", "User-Agent": f"hannah-hub/{__version__} ({PROTOCOL})", **headers})
    try:
        with urllib.request.build_opener(_NoRedirects()).open(request, timeout=timeout) as response:
            raw = response.read(MAX_ANSWER + 1)
            if len(raw) > MAX_ANSWER:
                raise LinkError("The server's answer was larger than the hub accepts.")
            answer = json.loads(raw.decode("utf-8") or "{}")
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read(65536).decode("utf-8") or "{}")
        except (ValueError, OSError, AttributeError):
            detail = {}
        finally:
            error.close()
        if not isinstance(detail, dict):
            detail = {}
        raise LinkError(detail.get("error") or f"The server answered {error.code}.", error.code, detail.get("reason", "")) from None
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise LinkError(f"The server can't be reached ({type(error).__name__}).") from None
    if not isinstance(answer, dict):
        raise LinkError("The server's answer wasn't a JSON object.")
    return answer


def enroll(server: str, code: str, descriptor: dict, timeout: float = 10.0) -> dict:
    return _post(server + ENROLL_PATH, json.dumps({"code": code, "descriptor": descriptor}), {}, timeout)


class Link:
    def __init__(self, server: str, hub_id: str, secret: str, timeout: float = 6.0):
        self.server, self.hub_id, self._secret, self.timeout = server, hub_id, secret, timeout
        self._counter = int(time.time() * 1000)

    def sync(self, body: dict) -> dict:
        text = json.dumps(body, separators=(",", ":"))
        self._counter = max(self._counter + 1, int(time.time() * 1000))
        now = int(time.time() * 1000)
        headers = {
            "X-Hannah-Hub": self.hub_id, "X-Hannah-Time": str(now), "X-Hannah-Counter": str(self._counter),
            "X-Hannah-Signature": sign_request(self._secret, self.hub_id, now, self._counter, "POST", SYNC_PATH, text),
        }
        return _post(self.server + SYNC_PATH, text, headers, self.timeout)
