"""Signed firmware and configuration updates for the robot's own devices.

A bundle ("hannah-device-update/1") is a JSON object signed with Ed25519, in
the same canonical form and with the same pinned trusted-keys file as the
software update packages (package.py):

    {
      "schema": "hannah-device-update/1",
      "id": "fw-left-drive-7",
      "kind": "firmware" | "config",
      "publisher": "Acme Robotics",          # must own the signing key
      "version": 7,                          # integer, only goes up per slot
      "versionLabel": "fw-3.2.0",            # optional, for people
      "target": {"hardwareId": "...", "component": "left-drive"},
      "rollback": true, "rollbackFrom": 8,   # only on a signed rollback
      "firmware": {"path": "image.bin", "size": 1234, "sha256": "..."},   # kind firmware
      "config": {"safety": {...}, "hardwareProfile": {...}},             # kind config
      "signature": {"algorithm": "ed25519", "keyId": "...", "value": "..."}
    }

A slot is what a version counts for: "firmware:<component>" or "config".

The hardware id a bundle must name:
  - firmware: the id this robot reports for that controller,
    facts["controllerHardwareIds"][component];
  - config: this robot's hardware identity, backup.hardware_identity(facts)
    (manufacturer, model, serial number, controller id, robot type).

Versions: a bundle must be newer than what is installed in its slot. An older
one is refused unless it is a signed rollback ("rollback": true) that names,
in "rollbackFrom", exactly the version installed now; so an old rollback
bundle can't be replayed later to pull the robot back again.

Steps, each audited ("device-update" events):
  stage     verify signature, publisher, target and version; copy and hash the
            firmware image into the staging area; validate the configuration.
  apply     only by a named operator, only while the robot is stopped (the
            `stopped` check: maintenance or safety stop mode, no fault, no
            motor enabled or turning). Everything is checked again, a backup
            is taken with backup.py, the change is made, then verified.
  revert    automatic when applying or verifying fails: the configuration
            files are restored from the backup (backup.restore checks their
            hashes and the hardware), the previous firmware image is flashed
            back and read back. If that is impossible too, `on_unrecoverable`
            is called (wire it to the safety gateway's fault, so the robot
            doesn't move on half-written firmware).

Firmware reaches the hardware only through a Flasher (flashers.py). The
default refuses with "no flasher configured".
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Callable

from ..common import AuditLog, now_ms
from ..config import RobotOSConfig, SafetyLimits
from ..profiles.schema import validate_hardware_profile
from . import backup as backups
from .flashers import FlashError, Flasher, NoFlasher
from .package import PackageError, verify_signature

SCHEMA = "hannah-device-update/1"
KINDS = ("firmware", "config")
STOPPED_MODES = ("maintenance", "safety_stop")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
MAX_IMAGE_BYTES = 64 * 1024 * 1024


class DeviceUpdateError(RuntimeError):
    pass


def robot_stopped(gateway: Any, motors: Any = None) -> Callable[[], str]:
    """The check `apply` runs: "" when the robot is stopped, else why it isn't."""

    def check() -> str:
        if gateway.fault:
            return f"fault active: {gateway.fault}"
        if gateway.operating_mode not in STOPPED_MODES:
            return f"the robot is in {gateway.operating_mode} mode; updates apply only in maintenance or safety stop"
        moving = motors.moving_controllers() if motors is not None else []
        if moving:
            return "motors not stopped: " + ", ".join(moving)
        return ""

    return check


def slot_of(bundle: dict) -> str:
    return "config" if bundle.get("kind") == "config" else f"firmware:{bundle.get('target', {}).get('component', '')}"


def _int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_safety(safety: Any) -> list[str]:
    """Every SafetyLimits field, each a finite positive number (estop_latched a boolean)."""
    if not isinstance(safety, dict):
        return ["safety must be an object"]
    names = {item.name for item in fields(SafetyLimits)}
    problems = [f"unknown safety setting {key!r}" for key in safety if key not in names]
    problems += [f"missing safety setting {name!r}" for name in sorted(names) if name not in safety]
    for key, value in safety.items():
        if key not in names:
            continue
        if key == "estop_latched":
            if value is not True:
                problems.append("estop_latched must stay true; an update never unlatches the emergency stop")
        elif key.endswith("_ms"):
            if not _int(value) or value <= 0:
                problems.append(f"{key} must be a positive whole number")
        elif not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
            problems.append(f"{key} must be a finite positive number")
    return problems


def validate_config_section(config: Any) -> list[str]:
    if not isinstance(config, dict) or not config:
        return ["a config bundle needs a config object"]
    unknown = [key for key in config if key not in ("safety", "hardwareProfile")]
    if unknown:
        return [f"unknown config section {key!r}" for key in unknown]
    problems = []
    if "safety" in config:
        problems += validate_safety(config["safety"])
    if "hardwareProfile" in config:
        profile = config["hardwareProfile"]
        problems += ["hardwareProfile must be an object"] if not isinstance(profile, dict) else [f"hardware profile: {item}" for item in validate_hardware_profile(profile)]
    return problems


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _json_object_file(path: Path) -> None:
    if not isinstance(json.loads(Path(path).read_text(encoding="utf-8")), dict):
        raise ValueError("not a JSON object")


@dataclass
class DeviceUpdater:
    audit: AuditLog
    trusted_keys: dict
    facts: Any                      # this robot's facts, or a function returning them
    state_dir: str | Path           # installed versions, staging area, firmware store
    stopped: Callable[[], str]      # robot_stopped(gateway, motors)
    flasher: Flasher = field(default_factory=NoFlasher)
    config_path: str | Path | None = None    # the Robot OS config file (its "safety" section)
    profile_path: str | Path | None = None   # the hardware profile file
    backup_root: str | Path | None = None
    # Run after a change is made; False or an exception means it failed and is reverted.
    post_check: Callable[[dict], bool] | None = None
    # Called when a failed firmware update could not be reverted.
    on_unrecoverable: Callable[[str], None] | None = None
    now: Callable[[], int] = now_ms

    def __post_init__(self) -> None:
        self.state_dir = Path(self.state_dir)
        self.backup_root = Path(self.backup_root) if self.backup_root else self.state_dir / "backups"

    # --- state -----------------------------------------------------------------
    def _facts(self) -> dict:
        return (self.facts() if callable(self.facts) else self.facts) or {}

    @property
    def _installed_path(self) -> Path:
        return self.state_dir / "installed.json"

    def installed(self) -> dict:
        try:
            data = json.loads(self._installed_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def installed_version(self, slot: str) -> int:
        record = self.installed().get(slot) or {}
        return int(record.get("version", 0)) if _int(record.get("version", 0)) else 0

    def _record_installed(self, bundle: dict) -> None:
        data = self.installed()
        data[slot_of(bundle)] = {"version": bundle["version"], "label": str(bundle.get("versionLabel", "")), "bundle": bundle["id"], "atMs": int(self.now())}
        _write_json(self._installed_path, data)

    def _staged_dir(self, bundle_id: str) -> Path:
        return self.state_dir / "staged" / bundle_id

    def _firmware_store(self, component: str) -> Path:
        return self.state_dir / "firmware" / component

    def _emit(self, event: str, severity: str = "info", **data: Any) -> None:
        self.audit.emit("device-update", event, severity=severity, **data)

    # --- checks ----------------------------------------------------------------
    def _check(self, bundle: Any) -> dict:
        """Signature, shape, target and version. Returns a summary; raises DeviceUpdateError."""
        if not isinstance(bundle, dict) or bundle.get("schema") != SCHEMA:
            raise DeviceUpdateError(f"not a {SCHEMA} bundle")
        for name in ("id", "kind", "publisher", "version", "target", "signature"):
            if name not in bundle:
                raise DeviceUpdateError(f"the bundle has no {name}")
        if not isinstance(bundle["id"], str) or not _NAME.match(bundle["id"]):
            raise DeviceUpdateError("bad bundle id")
        kind = bundle["kind"]
        if kind not in KINDS:
            raise DeviceUpdateError(f"unknown bundle kind {kind!r}")
        try:
            key = verify_signature(bundle, self.trusted_keys or {})
        except PackageError as error:
            raise DeviceUpdateError(str(error)) from None
        target = bundle["target"]
        if not isinstance(target, dict) or not isinstance(target.get("hardwareId"), str) or not target["hardwareId"]:
            raise DeviceUpdateError("the bundle names no target hardware id")
        facts = self._facts()
        if kind == "firmware":
            component = target.get("component")
            if not isinstance(component, str) or not _NAME.match(component):
                raise DeviceUpdateError("a firmware bundle must name the component it is for")
            reported = (facts.get("controllerHardwareIds") or {}).get(component)
            if not reported:
                raise DeviceUpdateError(f"this robot reports no hardware id for {component}")
            if str(reported) != target["hardwareId"]:
                raise DeviceUpdateError(f"made for hardware {target['hardwareId']}; {component} here is {reported}")
            image = bundle.get("firmware")
            if not isinstance(image, dict) or not isinstance(image.get("path"), str) or not _int(image.get("size")) or not re.match(r"^[0-9a-f]{64}$", str(image.get("sha256", ""))):
                raise DeviceUpdateError("a firmware bundle needs firmware.path, size and sha256")
            if image["size"] <= 0 or image["size"] > MAX_IMAGE_BYTES:
                raise DeviceUpdateError("firmware image size out of range")
            if "config" in bundle:
                raise DeviceUpdateError("a firmware bundle carries no configuration")
        else:
            if str(target["hardwareId"]) != backups.hardware_identity(facts):
                raise DeviceUpdateError("made for other hardware; this robot's hardware identity differs")
            problems = validate_config_section(bundle.get("config"))
            if problems:
                raise DeviceUpdateError("configuration doesn't validate: " + "; ".join(problems))
            if "safety" in bundle["config"] and not self.config_path:
                raise DeviceUpdateError("no config file is configured on this robot for safety settings")
            if "hardwareProfile" in bundle["config"] and not self.profile_path:
                raise DeviceUpdateError("no hardware profile file is configured on this robot")
            if "firmware" in bundle:
                raise DeviceUpdateError("a config bundle carries no firmware")
        version = bundle["version"]
        if not _int(version) or version <= 0:
            raise DeviceUpdateError("version must be a positive whole number")
        slot = slot_of(bundle)
        installed = self.installed_version(slot)
        rollback = bundle.get("rollback", False)
        if rollback not in (True, False):
            raise DeviceUpdateError("rollback must be true or false")
        if version == installed:
            raise DeviceUpdateError(f"version {version} is already installed in {slot}")
        if version < installed:
            if not rollback:
                raise DeviceUpdateError(f"rollback refused: {slot} has version {installed}; {version} is older and the bundle isn't a signed rollback")
            if bundle.get("rollbackFrom") != installed:
                raise DeviceUpdateError(f"this rollback was signed to go back from version {bundle.get('rollbackFrom')}; {slot} has version {installed}")
        elif rollback:
            raise DeviceUpdateError("a rollback bundle must go to an older version")
        return {"id": bundle["id"], "kind": kind, "slot": slot, "version": version, "installed": installed, "rollback": bool(rollback), "publisher": key["owner"]}

    # --- stage -----------------------------------------------------------------
    def stage(self, bundle: Any, payload_dir: str | Path | None = None) -> dict:
        bundle_id = bundle.get("id") if isinstance(bundle, dict) else None
        try:
            summary = self._check(bundle)
            folder = self._staged_dir(bundle["id"])
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir(parents=True)
            if summary["kind"] == "firmware":
                if payload_dir is None:
                    raise DeviceUpdateError("the firmware image wasn't supplied")
                relative = Path(bundle["firmware"]["path"])
                if relative.is_absolute() or ".." in relative.parts:
                    raise DeviceUpdateError("the firmware path leaves the bundle")
                source = Path(payload_dir) / relative
                if not source.is_file():
                    raise DeviceUpdateError("the firmware image is missing")
                staged = folder / "image.bin"
                shutil.copyfile(source, staged)
                self._check_image(bundle, staged)
            _write_json(folder / "bundle.json", bundle)
        except (DeviceUpdateError, OSError) as error:
            if bundle_id and isinstance(bundle_id, str) and _NAME.match(bundle_id):
                shutil.rmtree(self._staged_dir(bundle_id), ignore_errors=True)
            self._emit("stage_refused", "warning", bundle=bundle_id, reason=str(error))
            raise DeviceUpdateError(str(error)) from None
        self._emit("staged", **summary)
        return summary

    @staticmethod
    def _check_image(bundle: dict, image: Path) -> None:
        expected = bundle["firmware"]
        if image.stat().st_size != expected["size"]:
            raise DeviceUpdateError("firmware image size doesn't match the signed bundle")
        if _sha256(image) != expected["sha256"]:
            raise DeviceUpdateError("firmware image hash doesn't match the signed bundle")

    # --- apply -----------------------------------------------------------------
    def apply(self, bundle_id: str, operator: str) -> dict:
        def refuse(reason: str) -> DeviceUpdateError:
            self._emit("apply_refused", "warning", bundle=bundle_id, operator=operator, reason=reason)
            return DeviceUpdateError(reason)

        if not isinstance(operator, str) or not operator.strip():
            raise refuse("operator required")
        if not isinstance(bundle_id, str) or not _NAME.match(bundle_id):
            raise refuse("bad bundle id")
        folder = self._staged_dir(bundle_id)
        try:
            bundle = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise refuse("nothing staged with that id") from None
        not_stopped = self.stopped()
        if not_stopped:
            raise refuse(f"robot not stopped: {not_stopped}")
        try:
            # Everything again: keys, installed versions or the robot may have changed since staging.
            summary = self._check(bundle)
            if summary["kind"] == "firmware":
                self._check_image(bundle, folder / "image.bin")
        except (DeviceUpdateError, OSError) as error:
            raise refuse(str(error)) from None
        self._emit("validated", bundle=bundle_id, operator=operator, slot=summary["slot"], version=summary["version"])
        if summary["kind"] == "firmware":
            result = self._apply_firmware(bundle, folder / "image.bin", operator)
        else:
            result = self._apply_config(bundle, operator)
        if result["ok"]:
            self._record_installed(bundle)
            shutil.rmtree(folder, ignore_errors=True)
        return {**summary, **result}

    def _backup_id(self, bundle: dict) -> str:
        return f"{bundle['id']}-{int(self.now())}"

    def _post_ok(self, bundle: dict) -> tuple[bool, str]:
        if self.post_check is None:
            return True, ""
        try:
            return (True, "") if self.post_check(bundle) else (False, "post-update check failed")
        except Exception as error:  # noqa: BLE001 - a crashing check is a failed check
            return False, f"post-update check crashed ({type(error).__name__})"

    def _apply_config(self, bundle: dict, operator: str) -> dict:
        config = bundle["config"]
        targets = []
        if "safety" in config:
            targets.append(Path(self.config_path))
        if "hardwareProfile" in config:
            targets.append(Path(self.profile_path))
        facts = self._facts()
        backup_id = self._backup_id(bundle)
        try:
            taken = backups.take(self.backup_root, backup_id, targets, facts, now=self.now)
        except (backups.BackupError, OSError) as error:
            self._emit("apply_refused", "warning", bundle=bundle["id"], operator=operator, reason=f"backup failed: {error}")
            raise DeviceUpdateError(f"backup failed: {error}") from None
        backed_up = {entry["source"] for entry in taken["files"]}
        self._emit("backup_taken", bundle=bundle["id"], backup=backup_id, files=len(taken["files"]))
        created = [path for path in targets if str(path) not in backed_up]
        problem = ""
        try:
            if "safety" in config:
                path = Path(self.config_path)
                current = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
                if not isinstance(current, dict):
                    raise ValueError("the current config file isn't a JSON object")
                _write_json(path, {**current, "safety": dict(config["safety"])})
            if "hardwareProfile" in config:
                _write_json(Path(self.profile_path), config["hardwareProfile"])
            self._emit("applied", bundle=bundle["id"], operator=operator, slot="config", version=bundle["version"])
            # Verify: the files read back as written and still load.
            if "safety" in config and RobotOSConfig.load(self.config_path).safety.__dict__ != SafetyLimits(**config["safety"]).__dict__:
                problem = "the config file doesn't read back as written"
            if not problem and "hardwareProfile" in config:
                written = json.loads(Path(self.profile_path).read_text(encoding="utf-8"))
                if written != config["hardwareProfile"] or validate_hardware_profile(written):
                    problem = "the hardware profile doesn't read back as written"
            if not problem:
                ok, problem = self._post_ok(bundle)
        except (OSError, ValueError, TypeError) as error:
            problem = f"applying failed: {type(error).__name__}: {error}"
        if not problem:
            self._emit("verified", bundle=bundle["id"], operator=operator, slot="config", version=bundle["version"])
            return {"ok": True, "backup": backup_id}
        self._emit("verify_failed", "error", bundle=bundle["id"], operator=operator, reason=problem)
        try:
            backups.restore(self.backup_root, backup_id, facts, _json_object_file)
            for path in created:
                path.unlink(missing_ok=True)
            self._emit("reverted", "warning", bundle=bundle["id"], backup=backup_id)
            return {"ok": False, "reason": problem, "reverted": True, "backup": backup_id}
        except (backups.BackupError, OSError) as error:
            self._emit("revert_failed", "error", bundle=bundle["id"], backup=backup_id, reason=str(error))
            if self.on_unrecoverable is not None:
                self.on_unrecoverable(f"configuration update {bundle['id']} failed and could not be reverted")
            return {"ok": False, "reason": problem, "reverted": False, "revertError": str(error), "backup": backup_id}

    def _apply_firmware(self, bundle: dict, image: Path, operator: str) -> dict:
        component = bundle["target"]["component"]
        store = self._firmware_store(component)
        previous = store / "current.bin"
        facts = self._facts()
        backup_id = self._backup_id(bundle)
        has_previous = previous.is_file()
        if has_previous:
            try:
                backups.take(self.backup_root, backup_id, [previous], facts, now=self.now)
            except (backups.BackupError, OSError) as error:
                self._emit("apply_refused", "warning", bundle=bundle["id"], operator=operator, reason=f"backup failed: {error}")
                raise DeviceUpdateError(f"backup failed: {error}") from None
            self._emit("backup_taken", bundle=bundle["id"], backup=backup_id, component=component)
        else:
            self._emit("no_previous_image", "warning", bundle=bundle["id"], component=component, detail="no image of the installed firmware is stored; a failure can't be reverted")
        problem = ""
        try:
            self.flasher.flash(component, image)
            self._emit("applied", bundle=bundle["id"], operator=operator, slot=slot_of(bundle), version=bundle["version"], flasher=getattr(self.flasher, "name", "?"))
            if not self.flasher.verify(component, image):
                problem = "the controller's firmware doesn't read back as the signed image"
            if not problem:
                ok, problem = self._post_ok(bundle)
        except FlashError as error:
            problem = str(error)
        except Exception as error:  # noqa: BLE001 - any flasher failure is a failed update
            problem = f"flasher failed ({type(error).__name__})"
        if not problem:
            store.mkdir(parents=True, exist_ok=True)
            temporary = store / ".current.bin.tmp"
            shutil.copyfile(image, temporary)
            os.replace(temporary, previous)
            self._emit("verified", bundle=bundle["id"], operator=operator, slot=slot_of(bundle), version=bundle["version"])
            return {"ok": True, "backup": backup_id if has_previous else None}
        self._emit("verify_failed", "error", bundle=bundle["id"], operator=operator, reason=problem)
        if isinstance(self.flasher, NoFlasher):
            # Nothing was written: the controller still has what it had.
            return {"ok": False, "reason": problem, "reverted": False, "changed": False}
        revert_error = ""
        if not has_previous:
            revert_error = "no previous firmware image is stored"
        else:
            try:
                backups.restore(self.backup_root, backup_id, facts)
                self.flasher.flash(component, previous)
                if not self.flasher.verify(component, previous):
                    revert_error = "the previous firmware doesn't read back after reflashing"
            except (backups.BackupError, OSError, FlashError) as error:
                revert_error = str(error)
            except Exception as error:  # noqa: BLE001
                revert_error = f"flasher failed ({type(error).__name__})"
        if not revert_error:
            self._emit("reverted", "warning", bundle=bundle["id"], backup=backup_id, component=component)
            return {"ok": False, "reason": problem, "reverted": True, "backup": backup_id}
        self._emit("revert_failed", "error", bundle=bundle["id"], component=component, reason=revert_error)
        if self.on_unrecoverable is not None:
            self.on_unrecoverable(f"firmware update of {component} failed and could not be reverted")
        return {"ok": False, "reason": problem, "reverted": False, "revertError": revert_error}
