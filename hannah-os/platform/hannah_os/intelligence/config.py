"""The Intelligence Service's configuration: which model, and where data may go.

Read from the `intelligence` section of the system config (api.config_path(),
/etc/hannah/os.json) and then the user's ~/.config/hannah/os.json, which wins
key by key. Example:

    {"intelligence": {
        "privacy": "local",
        "local":   {"endpoint": "http://127.0.0.1:11434/v1", "model": "llama3.2:3b"},
        "private": {"endpoint": "https://hannah.home.example/v1", "token": {"keyring": "hannah-private"}, "model": "hannah-auto"},
        "cloud":   {"endpoint": "https://api.example.com/v1", "token": {"keyring": "cloud-model"}, "model": "some-model"},
        "timeout": 30,
        "retention": {"activity": 30}
    }}

Tokens
------
A token is {"keyring": "<label>"}: the secret stored in the OS keyring under
that label (`hannah-os secret set <label>`, vault.py), looked up when the
configuration is loaded. Nothing secret is in the file. When the keyring
can't give it (no secret stored, secret-tool missing, no Secret Service), the
endpoint isn't used and the reason is reported (endpoint() raises ConfigError,
memory sync refuses with it). A plain string still works for now, but every
load logs that it is deprecated and how to move it into the keyring.

Privacy modes
-------------
local    (default) only a model on this computer: an http endpoint on a
         loopback address, or unix:/path/to/socket. Anything else is refused.
private  a HANNAH server the user runs. Requests go to its OpenAI-compatible
         /v1/chat/completions as model "hannah-auto" with
         {"hannah": {"routing": {"mode": "private"}}}, which HANNAH's router
         never sends to a hosted provider.
cloud    a remote HANNAH or provider. The request text is redacted (usernames,
         hostname, home paths, IP and MAC addresses, serial numbers) and only
         the request and the action catalog are sent; never inspection results
         or memories.
hybrid   the local model first; the cloud one only for a request that contains
         no system data, and then redacted as in cloud.

Other sections
--------------
memory         where OS memory is kept: {"storage": "local" | "private" |
               "cloud" | "hybrid", "exportPath", "server": {"endpoint",
               "token"}, "autoSync"}. See memory_sync.py; separate from the
               model privacy mode, and local unless set.
notifications  desktop notifications when a plan needs approval or finishes
               (notify.py); true by default.
voice          offline speech: {"whisper": {"binary", "model", "language"},
               "piper": {"binary", "model"}}. See voice.py.
"""
from __future__ import annotations

import copy
import ipaddress
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from .. import api

MODES = ("local", "private", "cloud", "hybrid")
DEFAULTS: Dict[str, Any] = {
    "privacy": "local",
    "local": {"endpoint": None, "model": None},
    "private": {"endpoint": None, "token": None, "model": "hannah-auto"},
    "cloud": {"endpoint": None, "token": None, "model": None},
    "timeout": 30,
    "retention": {"activity": 30},
    "memoryContext": True,
    "memory": {"storage": "local", "exportPath": None, "server": {"endpoint": None, "token": None}, "autoSync": True},
    "notifications": True,
    "voice": {"whisper": {"binary": None, "model": None, "language": "auto"}, "piper": {"binary": None, "model": None}},
}
STORAGE_MODES = ("local", "private", "cloud", "hybrid")
log = logging.getLogger("hannah_os.intelligence.config")


class ConfigError(ValueError):
    pass


def resolve_token(value: Any, where: str, vault=None) -> Tuple[Optional[str], Optional[str]]:
    """(token, problem) for a configured token: a plain string, None, or {"keyring": "<label>"} looked up in the OS keyring."""
    if value is None or value == "":
        return None, None
    if isinstance(value, str):
        log.warning("%s is a plaintext token in a configuration file; this is deprecated. Store it in the OS keyring with "
                    "`hannah-os secret set <label>` and set the token to {\"keyring\": \"<label>\"}.", where)
        return value, None
    if not isinstance(value, dict) or set(value) != {"keyring"}:
        return None, f"{where} must be {{\"keyring\": \"<label>\"}} (or a plain string, deprecated)."
    from ..vault import KeyringUnavailable, Vault, VaultError
    label = value["keyring"]
    try:
        secret = (vault or Vault()).lookup(label)
    except KeyringUnavailable as error:
        return None, f"{where} is kept in the OS keyring as {label!r}, but {error}"
    except VaultError as error:
        return None, f"{where} ({label!r}) couldn't be read from the OS keyring: {error}"
    if secret is None:
        return None, (f"{where} is kept in the OS keyring as {label!r}, but nothing is stored under that label; "
                      f"run `hannah-os secret set {label}`.")
    return secret, None


def resolve_tokens(config: dict, vault=None) -> dict:
    """Replace each configured token with its secret (keyring or plain string), noting where it came from and any problem."""
    sections = [(config.get(role), f"intelligence.{role}.token") for role in ("private", "cloud")]
    memory = config.get("memory")
    if isinstance(memory, dict):
        sections.append((memory.get("server"), "intelligence.memory.server.token"))
    for section, where in sections:
        if not isinstance(section, dict):
            continue
        raw = section.get("token")
        section.pop("tokenProblem", None)
        if isinstance(raw, dict):
            section["tokenSource"] = f"keyring:{raw.get('keyring')}"
        elif isinstance(raw, str) and raw:
            section["tokenSource"] = "plaintext (deprecated)"
        token, problem = resolve_token(raw, where, vault)
        section["token"] = token
        if problem:
            section["tokenProblem"] = problem
            log.warning("%s", problem)
    return config


def user_config_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "hannah", "os.json")


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ConfigError(f"{path} couldn't be read: {error}")
    section = data.get("intelligence") if isinstance(data, dict) else None
    return section if isinstance(section, dict) else {}


def load(system_path: Optional[str] = None, user_path: Optional[str] = None, vault=None) -> dict:
    config = _merge(DEFAULTS, _load(system_path or api.config_path()))
    config = _merge(config, _load(user_path or user_config_path()))
    if config.get("privacy") not in MODES:
        raise ConfigError(f"intelligence.privacy must be one of {', '.join(MODES)}")
    if not isinstance(config.get("memory"), dict) or config["memory"].get("storage") not in STORAGE_MODES:
        raise ConfigError(f"intelligence.memory.storage must be one of {', '.join(STORAGE_MODES)}")
    return resolve_tokens(config, vault)


def is_local_endpoint(endpoint: str) -> bool:
    """True for unix:/path, or http(s) to a loopback address or the name localhost."""
    if not endpoint:
        return False
    if endpoint.startswith("unix:"):
        return True
    parsed = urllib.parse.urlsplit(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect. urllib would otherwise send the request again, Authorization header and all, to
    wherever the answer points: a key to another host, or a local-only request off this computer."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirect to another address refused ({msg})", headers, fp)


def open_url(request, timeout: float):
    """urllib.request.urlopen without following redirects (a 3xx is an HTTPError)."""
    return urllib.request.build_opener(_NoRedirects()).open(request, timeout=timeout)


@dataclass
class Endpoint:
    role: str                      # local | private | cloud
    endpoint: str
    model: str
    token: Optional[str] = None
    timeout: float = 30.0

    @property
    def leaves_machine(self) -> bool:
        return not is_local_endpoint(self.endpoint)

    @property
    def label(self) -> str:
        if self.endpoint.startswith("unix:"):
            return f"{self.model} (unix socket)"
        return f"{self.model} at {urllib.parse.urlsplit(self.endpoint).netloc}"


def endpoint(config: dict, role: str) -> Optional[Endpoint]:
    """The configured endpoint for a role, checked against the role's rules; None when it isn't configured."""
    section = config.get(role) or {}
    url, model = section.get("endpoint"), section.get("model")
    if not url:
        return None
    if role == "private" and not model:
        model = "hannah-auto"
    if not model:
        raise ConfigError(f"intelligence.{role}.model isn't set.")
    if role == "local" and not is_local_endpoint(url):
        raise ConfigError(f"Local mode only uses a model on this computer; {url} isn't a loopback address or a unix socket, so it won't be used.")
    if role != "local" and not url.startswith(("https://", "http://")):
        raise ConfigError(f"intelligence.{role}.endpoint must be an http(s) URL.")
    if section.get("tokenProblem"):
        raise ConfigError(f"The {role} model isn't used: {section['tokenProblem']}")
    token = section.get("token")
    if isinstance(token, dict):   # a config dict that didn't come through load(); resolve it now
        token, problem = resolve_token(token, f"intelligence.{role}.token")
        if problem:
            raise ConfigError(f"The {role} model isn't used: {problem}")
    return Endpoint(role, url.rstrip("/"), model, token, float(config.get("timeout") or 30))


def public_view(config: dict) -> dict:
    """The configuration without tokens, for hello and the CLI."""
    view = copy.deepcopy(config)
    for role in ("local", "private", "cloud"):
        if isinstance(view.get(role), dict) and view[role].get("token"):
            view[role]["token"] = "(set)"
    server = (view.get("memory") or {}).get("server") if isinstance(view.get("memory"), dict) else None
    if isinstance(server, dict) and server.get("token"):
        server["token"] = "(set)"
    return view
