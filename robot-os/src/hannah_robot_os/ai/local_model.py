"""An optional local model that picks one intent from the robot's allowlist.

It talks to an OpenAI-compatible chat completions endpoint on this machine
only (localhost, 127.0.0.1 or ::1; anything else is refused when it is
configured). It is shown the allowlisted intent ids and asked for one of them,
or "none". Its answer is used only when it is exactly one of those ids; it can
never add parameters, speeds or commands, because the proposal is built from
the robot's own mission list (interpreter.py), not from the model's words.
Redirects are not followed, so the request can't be sent off the machine.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class LocalModelError(ValueError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _post(url: str, body: dict, timeout: float) -> dict:
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    with opener.open(request, timeout=timeout) as response:
        return json.loads(response.read(65536).decode("utf-8"))


class LocalModelChooser:
    def __init__(self, base_url: str, model: str, timeout_s: float = 3.0, post: Callable[[str, dict, float], dict] | None = None) -> None:
        parsed = urlparse(str(base_url))
        if parsed.scheme not in ("http", "https") or (parsed.hostname or "") not in LOCAL_HOSTS or parsed.username or parsed.password:
            raise LocalModelError("the local model endpoint must be http(s) on localhost, 127.0.0.1 or ::1")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = str(model)
        self.timeout_s = float(timeout_s)
        self._post = post or _post

    def choose(self, request: str, allowed: dict[str, str]) -> str | None:
        listing = "\n".join(f"- {intent}: {description}" for intent, description in sorted(allowed.items()))
        body = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": 32,
            "messages": [
                {"role": "system", "content": "You map a robot operator's request to exactly one intent id from this list, or the word none. "
                                              "Answer with the id only. Never invent ids, speeds or commands.\n" + listing},
                {"role": "user", "content": request},
            ],
        }
        try:
            reply = self._post(self.url, body, self.timeout_s)
            text = str(reply["choices"][0]["message"]["content"]).strip().strip("`\"' .").strip()
        except (OSError, urllib.error.URLError, ValueError, KeyError, IndexError, TypeError):
            return None
        return text if text in allowed else None
