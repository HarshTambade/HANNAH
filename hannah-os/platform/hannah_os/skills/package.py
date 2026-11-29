"""Reading, checking, installing and removing .hskill packages (format: skills/__init__.py).

Nothing in an archive is trusted until the signature is. The order is:

1. the file is a regular file no larger than 50 MB;
2. every tar header is read and checked before any byte is written: only
   regular files and directories, only skill.json, signature.json and
   payload/..., no absolute paths, no "..", no duplicates, no more than 2000
   members, declared sizes adding up to no more than 50 MB;
3. skill.json is checked against the schema and the vocabulary, and the
   signature against the user's and system's trusted keys;
4. only then is the payload written, into a fresh staging folder, with
   O_EXCL and O_NOFOLLOW, hashing as it goes; every hash and the exact set
   of files must match skill.json;
5. the staging folder is renamed into place. A failure at any step leaves
   nothing behind.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
from typing import Dict, List, Optional, Tuple

from ..crypto import canonical, ed25519
from ..schema import obj, validate
from . import (ACTION_ID, DEVICE_BUSES, MAX_FILES, MAX_PACKAGE_BYTES, SCHEMA, SIMPLE_PERMISSIONS, SKILL_ID, VERSION,
               skills_root, trust, workspaces_root)

FILE_PATH = r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}(/[A-Za-z0-9_][A-Za-z0-9._-]{0,127}){0,15}"
MAX_META_BYTES = 1024 * 1024

MANIFEST_SCHEMA = obj({
    "schema": {"type": "string", "const": SCHEMA},
    "id": {"type": "string", "pattern": SKILL_ID, "maxLength": 128},
    "name": {"type": "string", "minLength": 1, "maxLength": 80},
    "version": {"type": "string", "pattern": VERSION},
    "publisher": {"type": "string", "minLength": 1, "maxLength": 120},
    "publisherKeyId": {"type": "string", "pattern": "[0-9a-f]{16}"},
    "description": {"type": "string", "maxLength": 2000},
    "entry": {"type": "string", "pattern": FILE_PATH},
    "permissions": {"type": "array", "maxItems": 32, "items": {"type": "string", "maxLength": 2000}},
    "files": {"type": "object", "additionalProperties": {"type": "string", "pattern": "[0-9a-f]{64}"}},
}, ("schema", "id", "name", "version", "publisher", "publisherKeyId", "entry", "permissions", "files"))


class SkillError(ValueError):
    def __init__(self, message: str, reason: str = "invalid"):
        super().__init__(message)
        self.reason = reason


def parse_permissions(permissions: List[str]) -> Dict[str, object]:
    """{"network": bool, "read_home": bool, "write_workspace": bool, "devices": [...], "actions": [...]}"""
    granted = {"network": False, "read_home": False, "write_workspace": False, "devices": [], "actions": []}
    for item in permissions:
        if item in SIMPLE_PERMISSIONS:
            granted[item.replace("-", "_")] = True
        elif item.startswith("devices:") and item[8:] in DEVICE_BUSES:
            if item[8:] not in granted["devices"]:
                granted["devices"].append(item[8:])
        elif item.startswith("actions:"):
            ids = [part.strip() for part in item[8:].split(",") if part.strip()]
            if not ids or any(not re.fullmatch(ACTION_ID, part) for part in ids):
                raise SkillError(f"Permission {item!r} must list action ids, like actions:system.summary,apps.list.")
            granted["actions"] += [part for part in ids if part not in granted["actions"]]
        else:
            raise SkillError(f"Unknown permission {item!r}.")
    return granted


def check_manifest(manifest: object) -> dict:
    errors = validate(MANIFEST_SCHEMA, manifest, "skill.json")
    if errors:
        raise SkillError("; ".join(errors[:5]))
    assert isinstance(manifest, dict)
    files = manifest["files"]
    if not files or len(files) > MAX_FILES:
        raise SkillError(f"A skill has between 1 and {MAX_FILES} files.")
    for path in files:
        if not re.fullmatch(FILE_PATH, path) or any(part in (".", "..") for part in path.split("/")):
            raise SkillError(f"File path {path!r} isn't allowed.")
    if manifest["entry"] not in files:
        raise SkillError("The entry point isn't one of the skill's files.")
    parse_permissions(manifest["permissions"])
    return manifest


def signed_bytes(manifest: dict) -> bytes:
    return canonical(manifest).encode("utf-8")


def sign(manifest: dict, secret: bytes) -> dict:
    """signature.json for a manifest (publisher tools and tests)."""
    public = ed25519.public_key(secret)
    return {"algorithm": "ed25519", "keyId": ed25519.key_id(public),
            "signature": base64.b64encode(ed25519.sign(secret, signed_bytes(manifest))).decode("ascii")}


def check_signature(manifest: dict, signature: object, publishers: Dict[str, trust.Publisher]) -> trust.Publisher:
    if not isinstance(signature, dict) or signature.get("algorithm") != "ed25519" or not isinstance(signature.get("signature"), str):
        raise SkillError("The package isn't signed with Ed25519.", "unsigned")
    key_id = signature.get("keyId")
    if key_id != manifest["publisherKeyId"]:
        raise SkillError("The signature's key isn't the one skill.json names.", "bad-signature")
    publisher = publishers.get(key_id)
    if publisher is None:
        raise SkillError(f"Key {key_id} ({manifest['publisher']}) isn't one you trust. Add it to ~/.config/hannah/trusted-publishers.json first.", "untrusted")
    if publisher.revoked:
        raise SkillError(f"Key {key_id} ({publisher.name}) has been revoked.", "revoked")
    if publisher.name != manifest["publisher"]:
        raise SkillError(f"skill.json says the publisher is {manifest['publisher']!r}, but key {key_id} belongs to {publisher.name!r}.", "bad-signature")
    try:
        raw = base64.b64decode(signature["signature"], validate=True)
    except (ValueError, TypeError):
        raise SkillError("The signature isn't base64.", "bad-signature") from None
    if not ed25519.verify(publisher.public, signed_bytes(manifest), raw):
        raise SkillError("The signature doesn't match skill.json.", "bad-signature")
    return publisher


def _member_name(member: tarfile.TarInfo) -> str:
    name = member.name
    while name.startswith("./"):
        name = name[2:]
    name = name.rstrip("/") if member.isdir() else name
    if not name or "\0" in name or "\\" in name or name.startswith("/"):
        raise SkillError(f"Archive member {member.name!r} has a path that isn't allowed.", "unsafe-archive")
    if any(part in ("", ".", "..") for part in name.split("/")):
        raise SkillError(f"Archive member {member.name!r} leaves the package folder.", "unsafe-archive")
    return name


def scan(path: str) -> Tuple[dict, dict, Dict[str, tarfile.TarInfo]]:
    """Check the archive's headers and read its metadata. Returns (manifest, signature, payload members)."""
    try:
        info = os.lstat(path)
    except OSError as error:
        raise SkillError(f"Can't read {path}: {error.strerror}.", "unreadable") from None
    if not os.path.isfile(path) or os.path.islink(path):
        raise SkillError("A skill package must be a regular file.", "unsafe-archive")
    if info.st_size > MAX_PACKAGE_BYTES:
        raise SkillError("The package is larger than 50 MB.", "too-large")
    meta: Dict[str, bytes] = {}
    payload: Dict[str, tarfile.TarInfo] = {}
    seen = set()
    total = 0
    try:
        with tarfile.open(path, "r:*") as archive:
            count = 0
            while True:
                member = archive.next()
                if member is None:
                    break
                count += 1
                if count > MAX_FILES + 64:
                    raise SkillError("The package has too many files.", "too-large")
                name = _member_name(member)
                if not (member.isreg() or member.isdir()):
                    kind = "link" if (member.issym() or member.islnk()) else "device or special file"
                    raise SkillError(f"Archive member {name!r} is a {kind}; only regular files are allowed.", "unsafe-archive")
                if name in seen:
                    raise SkillError(f"Archive member {name!r} appears twice.", "unsafe-archive")
                seen.add(name)
                total += member.size
                if total > MAX_PACKAGE_BYTES:
                    raise SkillError("The package unpacks to more than 50 MB.", "too-large")
                if member.isdir():
                    if name != "payload" and not name.startswith("payload/"):
                        raise SkillError(f"Unexpected folder {name!r} in the package.", "unsafe-archive")
                    continue
                if name in ("skill.json", "signature.json"):
                    if member.size > MAX_META_BYTES:
                        raise SkillError(f"{name} is too large.", "too-large")
                    handle = archive.extractfile(member)
                    meta[name] = handle.read() if handle else b""
                elif name.startswith("payload/"):
                    payload[name[len("payload/"):]] = member
                else:
                    raise SkillError(f"Unexpected file {name!r} in the package.", "unsafe-archive")
    except (tarfile.TarError, EOFError, OSError) as error:
        raise SkillError(f"The package isn't a readable tar archive ({error}).", "unreadable") from None
    for name in ("skill.json", "signature.json"):
        if name not in meta:
            raise SkillError(f"The package has no {name}.", "invalid")
    try:
        manifest = json.loads(meta["skill.json"].decode("utf-8"))
        signature = json.loads(meta["signature.json"].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise SkillError("skill.json or signature.json isn't JSON.", "invalid") from None
    check_manifest(manifest)
    if set(payload) != set(manifest["files"]):
        extra = sorted(set(payload) - set(manifest["files"]))
        missing = sorted(set(manifest["files"]) - set(payload))
        raise SkillError(f"The package's files don't match skill.json (extra: {extra[:5]}, missing: {missing[:5]}).", "tampered")
    return manifest, signature, payload


def _write_payload(path: str, payload: Dict[str, tarfile.TarInfo], manifest: dict, staging: str) -> None:
    files_dir = os.path.join(staging, "payload")
    os.mkdir(files_dir, 0o755)
    with tarfile.open(path, "r:*") as archive:
        for member in archive:
            name = _member_name(member)
            if not member.isreg() or not name.startswith("payload/"):
                continue
            relative = name[len("payload/"):]
            if relative not in payload or payload[relative].size != member.size:
                raise SkillError("The archive changed while it was being installed.", "tampered")
            parent = files_dir
            for part in relative.split("/")[:-1]:
                parent = os.path.join(parent, part)
                try:
                    os.mkdir(parent, 0o755)
                except FileExistsError:
                    if os.path.islink(parent) or not os.path.isdir(parent):
                        raise SkillError("The package's folders collide with a file.", "unsafe-archive") from None
            target = os.path.join(files_dir, relative)
            executable = relative == manifest["entry"] and not relative.endswith(".py")
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755 if executable else 0o644)
            digest = hashlib.sha256()
            source = archive.extractfile(member)
            try:
                while True:
                    chunk = source.read(65536) if source else b""
                    if not chunk:
                        break
                    digest.update(chunk)
                    os.write(fd, chunk)
            finally:
                os.close(fd)
            if digest.hexdigest() != manifest["files"][relative]:
                raise SkillError(f"{relative} doesn't match its SHA-256 in skill.json.", "tampered")


def install(path: str, home: Optional[str] = None, system_trust_dir: str = trust.SYSTEM_DIR) -> dict:
    manifest, signature, payload = scan(path)
    publishers, _problems = trust.load(home, system_trust_dir)
    publisher = check_signature(manifest, signature, publishers)
    root = skills_root(home)
    os.makedirs(root, mode=0o700, exist_ok=True)
    skill_dir = os.path.join(root, manifest["id"])
    final = os.path.join(skill_dir, manifest["version"])
    if os.path.lexists(final):
        raise SkillError(f"{manifest['id']} {manifest['version']} is already installed.", "exists")
    os.makedirs(skill_dir, mode=0o755, exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".staging-", dir=skill_dir)
    try:
        os.chmod(staging, 0o755)
        _write_payload(path, payload, manifest, staging)
        for name, value in (("skill.json", manifest), ("signature.json", signature)):
            fd = os.open(os.path.join(staging, name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            try:
                os.write(fd, json.dumps(value, indent=2, sort_keys=True).encode("utf-8"))
            finally:
                os.close(fd)
        os.rename(staging, final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    os.makedirs(os.path.join(workspaces_root(home), manifest["id"]), mode=0o700, exist_ok=True)
    return {"id": manifest["id"], "version": manifest["version"], "name": manifest["name"], "path": final,
            "publisher": publisher.name, "keyId": publisher.key_id, "permissions": manifest["permissions"]}


def _versions(skill_dir: str) -> List[str]:
    try:
        return sorted((item for item in os.listdir(skill_dir) if re.fullmatch(VERSION, item)), key=_version_key)
    except OSError:
        return []


def _version_key(version: str) -> tuple:
    core = version.split("+", 1)[0]
    main, _, pre = core.partition("-")
    return tuple(int(part) for part in main.split(".")) + ((1,) if not pre else (0, pre))


def load_installed(skill_id: str, version: Optional[str] = None, home: Optional[str] = None,
                   system_trust_dir: str = trust.SYSTEM_DIR, check_files: bool = True) -> Tuple[dict, str]:
    """An installed skill, re-checked: the signature against today's trust, and every file's hash."""
    if not re.fullmatch(SKILL_ID, skill_id or "") or (version is not None and not re.fullmatch(VERSION, version)):
        raise SkillError("Not a valid skill id or version.")
    skill_dir = os.path.join(skills_root(home), skill_id)
    versions = _versions(skill_dir)
    if not versions or (version and version not in versions):
        raise SkillError(f"{skill_id} {version or ''} isn't installed.".replace("  ", " "), "not-installed")
    folder = os.path.join(skill_dir, version or versions[-1])
    with open(os.path.join(folder, "skill.json"), encoding="utf-8") as handle:
        manifest = check_manifest(json.load(handle))
    with open(os.path.join(folder, "signature.json"), encoding="utf-8") as handle:
        signature = json.load(handle)
    publishers, _ = trust.load(home, system_trust_dir)
    check_signature(manifest, signature, publishers)
    if check_files:
        for relative, expected in manifest["files"].items():
            target = os.path.join(folder, "payload", relative)
            if os.path.islink(target) or not os.path.isfile(target):
                raise SkillError(f"{relative} is missing or was replaced.", "tampered")
            digest = hashlib.sha256()
            with open(target, "rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                raise SkillError(f"{relative} was changed after it was installed.", "tampered")
    return manifest, folder


def installed(home: Optional[str] = None, system_trust_dir: str = trust.SYSTEM_DIR) -> List[dict]:
    root = skills_root(home)
    out = []
    try:
        ids = sorted(os.listdir(root))
    except OSError:
        return out
    for skill_id in ids:
        if not re.fullmatch(SKILL_ID, skill_id):
            continue
        for version in _versions(os.path.join(root, skill_id)):
            row = {"id": skill_id, "version": version, "ok": True, "problem": None}
            try:
                manifest, folder = load_installed(skill_id, version, home, system_trust_dir)
                row.update(name=manifest["name"], publisher=manifest["publisher"], permissions=manifest["permissions"],
                           description=manifest.get("description", ""), path=folder)
            except (SkillError, OSError, ValueError) as error:
                row.update(ok=False, problem=str(error))
            out.append(row)
    return out


def remove(skill_id: str, version: Optional[str] = None, home: Optional[str] = None, purge: bool = False) -> dict:
    if not re.fullmatch(SKILL_ID, skill_id or "") or (version is not None and not re.fullmatch(VERSION, version)):
        raise SkillError("Not a valid skill id or version.")
    root = os.path.realpath(skills_root(home))
    skill_dir = os.path.join(root, skill_id)
    versions = _versions(skill_dir)
    targets = [version] if version else versions
    if not versions or (version and version not in versions):
        raise SkillError(f"{skill_id} isn't installed.", "not-installed")
    for item in targets:
        folder = os.path.join(skill_dir, item)
        if os.path.islink(folder) or os.path.dirname(os.path.realpath(folder)) != os.path.realpath(skill_dir):
            raise SkillError("The skill's folder isn't where it should be; not removing it.", "unsafe")
        shutil.rmtree(folder)
    left = _versions(skill_dir)
    if not left:
        shutil.rmtree(skill_dir, ignore_errors=True)
        if purge:
            shutil.rmtree(os.path.join(workspaces_root(home), skill_id), ignore_errors=True)
    return {"id": skill_id, "removed": targets, "remaining": left}


def build_package(manifest: dict, files: Dict[str, bytes], secret: bytes, gzip: bool = False,
                  extra_members: Optional[List[tarfile.TarInfo]] = None, signature: Optional[dict] = None) -> bytes:
    """Make a .hskill (publisher tools and tests). `files` are payload bytes by path; their hashes go into the manifest."""
    manifest = dict(manifest)
    manifest["files"] = {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}
    signature = signature or sign(manifest, secret)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz" if gzip else "w", format=tarfile.PAX_FORMAT) as archive:
        def add(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
        add("skill.json", json.dumps(manifest).encode())
        add("signature.json", json.dumps(signature).encode())
        for path, data in files.items():
            add("payload/" + path, data)
        for member in extra_members or []:
            archive.addfile(member, io.BytesIO(b"\0" * member.size) if member.isreg() else None)
    return buffer.getvalue()
