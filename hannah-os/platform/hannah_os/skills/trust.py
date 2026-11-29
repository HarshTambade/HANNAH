"""Which publishers' keys a user trusts to sign skills.

A trust file is JSON, either a list or {"publishers": [...]}, of

    {"name": "Example Ltd", "publicKey": "-----BEGIN PUBLIC KEY-----\\n...", "revoked": false}

The key id is crypto.ed25519.key_id of the key (the first 16 hex digits of the
SHA-256 of its SPKI DER, as the HANNAH server computes it). Files read, in
order: /etc/hannah/trusted-publishers.d/*.json (the system's, set by an
administrator), then ~/.config/hannah/trusted-publishers.json (the user's).
A key revoked in any file stays revoked; a malformed entry is skipped and
reported, never trusted.
"""
from __future__ import annotations

import glob
import json
import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from ..crypto import ed25519
from . import config_home

SYSTEM_DIR = "/etc/hannah/trusted-publishers.d"


@dataclass
class Publisher:
    key_id: str
    name: str
    public: bytes
    revoked: bool
    source: str


def user_file(home: Optional[str] = None) -> str:
    return os.path.join(config_home(home), "hannah", "trusted-publishers.json")


def _entries(path: str) -> List[dict]:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if isinstance(data, dict):
        data = data.get("publishers", [])
    if not isinstance(data, list):
        raise ValueError("a trust file must be a list or {\"publishers\": [...]}")
    return data


def load(home: Optional[str] = None, system_dir: str = SYSTEM_DIR) -> Tuple[Dict[str, Publisher], List[str]]:
    """(key id -> Publisher, problems)."""
    keys: Dict[str, Publisher] = {}
    problems: List[str] = []
    paths = sorted(glob.glob(os.path.join(system_dir, "*.json"))) + [user_file(home)]
    for path in paths:
        if not os.path.exists(path):
            continue
        try:
            entries = _entries(path)
        except (OSError, ValueError) as error:
            problems.append(f"{path}: {error}")
            continue
        for index, item in enumerate(entries):
            try:
                if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
                    raise ValueError("needs a name")
                raw = ed25519.public_key_from_pem(item["publicKey"])
            except (KeyError, ValueError, TypeError) as error:
                problems.append(f"{path}[{index}]: {error}")
                continue
            key_id = ed25519.key_id(raw)
            revoked = bool(item.get("revoked", False))
            previous = keys.get(key_id)
            if previous is not None:
                revoked = revoked or previous.revoked
                if previous.name != item["name"]:
                    problems.append(f"{path}[{index}]: key {key_id} is already trusted as {previous.name!r}; kept that name")
                    keys[key_id] = Publisher(key_id, previous.name, raw, revoked, previous.source)
                    continue
            keys[key_id] = Publisher(key_id, item["name"].strip(), raw, revoked, path)
    return keys, problems
