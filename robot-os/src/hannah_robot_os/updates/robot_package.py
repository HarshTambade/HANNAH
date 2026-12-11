"""Robot packages installed on this robot, and the revocation list.

A robot package is the one HANNAH's server checks for review
(server/robotics/packages.js, manifest `hannah-robot-package.json`). The
server sends it as a signed `package.install` command
(server/robotics/robot_package_install.js); the command's signature is
checked by the CommandGuard before anything here runs. Then, on the robot,
without taking the server's word:

- the Ed25519 signature over the canonical manifest, with a publisher key
  pinned in this robot's own trusted-keys file, not revoked there;
- the revocation list: the publisher key id, or the package hash (SHA-256 of
  the canonical manifest without its signature) must not be on it;
- every file: listed, the size and SHA-256 the manifest states, a relative
  path that stays inside the package folder, nothing extra.

Installing stores the verified files under `root/<id>/<version>/` and records
it. Nothing is executed: running package code needs a sandbox that isn't
built.

The revocation list ("hannah-revocations/1") only grows; a list with a lower
version than the one held is refused, so an old list can't be replayed to
un-revoke something. After a list is applied, the installed packages it
revokes are reported (and kept off: `active()` no longer lists them).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from . import ed25519
from .package import PackageError, canonical

REVOCATIONS_SCHEMA = "hannah-revocations/1"
# The id and version become folder names under the store, so they are held to
# what the server's review accepts (server/robotics/packages.js ID and SEMVER):
# a signed manifest naming "../.." must not write outside the store.
PACKAGE_ID = re.compile(r"^[a-z0-9]+(\.[a-z0-9-]+)+$")
PACKAGE_VERSION = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$")


def package_hash(manifest: dict) -> str:
    """The package's id on the revocation list (as packageHashOf in the server)."""
    body = canonical({key: value for key, value in manifest.items() if key != "signature"})
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(value), encoding="utf-8")
    os.replace(temporary, path)


def _safe_path(text: str) -> PurePosixPath:
    path = PurePosixPath(str(text))
    if not str(text) or path.is_absolute() or ".." in path.parts or "\\" in str(text):
        raise PackageError(f"a file path leaves the package: {str(text)[:80]}")
    return path


@dataclass
class RevocationList:
    version: int = 0
    keys: set = field(default_factory=set)
    packages: set = field(default_factory=set)
    reasons: dict = field(default_factory=dict)

    @classmethod
    def from_document(cls, doc: Any) -> "RevocationList":
        if not isinstance(doc, dict) or doc.get("schema") != REVOCATIONS_SCHEMA:
            raise PackageError(f"not a {REVOCATIONS_SCHEMA} list")
        version = doc.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version < 0:
            raise PackageError("the revocation list has no version")
        entries = doc.get("entries") or []
        if not isinstance(entries, list) or len(entries) != version:
            raise PackageError("the revocation list's version doesn't match its entries")
        out = cls(version=version)
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("kind") not in ("key", "package") or not isinstance(entry.get("value"), str):
                raise PackageError("a revocation entry is malformed")
            value = entry["value"].lower()
            (out.keys if entry["kind"] == "key" else out.packages).add(value)
            out.reasons[(entry["kind"], value)] = str(entry.get("reason", ""))[:200]
        return out

    def to_document(self) -> dict:
        entries = [{"kind": kind, "value": value, "reason": reason} for (kind, value), reason in sorted(self.reasons.items())]
        return {"schema": REVOCATIONS_SCHEMA, "version": self.version, "entries": entries}

    def revoked(self, key_id: str, digest: str) -> str | None:
        if str(key_id).lower() in self.keys:
            return f"publisher key {key_id} is revoked ({self.reasons.get(('key', str(key_id).lower()), '')})"
        if str(digest).lower() in self.packages:
            return f"package {digest[:12]}… is revoked ({self.reasons.get(('package', str(digest).lower()), '')})"
        return None


def verify_robot_package(manifest: Any, files: dict[str, bytes], trusted_keys: dict[str, dict], revocations: RevocationList) -> dict:
    """Everything the robot checks before installing. Raises PackageError with the first reason it refuses."""
    if not isinstance(manifest, dict):
        raise PackageError("the manifest isn't an object")
    for name in ("id", "version", "kind", "files", "signature"):
        if name not in manifest:
            raise PackageError(f"the manifest has no {name}")
    if not isinstance(manifest["id"], str) or not PACKAGE_ID.fullmatch(manifest["id"]):
        raise PackageError("the package id must be a reverse-domain name such as org.example.lidar-driver")
    if not isinstance(manifest["version"], str) or not PACKAGE_VERSION.fullmatch(manifest["version"]):
        raise PackageError("the package version must be an exact version such as 1.2.0")
    signature = manifest.get("signature")
    if not isinstance(signature, dict) or signature.get("algorithm") != "ed25519":
        raise PackageError("the manifest isn't signed with Ed25519")
    key_id = str(signature.get("keyId", ""))
    digest = package_hash(manifest)
    why = revocations.revoked(key_id, digest)
    if why:
        raise PackageError(f"revoked: {why}")
    key = trusted_keys.get(key_id)
    if key is None:
        raise PackageError("signed with a key this robot doesn't trust")
    if key.get("revoked"):
        raise PackageError("signed with a revoked key")
    try:
        value = base64.b64decode(str(signature.get("value", "")), validate=True)
    except (binascii.Error, ValueError):
        raise PackageError("the signature isn't base64") from None
    body = canonical({k: v for k, v in manifest.items() if k != "signature"}).encode("utf-8")
    if not ed25519.verify(key["public"], body, value):
        raise PackageError("the signature doesn't match the manifest")
    listed = {}
    for item in manifest.get("files") or []:
        if not isinstance(item, dict):
            raise PackageError("a file entry is malformed")
        listed[str(_safe_path(item.get("path", "")))] = item
    if not listed:
        raise PackageError("the manifest lists no files")
    for path, item in listed.items():
        data = files.get(path)
        if data is None:
            raise PackageError(f"listed but missing: {path}")
        if len(data) != int(item.get("size", -1)) or hashlib.sha256(data).hexdigest() != str(item.get("sha256", "")).lower():
            raise PackageError(f"changed since it was signed: {path}")
    for path in files:
        if str(_safe_path(path)) not in listed:
            raise PackageError(f"not listed in the manifest: {path}")
    return {"id": str(manifest["id"]), "version": str(manifest["version"]), "kind": str(manifest["kind"]), "keyId": key_id, "packageHash": digest, "publisher": key.get("owner")}


@dataclass
class RobotPackageStore:
    """Installed robot packages and the revocation list, kept in `root` across restarts."""

    root: Any
    trusted_keys: dict = field(default_factory=dict)
    now: Any = None
    revocations: RevocationList = field(default_factory=RevocationList)
    installed: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        try:
            self.revocations = RevocationList.from_document(json.loads((self.root / "revocations.json").read_text(encoding="utf-8")))
        except (OSError, ValueError, PackageError):
            self.revocations = RevocationList()
        try:
            saved = json.loads((self.root / "installed.json").read_text(encoding="utf-8"))
            self.installed = {str(key): value for key, value in saved.items() if isinstance(value, dict)}
        except (OSError, ValueError, AttributeError):
            self.installed = {}

    def apply_revocations(self, doc: Any) -> list[dict]:
        """Take a newer list (an older one is refused). Returns the installed packages it revokes."""
        incoming = RevocationList.from_document(doc)
        if incoming.version < self.revocations.version:
            raise PackageError(f"an older revocation list (version {incoming.version}; this robot has {self.revocations.version})")
        self.revocations = incoming
        _write_json(self.root / "revocations.json", incoming.to_document())
        return self.revoked_installed()

    def revoked_installed(self) -> list[dict]:
        out = []
        for item in self.installed.values():
            why = self.revocations.revoked(item["keyId"], item["packageHash"])
            if why:
                out.append({"packageId": item["id"], "version": item["version"], "packageHash": item["packageHash"], "keyId": item["keyId"], "reason": why})
        return sorted(out, key=lambda item: (item["packageId"], item["version"]))

    def active(self) -> list[dict]:
        revoked = {item["packageHash"] for item in self.revoked_installed()}
        return [item for item in self.installed.values() if item["packageHash"] not in revoked]

    def install(self, params: dict) -> dict:
        """Verify and store a package from a `package.install` command's params."""
        if params.get("revocations") is not None:
            try:
                self.apply_revocations(params["revocations"])
            except PackageError as error:
                if "older revocation list" not in str(error):
                    raise
        raw = params.get("files")
        if not isinstance(raw, dict):
            raise PackageError("the command carries no files")
        files = {}
        for path, text in raw.items():
            try:
                files[str(path)] = base64.b64decode(str(text), validate=True)
            except (binascii.Error, ValueError):
                raise PackageError(f"{str(path)[:80]} isn't base64") from None
        verified = verify_robot_package(params.get("manifest"), files, self.trusted_keys, self.revocations)
        if params.get("packageHash") and params["packageHash"] != verified["packageHash"]:
            raise PackageError("the package hash doesn't match the manifest")
        folder = self.root / "installed" / verified["id"] / verified["version"]
        for path, data in files.items():
            target = folder / _safe_path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        record = {**verified, "installedAt": self.now() if callable(self.now) else None}
        self.installed[f"{verified['id']}@{verified['version']}"] = record
        _write_json(self.root / "installed.json", self.installed)
        return record
