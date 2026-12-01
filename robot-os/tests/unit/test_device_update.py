"""Signed firmware and configuration bundles: verify, stage, apply with a backup, verify, revert.

Firmware goes to a FakeFlasher (memory in a dict) or to dfu-util through a
fake runner that records argv. Nothing here touches hardware.
"""
import base64
import copy
import hashlib
import json
from pathlib import Path

import pytest

from hannah_robot_os.common import AuditLog, SafetyState
from hannah_robot_os.config import RobotOSConfig, SafetyLimits
from hannah_robot_os.motors.manager import MotorControllerManager
from hannah_robot_os.motors.sim import SimMotorController
from hannah_robot_os.network.command_guard import CommandGuard, sign_command
from hannah_robot_os.network.dispatcher import RobotOSCommandDispatcher
from hannah_robot_os.safety.gateway import SafetyGateway
from hannah_robot_os.updates import backup, ed25519
from hannah_robot_os.updates.device_update import SCHEMA, DeviceUpdateError, DeviceUpdater, robot_stopped
from hannah_robot_os.updates.flashers import DfuTarget, DfuUtilFlasher, FakeFlasher, FlashError
from hannah_robot_os.updates.package import canonical, load_trusted_keys
from hannah_robot_os.updates.state import UpdateState

SECRET = bytes(range(32))
OTHER_SECRET = bytes(range(1, 33))
OWNER = "Acme Robotics"
FACTS = {"manufacturer": "Acme", "model": "Rover 2", "robotType": "differential-drive", "serialNumber": "AC-0042",
         "controllerHardwareId": "stm32-0042", "controllerHardwareIds": {"left-drive": "stm32-0042"}}
SAFETY = {"max_linear_speed_mps": 0.4, "max_angular_speed_rps": 1.2, "max_acceleration_mps2": 0.6, "command_ttl_ms": 400, "watchdog_timeout_ms": 400, "estop_latched": True}
PROFILE = {"id": "rover2", "name": "Rover 2", "status": "experimental", "type": "mobile_robot",
           "controllers": [{"controller_id": "c1", "kind": "motor_controller", "driver": "sim", "interface": "sim", "transport": {"kind": "sim", "timeout_ms": 500, "retries": 1}}],
           "sensors": [], "limits": {"max_linear_speed_mps": 0.5, "max_angular_speed_rps": 1.0, "max_acceleration_mps2": 0.8},
           "safety": {"command_ttl_ms": 500, "watchdog_timeout_ms": 300}}


def pem(public: bytes) -> str:
    body = base64.b64encode(ed25519.SPKI_PREFIX + public).decode()
    return f"-----BEGIN PUBLIC KEY-----\n{body}\n-----END PUBLIC KEY-----"


def sign(bundle: dict, secret: bytes = SECRET) -> dict:
    bundle = {key: value for key, value in bundle.items() if key != "signature"}
    public = ed25519.public_key(secret)
    value = ed25519.sign(secret, canonical(bundle).encode("utf-8"))
    return {**bundle, "signature": {"algorithm": "ed25519", "keyId": ed25519.key_id(public), "value": base64.b64encode(value).decode()}}


def firmware_bundle(image: bytes, version: int = 2, **extra) -> dict:
    return sign({"schema": SCHEMA, "id": f"fw-left-{version}", "kind": "firmware", "publisher": OWNER, "version": version,
                 "target": {"hardwareId": "stm32-0042", "component": "left-drive"},
                 "firmware": {"path": "image.bin", "size": len(image), "sha256": hashlib.sha256(image).hexdigest()}, **extra})


def config_bundle(version: int = 1, config: dict | None = None, **extra) -> dict:
    return sign({"schema": SCHEMA, "id": f"cfg-{version}", "kind": "config", "publisher": OWNER, "version": version,
                 "target": {"hardwareId": backup.hardware_identity(FACTS)},
                 "config": config if config is not None else {"safety": SAFETY, "hardwareProfile": PROFILE}, **extra})


class Robot:
    def __init__(self, tmp_path: Path, mode: str = "maintenance", flasher=None, **extra) -> None:
        keys_file = tmp_path / "trusted-keys.json"
        keys_file.write_text(json.dumps([{"owner": OWNER, "publicKey": pem(ed25519.public_key(SECRET))}]))
        self.audit = AuditLog()
        self.gateway = SafetyGateway(audit=self.audit, limits=SafetyLimits())
        self.gateway.operating_mode = mode
        self.motors = MotorControllerManager(audit=self.audit, limits=SafetyLimits())
        self.controller = SimMotorController("c1")
        self.motors.register_controller(self.controller)
        self.motors.connect("c1")
        self.flasher = flasher if flasher is not None else FakeFlasher()
        self.config_path = tmp_path / "robot-os.json"
        self.config_path.write_text(json.dumps({"robot_id": "rb_1", "safety": SafetyLimits().__dict__}))
        self.profile_path = tmp_path / "profile.json"
        self.profile_path.write_text(json.dumps({**PROFILE, "name": "old"}))
        self.payload = tmp_path / "payload"
        self.payload.mkdir()
        self.updater = DeviceUpdater(audit=self.audit, trusted_keys=load_trusted_keys(keys_file), facts=dict(FACTS), state_dir=tmp_path / "state",
                                     stopped=robot_stopped(self.gateway, self.motors), flasher=self.flasher, config_path=self.config_path,
                                     profile_path=self.profile_path, on_unrecoverable=self.gateway.set_fault, **extra)

    def put_image(self, image: bytes) -> None:
        (self.payload / "image.bin").write_bytes(image)

    def events(self) -> list[str]:
        return [event.event for event in self.audit.list() if event.source == "device-update"]

    def install(self, image: bytes, version: int) -> dict:
        self.put_image(image)
        bundle = firmware_bundle(image, version)
        self.updater.stage(bundle, self.payload)
        return self.updater.apply(bundle["id"], "dana")


def test_firmware_stage_apply_verify_and_audit(tmp_path: Path):
    robot = Robot(tmp_path)
    result = robot.install(b"firmware-v2" * 10, 2)
    assert result["ok"] and result["version"] == 2
    assert robot.flasher.memory["left-drive"] == b"firmware-v2" * 10
    assert robot.updater.installed_version("firmware:left-drive") == 2
    assert robot.events() == ["staged", "validated", "no_previous_image", "applied", "verified"]
    # The next one is backed up with backup.py before flashing.
    result = robot.install(b"firmware-v3" * 10, 3)
    assert result["ok"] and result["backup"]
    assert robot.events()[-5:] == ["staged", "validated", "backup_taken", "applied", "verified"]


def test_bad_signature_untrusted_key_and_wrong_publisher_are_refused(tmp_path: Path):
    robot = Robot(tmp_path)
    image = b"x" * 64
    robot.put_image(image)
    tampered = firmware_bundle(image, 2)
    tampered["version"] = 9
    with pytest.raises(DeviceUpdateError, match="doesn't match"):
        robot.updater.stage(tampered, robot.payload)
    with pytest.raises(DeviceUpdateError, match="doesn't trust"):
        robot.updater.stage(sign(firmware_bundle(image, 2), OTHER_SECRET), robot.payload)
    with pytest.raises(DeviceUpdateError, match="publisher"):
        robot.updater.stage(firmware_bundle(image, 2, publisher="Someone Else"), robot.payload)
    unsigned = firmware_bundle(image, 2)
    del unsigned["signature"]
    with pytest.raises(DeviceUpdateError):
        robot.updater.stage(unsigned, robot.payload)
    assert robot.events() == ["stage_refused"] * 4
    assert robot.flasher.flashed == []


def test_wrong_hardware_is_refused(tmp_path: Path):
    robot = Robot(tmp_path)
    image = b"x" * 64
    robot.put_image(image)
    wrong = sign({**firmware_bundle(image, 2), "target": {"hardwareId": "stm32-9999", "component": "left-drive"}})
    with pytest.raises(DeviceUpdateError, match="made for hardware stm32-9999"):
        robot.updater.stage(wrong, robot.payload)
    unknown = sign({**firmware_bundle(image, 2), "target": {"hardwareId": "stm32-0042", "component": "right-drive"}})
    with pytest.raises(DeviceUpdateError, match="no hardware id for right-drive"):
        robot.updater.stage(unknown, robot.payload)
    other_robot = sign({**config_bundle(1), "target": {"hardwareId": backup.hardware_identity({**FACTS, "serialNumber": "AC-0043"})}})
    with pytest.raises(DeviceUpdateError, match="other hardware"):
        robot.updater.stage(other_robot)


def test_image_that_does_not_match_the_signed_hash_is_refused(tmp_path: Path):
    robot = Robot(tmp_path)
    bundle = firmware_bundle(b"good" * 16, 2)
    robot.put_image(b"evil" * 16)
    with pytest.raises(DeviceUpdateError, match="hash"):
        robot.updater.stage(bundle, robot.payload)
    # Swapped after staging: apply checks it again.
    robot.put_image(b"good" * 16)
    robot.updater.stage(bundle, robot.payload)
    (tmp_path / "state" / "staged" / bundle["id"] / "image.bin").write_bytes(b"evil" * 16)
    with pytest.raises(DeviceUpdateError, match="hash"):
        robot.updater.apply(bundle["id"], "dana")
    assert robot.flasher.flashed == []


def test_path_outside_the_bundle_is_refused(tmp_path: Path):
    robot = Robot(tmp_path)
    image = b"x" * 64
    bundle = sign({**firmware_bundle(image, 2), "firmware": {"path": "../secret.bin", "size": 64, "sha256": hashlib.sha256(image).hexdigest()}})
    with pytest.raises(DeviceUpdateError, match="leaves"):
        robot.updater.stage(bundle, robot.payload)


def test_rollback_refused_unless_signed_as_a_rollback_from_the_installed_version(tmp_path: Path):
    robot = Robot(tmp_path)
    assert robot.install(b"v5" * 32, 5)["ok"]
    robot.put_image(b"v4" * 32)
    with pytest.raises(DeviceUpdateError, match="rollback refused"):
        robot.updater.stage(firmware_bundle(b"v4" * 32, 4), robot.payload)
    with pytest.raises(DeviceUpdateError, match="already installed"):
        robot.put_image(b"v5" * 32)
        robot.updater.stage(firmware_bundle(b"v5" * 32, 5), robot.payload)
    robot.put_image(b"v4" * 32)
    with pytest.raises(DeviceUpdateError, match="signed to go back from version 7"):
        robot.updater.stage(firmware_bundle(b"v4" * 32, 4, rollback=True, rollbackFrom=7), robot.payload)
    with pytest.raises(DeviceUpdateError, match="must go to an older version"):
        robot.put_image(b"v6" * 32)
        robot.updater.stage(firmware_bundle(b"v6" * 32, 6, rollback=True, rollbackFrom=5), robot.payload)
    # The explicit, signed rollback from 5 works once.
    robot.put_image(b"v4" * 32)
    rollback = firmware_bundle(b"v4" * 32, 4, rollback=True, rollbackFrom=5)
    robot.updater.stage(rollback, robot.payload)
    assert robot.updater.apply(rollback["id"], "dana")["ok"]
    assert robot.updater.installed_version("firmware:left-drive") == 4
    with pytest.raises(DeviceUpdateError, match="already installed"):
        robot.updater.stage(rollback, robot.payload)


def test_apply_only_while_the_robot_is_stopped(tmp_path: Path):
    robot = Robot(tmp_path, mode="supervised")
    image = b"x" * 64
    robot.put_image(image)
    bundle = firmware_bundle(image, 2)
    robot.updater.stage(bundle, robot.payload)
    with pytest.raises(DeviceUpdateError, match="supervised mode"):
        robot.updater.apply(bundle["id"], "dana")
    # Maintenance mode, but a motor is enabled and driving.
    robot.gateway.operating_mode = "maintenance"
    robot.motors.enable("c1", True)
    robot.controller.send_velocity(0.1, 0.0)
    with pytest.raises(DeviceUpdateError, match="motors not stopped: c1"):
        robot.updater.apply(bundle["id"], "dana")
    robot.motors.stop("c1")
    robot.motors.enable("c1", False)
    robot.gateway.set_fault("left encoder lost")
    with pytest.raises(DeviceUpdateError, match="fault active"):
        robot.updater.apply(bundle["id"], "dana")
    robot.gateway.set_fault(None)
    with pytest.raises(DeviceUpdateError, match="operator required"):
        robot.updater.apply(bundle["id"], "")
    assert robot.flasher.flashed == []
    assert robot.updater.apply(bundle["id"], "dana")["ok"]
    assert robot.events().count("apply_refused") == 4


def test_safety_stop_mode_counts_as_stopped(tmp_path: Path):
    robot = Robot(tmp_path, mode="supervised")
    robot.gateway.set_mode("safety_stop")
    assert robot.install(b"y" * 64, 2)["ok"]


def test_failed_readback_reverts_to_the_previous_image(tmp_path: Path):
    robot = Robot(tmp_path)
    assert robot.install(b"old" * 30, 2)["ok"]
    robot.flasher.fail_verify_count = 1  # the new image doesn't read back; the reflashed old one does
    robot.put_image(b"new" * 30)
    bundle = firmware_bundle(b"new" * 30, 3)
    robot.updater.stage(bundle, robot.payload)
    result = robot.updater.apply(bundle["id"], "dana")
    assert result == {**result, "ok": False, "reverted": True}
    assert robot.flasher.memory["left-drive"] == b"old" * 30
    assert robot.updater.installed_version("firmware:left-drive") == 2
    assert robot.events()[-3:] == ["applied", "verify_failed", "reverted"]
    assert robot.gateway.fault is None


def test_failed_flash_without_a_way_back_faults_the_gateway(tmp_path: Path):
    robot = Robot(tmp_path, flasher=FakeFlasher(fail_verify=True))
    robot.put_image(b"z" * 64)
    bundle = firmware_bundle(b"z" * 64, 2)
    robot.updater.stage(bundle, robot.payload)
    result = robot.updater.apply(bundle["id"], "dana")
    assert not result["ok"] and result["reverted"] is False
    assert robot.events()[-1] == "revert_failed"
    assert robot.gateway.fault and robot.gateway.state == SafetyState.FAULT


def test_a_revert_that_fails_also_faults_the_gateway(tmp_path: Path):
    robot = Robot(tmp_path)
    assert robot.install(b"old" * 30, 2)["ok"]
    robot.flasher.fail_after = 1  # the next flash works, the revert's flash fails
    robot.flasher.fail_verify = True
    robot.put_image(b"new" * 30)
    bundle = firmware_bundle(b"new" * 30, 3)
    robot.updater.stage(bundle, robot.payload)
    result = robot.updater.apply(bundle["id"], "dana")
    assert not result["ok"] and not result["reverted"]
    assert robot.gateway.fault


def test_without_a_flasher_firmware_is_refused_and_nothing_changes(tmp_path: Path):
    from hannah_robot_os.updates.flashers import NoFlasher

    robot = Robot(tmp_path, flasher=NoFlasher())
    robot.put_image(b"z" * 64)
    bundle = firmware_bundle(b"z" * 64, 2)
    robot.updater.stage(bundle, robot.payload)
    result = robot.updater.apply(bundle["id"], "dana")
    assert result["ok"] is False and "no flasher configured" in result["reason"] and result["changed"] is False
    assert robot.updater.installed_version("firmware:left-drive") == 0
    assert robot.gateway.fault is None


def test_config_bundle_writes_limits_and_profile_with_a_backup(tmp_path: Path):
    robot = Robot(tmp_path)
    bundle = config_bundle(1)
    robot.updater.stage(bundle)
    result = robot.updater.apply(bundle["id"], "dana")
    assert result["ok"]
    assert RobotOSConfig.load(robot.config_path).safety.max_linear_speed_mps == 0.4
    assert RobotOSConfig.load(robot.config_path).robot_id == "rb_1"  # the rest of the file is kept
    assert json.loads(robot.profile_path.read_text()) == PROFILE
    assert robot.events() == ["staged", "validated", "backup_taken", "applied", "verified"]
    assert robot.updater.installed_version("config") == 1


def test_config_that_fails_its_check_is_reverted_from_the_backup(tmp_path: Path):
    robot = Robot(tmp_path, post_check=lambda bundle: False)
    before_config, before_profile = robot.config_path.read_text(), robot.profile_path.read_text()
    bundle = config_bundle(1)
    robot.updater.stage(bundle)
    result = robot.updater.apply(bundle["id"], "dana")
    assert result["ok"] is False and result["reverted"] is True
    assert robot.config_path.read_text() == before_config and robot.profile_path.read_text() == before_profile
    assert robot.updater.installed_version("config") == 0
    assert robot.events()[-2:] == ["verify_failed", "reverted"]


def test_config_that_does_not_validate_is_refused(tmp_path: Path):
    robot = Robot(tmp_path)
    with pytest.raises(DeviceUpdateError, match="estop_latched must stay true"):
        robot.updater.stage(config_bundle(1, {"safety": {**SAFETY, "estop_latched": False}}))
    with pytest.raises(DeviceUpdateError, match="unknown safety setting"):
        robot.updater.stage(config_bundle(1, {"safety": {**SAFETY, "ignore_estop": True}}))
    with pytest.raises(DeviceUpdateError, match="missing safety setting"):
        robot.updater.stage(config_bundle(1, {"safety": {"max_linear_speed_mps": 0.4}}))
    with pytest.raises(DeviceUpdateError, match="finite positive"):
        robot.updater.stage(config_bundle(1, {"safety": {**SAFETY, "max_linear_speed_mps": -1}}))
    with pytest.raises(DeviceUpdateError, match="hardware profile"):
        robot.updater.stage(config_bundle(1, {"hardwareProfile": {"id": "x"}}))
    with pytest.raises(DeviceUpdateError, match="unknown config section"):
        robot.updater.stage(config_bundle(1, {"shell": "rm -rf /"}))


def test_dfu_util_argv_and_readback():
    calls = []

    def run(argv):
        calls.append(argv)
        if "-U" in argv:
            Path(argv[argv.index("-U") + 1]).write_bytes(b"\x01\x02\x03\x04")
        return 0, "Download done."

    flasher = DfuUtilFlasher({"left-drive": DfuTarget("0483:df11", alt=0, serial="2059", address="0x08000000")}, run=run, which=lambda name: "/usr/bin/dfu-util")
    image = Path(__file__).with_name("_dfu_image.bin")
    image.write_bytes(b"\x01\x02\x03\x04")
    try:
        flasher.flash("left-drive", image)
        assert flasher.verify("left-drive", image)
    finally:
        image.unlink()
    assert calls[0] == ["/usr/bin/dfu-util", "-d", "0483:df11", "-a", "0", "-S", "2059", "-s", "0x08000000", "-D", str(image)]
    assert calls[1][:9] == ["/usr/bin/dfu-util", "-d", "0483:df11", "-a", "0", "-S", "2059", "-s", "0x08000000:4"] and calls[1][9] == "-U"


def test_dfu_util_refusals():
    missing = DfuUtilFlasher({"left-drive": DfuTarget("0483:df11")}, run=lambda argv: (0, ""), which=lambda name: None)
    with pytest.raises(FlashError, match="isn't installed"):
        missing.flash("left-drive", Path("image.bin"))
    with pytest.raises(FlashError, match="no dfu-util target"):
        missing.flash("right-drive", Path("image.bin"))
    bad = DfuUtilFlasher({"left-drive": DfuTarget("0483:df11; reboot")}, run=lambda argv: (0, ""), which=lambda name: "/usr/bin/dfu-util")
    with pytest.raises(FlashError, match="bad USB id"):
        bad.flash("left-drive", Path("image.bin"))
    failing = DfuUtilFlasher({"left-drive": DfuTarget("0483:df11")}, run=lambda argv: (74, "No DFU capable USB device available"), which=lambda name: "/usr/bin/dfu-util")
    with pytest.raises(FlashError, match="exit 74"):
        failing.flash("left-drive", Path("image.bin"))


SECRET_HMAC = "device-update-command-secret"


def command(capability: str, params: dict, n: int) -> dict:
    cmd = {"id": f"rosc_{n}", "robotId": "rb_1", "capability": capability, "params": params, "issuedAt": 1000 + n, "expiresAt": 1000 + n + 60_000, "nonce": f"nonce-{n}"}
    cmd["signature"] = sign_command(SECRET_HMAC, cmd)
    return cmd


def test_dispatcher_stages_and_applies_a_signed_bundle(tmp_path: Path):
    robot = Robot(tmp_path)
    robot.put_image(b"q" * 64)
    dispatcher = RobotOSCommandDispatcher(robot_id="rb_1", guard=CommandGuard(secret=SECRET_HMAC, now=lambda: 2000), safety=robot.gateway,
                                          update_state=UpdateState(), audit=robot.audit, now=lambda: 2000,
                                          device_updates=robot.updater, device_payload_dir=robot.payload)
    bad = copy.deepcopy(firmware_bundle(b"q" * 64, 2))
    bad["version"] = 3
    ack = dispatcher.handle(command("device.stage", {"bundle": bad}, 1))
    assert not ack.payload["ok"] and "device update refused" in ack.payload["reason"]
    bundle = firmware_bundle(b"q" * 64, 2)
    assert dispatcher.handle(command("device.stage", {"bundle": bundle}, 2)).payload["ok"]
    ack = dispatcher.handle(command("device.apply", {"id": bundle["id"], "operator": "dana"}, 3))
    assert ack.payload["ok"] and ack.payload["device"]["version"] == 2
    # Without an updater both are refused.
    plain = RobotOSCommandDispatcher(robot_id="rb_1", guard=CommandGuard(secret=SECRET_HMAC, now=lambda: 2000), safety=robot.gateway,
                                     update_state=UpdateState(), audit=robot.audit, now=lambda: 2000)
    assert plain.handle(command("device.apply", {"id": "x", "operator": "dana"}, 4)).payload["reason"] == "no device updater on this robot"
