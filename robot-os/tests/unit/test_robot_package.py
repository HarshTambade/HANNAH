"""Robot packages on the robot: signature, revocation list, integrity, install, and the dispatcher's package.* commands."""
import base64
import copy
import hashlib
import json
from pathlib import Path

import pytest

from hannah_robot_os.common import AuditLog
from hannah_robot_os.config import SafetyLimits
from hannah_robot_os.network.command_guard import CommandGuard, sign_command
from hannah_robot_os.network.dispatcher import RobotOSCommandDispatcher
from hannah_robot_os.safety.gateway import SafetyGateway
from hannah_robot_os.updates import ed25519
from hannah_robot_os.updates.package import PackageError, canonical
from hannah_robot_os.updates.robot_package import RobotPackageStore, package_hash, verify_robot_package
from hannah_robot_os.updates.state import UpdateState

SECRET = bytes(range(32))
PUBLIC = ed25519.public_key(SECRET)
KEY_ID = ed25519.key_id(PUBLIC)
FILE = b"lidar driver v1\n"
NOW = 1_000_000


def signed(**change):
    manifest = {
        "id": "org.example.lidar-driver", "name": "Lidar driver", "author": "Example Robotics", "version": "1.0.0", "kind": "driver",
        "files": [{"path": "driver/lidar.py", "sha256": hashlib.sha256(FILE).hexdigest(), "size": len(FILE)}],
        "permissions": ["read-sensors"], **change,
    }
    body = canonical(manifest).encode("utf-8")
    return {**manifest, "signature": {"algorithm": "ed25519", "keyId": KEY_ID, "value": base64.b64encode(ed25519.sign(SECRET, body)).decode()}}


def keys(revoked=False):
    return {KEY_ID: {"owner": "Example Robotics", "public": PUBLIC, "revoked": revoked}}


def revocations(*entries):
    return {"schema": "hannah-revocations/1", "version": len(entries), "entries": [{"kind": kind, "value": value, "reason": "test"} for kind, value in entries]}


def params(manifest, files=None, revs=None):
    files = {"driver/lidar.py": FILE} if files is None else files
    return {"manifest": manifest, "files": {path: base64.b64encode(data).decode() for path, data in files.items()}, "packageHash": package_hash(manifest), **({"revocations": revs} if revs else {})}


def test_a_signed_package_verifies_and_installs_files_without_running_them(tmp_path: Path):
    store = RobotPackageStore(root=tmp_path, trusted_keys=keys(), now=lambda: NOW)
    record = store.install(params(signed()))
    assert record["packageHash"] == package_hash(signed())
    assert (tmp_path / "installed" / "org.example.lidar-driver" / "1.0.0" / "driver" / "lidar.py").read_bytes() == FILE
    again = RobotPackageStore(root=tmp_path, trusted_keys=keys())
    assert [item["id"] for item in again.active()] == ["org.example.lidar-driver"]


def test_untrusted_tampered_or_incomplete_packages_are_refused(tmp_path: Path):
    store = RobotPackageStore(root=tmp_path, trusted_keys=keys())
    with pytest.raises(PackageError, match="doesn't trust"):
        RobotPackageStore(root=tmp_path / "x", trusted_keys={}).install(params(signed()))
    with pytest.raises(PackageError, match="revoked key"):
        RobotPackageStore(root=tmp_path / "y", trusted_keys=keys(revoked=True)).install(params(signed()))
    tampered = copy.deepcopy(signed())
    tampered["permissions"] = ["read-sensors", "filesystem"]
    with pytest.raises(PackageError, match="doesn't match"):
        store.install(params(tampered))
    with pytest.raises(PackageError, match="changed since"):
        store.install(params(signed(), {"driver/lidar.py": b"something else\n"}))
    with pytest.raises(PackageError, match="not listed"):
        store.install(params(signed(), {"driver/lidar.py": FILE, "extra.sh": b"rm -rf /"}))
    escaping = signed(files=[{"path": "../../etc/cron.d/x", "sha256": hashlib.sha256(FILE).hexdigest(), "size": len(FILE)}])
    with pytest.raises(PackageError, match="leaves the package"):
        store.install(params(escaping, {"../../etc/cron.d/x": FILE}))
    assert store.installed == {}


def test_a_revoked_key_or_package_hash_is_refused_at_install(tmp_path: Path):
    by_key = RobotPackageStore(root=tmp_path / "k", trusted_keys=keys())
    with pytest.raises(PackageError, match="publisher key .* is revoked"):
        by_key.install(params(signed(), revs=revocations(("key", KEY_ID))))
    by_hash = RobotPackageStore(root=tmp_path / "h", trusted_keys=keys())
    with pytest.raises(PackageError, match="package .* is revoked"):
        by_hash.install(params(signed(), revs=revocations(("package", package_hash(signed())))))
    # Another version of the same package isn't covered by that hash.
    assert by_hash.install(params(signed(version="1.0.1")))["version"] == "1.0.1"


def test_already_installed_revoked_packages_are_reported_and_an_older_list_is_refused(tmp_path: Path):
    store = RobotPackageStore(root=tmp_path, trusted_keys=keys())
    store.install(params(signed()))
    assert store.apply_revocations(revocations(("package", "0" * 64))) == []
    reported = store.apply_revocations(revocations(("package", "0" * 64), ("key", KEY_ID)))
    assert [item["packageId"] for item in reported] == ["org.example.lidar-driver"]
    assert store.active() == []
    with pytest.raises(PackageError, match="older revocation list"):
        store.apply_revocations(revocations())
    # The list survives a restart.
    assert RobotPackageStore(root=tmp_path, trusted_keys=keys()).revocations.version == 2
    with pytest.raises(PackageError, match="version doesn't match"):
        store.apply_revocations({"schema": "hannah-revocations/1", "version": 9, "entries": []})


def _dispatcher(tmp_path: Path, store):
    audit = AuditLog()
    return RobotOSCommandDispatcher(
        robot_id="rb_1", guard=CommandGuard(secret="s3cret", now=lambda: NOW), safety=SafetyGateway(audit=audit, limits=SafetyLimits()),
        update_state=UpdateState(), audit=audit, now=lambda: NOW, robot_packages=store,
    )


def _command(capability, body, nonce):
    command = {"id": f"c_{nonce}", "robotId": "rb_1", "capability": capability, "params": body, "issuedAt": NOW, "expiresAt": NOW + 60_000, "nonce": nonce}
    command["signature"] = sign_command("s3cret", command)
    return command


def test_the_dispatcher_installs_and_reports_revoked_packages_in_its_acks(tmp_path: Path):
    store = RobotPackageStore(root=tmp_path, trusted_keys=keys())
    dispatcher = _dispatcher(tmp_path, store)
    ack = dispatcher.handle(_command("package.install", params(signed()), "n1")).payload
    assert ack["ok"] is True, ack
    assert ack["package"]["id"] == "org.example.lidar-driver" and ack["revokedInstalled"] == []
    ack = dispatcher.handle(_command("package.revocations", {"revocations": revocations(("key", KEY_ID))}, "n2")).payload
    assert ack["ok"] is True and ack["revocationsVersion"] == 1
    assert [item["packageHash"] for item in ack["revokedInstalled"]] == [package_hash(signed())]
    refused = dispatcher.handle(_command("package.install", params(signed(version="2.0.0")), "n3")).payload
    assert refused["ok"] is False and "revoked" in refused["reason"]
    # A tampered command is refused by the guard before the store sees it.
    bad = _command("package.install", params(signed(version="3.0.0")), "n4")
    bad["params"]["manifest"]["version"] = "3.0.1"
    assert dispatcher.handle(bad).payload["reason"] != "applied"
    assert set(store.installed) == {"org.example.lidar-driver@1.0.0"}
    # Without a store, nothing is installed.
    assert _dispatcher(tmp_path, None).handle(_command("package.install", params(signed()), "n5")).payload["reason"] == "no package store on this robot"
    assert json.loads((tmp_path / "revocations.json").read_text())["version"] == 1


def test_verify_robot_package_needs_every_field():
    with pytest.raises(PackageError, match="no signature"):
        verify_robot_package({k: v for k, v in signed().items() if k != "signature"}, {}, keys(), store_list())


def store_list():
    from hannah_robot_os.updates.robot_package import RevocationList
    return RevocationList()
