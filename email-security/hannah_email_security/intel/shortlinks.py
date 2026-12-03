"""Where a short link goes, asked of the shortening service itself. The destination is never opened.

Only for the services in domains.SHORTENERS: a request to an unknown address could
confirm to a sender that the message was read, or set off a one-click action.
"""
from __future__ import annotations

import ipaddress
import socket

import httpx

from ..analysis import domains

MAX_HOPS = 4


def _public(host: str) -> bool:
    try:
        found = {item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        return False
    return bool(found) and all(ipaddress.ip_address(address.split("%")[0]).is_global for address in found)


class ShortLinks:
    def __init__(self, transport: httpx.BaseTransport | None = None, resolve_public=_public):
        # No cookies kept, no redirects followed by the client itself, no proxies from the environment.
        self._client = httpx.Client(timeout=httpx.Timeout(5, connect=3), follow_redirects=False, trust_env=False, transport=transport, headers={"User-Agent": "Mozilla/5.0 (link check)"})
        self._public = resolve_public

    def close(self) -> None:
        self._client.close()

    def expand(self, url: str) -> dict[str, object]:
        hops, current = [], url
        for _ in range(MAX_HOPS):
            target = httpx.URL(current)
            if target.scheme not in {"http", "https"} or domains.registrable(target.host) not in domains.SHORTENERS or target.port not in {None, 80, 443}:
                break
            if not self._public(target.host):
                return {"hops": hops, "final_host": None, "error": "The short link's service resolves to a private address."}
            try:
                # HEAD: the service answers with where it points, and no page is downloaded.
                response = self._client.head(target)
            except httpx.HTTPError as error:
                return {"hops": hops, "final_host": None, "error": f"The shortening service didn't answer ({type(error).__name__})."}
            location = response.headers.get("location")
            if response.status_code not in {301, 302, 303, 307, 308} or not location:
                return {"hops": hops, "final_host": None, "error": f"The shortening service answered {response.status_code} without a destination."}
            try:
                current = str(target.join(location))
            except httpx.InvalidURL:
                return {"hops": hops, "final_host": None, "error": "The destination isn't a valid address."}
            hops.append(httpx.URL(current).host)
        final = httpx.URL(current)
        return {"hops": hops, "final_host": final.host if hops else None, "final_url": current if hops else None}
