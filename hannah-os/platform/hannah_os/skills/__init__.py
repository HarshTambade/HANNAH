"""HANNAH skills: signed packages a user installs for themselves and runs in a sandbox.

Package (.hskill): a tar archive, plain or gzip-compressed, holding exactly

    skill.json        the manifest (below)
    signature.json    {"algorithm": "ed25519", "keyId": "<16 hex>", "signature": "<base64>"}
    payload/...       the skill's files, and nothing else

skill.json:

    {
      "schema": "hannah-skill/1",
      "id": "com.example.weather",          reverse-DNS, lower case, 3+ parts
      "name": "Weather",
      "version": "1.2.0",                   semantic version
      "publisher": "Example Ltd",           must equal the trusted key's owner
      "publisherKeyId": "0123456789abcdef", crypto.ed25519.key_id of the signing key
      "description": "...",
      "entry": "main.py",                   a file in "files": run with python3 if it ends in .py, else executed
      "permissions": ["network", "read-home", "write-workspace", "devices:usb", "actions:system.summary,apps.list"],
      "files": {"main.py": "<sha256 hex>", ...}   every payload file, by its path below payload/
      "requires": {                         optional
        "hannah-os": ">=0.1.0",
        "skills": [{"id": "com.example.geo", "version": "^2.0.0"}]
      }
    }

requires: a version is ">=1.2.0" (that or newer; also what a bare "1.2.0"
means), "=1.2.0" (exactly) or "^1.2.0" (the same major version, that or newer).
install and update refuse a skill whose requirements aren't installed, with a
message naming what's missing.

Updates (package.update): a newer version, signed by the same publisher key,
of a skill that is installed. A downgrade is refused; if anything fails the
installed version is kept; on success the older versions are removed.

Assignments (assign.py): which agents and workflows may use a skill, per user.

The signature is Ed25519 over the canonical JSON (crypto.canonical) of the
whole of skill.json. Because "files" carries the SHA-256 of every file, the
signature covers each file's content, and the archive must hold exactly those
files.

Trust: a key is trusted when it is listed, not revoked, in
~/.config/hannah/trusted-publishers.json or /etc/hannah/trusted-publishers.d/*.json
(trust.py). A revocation in either place wins.

Install location: ~/.local/share/hannah/skills/<id>/<version>/, with the
skill's workspace at ~/.local/share/hannah/skill-workspaces/<id>/.

Permissions (a fixed vocabulary):

    network           the sandbox shares the host's network (otherwise it has none)
    read-home         the user's home, read-only (minus ~/.ssh, ~/.gnupg, keyrings and HANNAH's own config)
    write-workspace   the skill's workspace is writable (otherwise read-only)
    devices:<bus>     device nodes of one bus: usb, serial, i2c, spi, gpio, camera, audio
    actions:<ids>     broker actions the skill may ask for, comma-separated; enforced by proxy.py
"""
from __future__ import annotations

import os

SCHEMA = "hannah-skill/1"
MAX_PACKAGE_BYTES = 50 * 1024 * 1024
MAX_FILES = 2000
SKILL_ID = r"[a-z][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*){2,}"
VERSION = r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})(-[0-9A-Za-z.-]{1,40})?(\+[0-9A-Za-z.-]{1,40})?"
ACTION_ID = r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+"
DEVICE_BUSES = ("usb", "serial", "i2c", "spi", "gpio", "camera", "audio")
SIMPLE_PERMISSIONS = ("network", "read-home", "write-workspace")


def data_home(home: str | None = None) -> str:
    if home:
        return os.path.join(home, ".local", "share")
    return os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")


def config_home(home: str | None = None) -> str:
    if home:
        return os.path.join(home, ".config")
    return os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")


def skills_root(home: str | None = None) -> str:
    return os.path.join(data_home(home), "hannah", "skills")


def workspaces_root(home: str | None = None) -> str:
    return os.path.join(data_home(home), "hannah", "skill-workspaces")
