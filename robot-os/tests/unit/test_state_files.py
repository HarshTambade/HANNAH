"""State files other processes or a power cut can catch half-way, and inputs that must be refused rather than crash."""
import json
from pathlib import Path

import pytest

from hannah_robot_os.common import AuditLog, ServiceState
from hannah_robot_os.config import SafetyLimits
from hannah_robot_os.network.command_guard import CommandGuard, sign_command
from hannah_robot_os.network.dispatcher import RobotOSCommandDispatcher
from hannah_robot_os.safety import shared
from hannah_robot_os.safety.gateway import SafetyGateway
from hannah_robot_os.services.health import ServiceHealthManager
from hannah_robot_os.services.runtime import ServiceRuntime
from hannah_robot_os.updates import boot
from hannah_robot_os.updates.package import PackageError
from hannah_robot_os.updates.recovery import RecoveryState
from hannah_robot_os.updates.robot_package import RobotPackageStore
from hannah_robot_os.updates.state import UpdateState

from test_robot_package import keys, params, signed


def test_update_state_is_saved_whole_and_loads_past_unknown_fields(tmp_path: Path):
    path = tmp_path / "update-state.json"
    state = UpdateState()
    state.stage("1.2.0")
    state.save(path)
    assert not list(tmp_path.glob(".*.tmp"))
    data = json.loads(path.read_text())
    data["written_by_a_newer_version"] = True
    path.write_text(json.dumps(data))
    loaded = UpdateState.load(path)
    assert loaded.pending_version == "1.2.0" and loaded.status == "staged"
    path.write_text("[]")
    with pytest.raises(ValueError):
        UpdateState.load(path)


def test_recovery_state_is_saved_whole(tmp_path: Path):
    path = tmp_path / "recovery.json"
    RecoveryState(active=True, reason="test").save(path)
    assert RecoveryState.load(path).active is True
    assert not list(tmp_path.glob(".*.tmp"))


def test_the_audit_log_keeps_only_the_newest_events_in_memory():
    seen = []
    audit = AuditLog(sinks=[seen.append], max_events=5)
    for index in range(12):
        audit.emit("test", "tick", index=index)
    assert [event.data["index"] for event in audit.list()] == [7, 8, 9, 10, 11]
    assert len(seen) == 12  # the sinks still get every event


def test_the_service_status_file_is_replaced_never_rewritten_in_place(tmp_path: Path):
    audit = AuditLog()
    status = tmp_path / "status" / "telemetry.json"
    runtime = ServiceRuntime(name="telemetry", health=ServiceHealthManager(audit=audit, required_services=["telemetry"]), audit=audit, status_path=status, tick=lambda: None, interval_s=0)
    runtime.run_forever(max_ticks=2)
    assert json.loads(status.read_text())["service"] == "telemetry"
    assert [path.name for path in status.parent.iterdir()] == ["telemetry.json"]
    assert runtime.health.snapshot()["services"][0]["state"] == ServiceState.STOPPED.value


def test_a_garbled_safety_state_time_stops_motion_instead_of_crashing(tmp_path: Path):
    (tmp_path / "state.json").write_text(json.dumps({"estop_active": False, "written_at_ms": "soon"}))
    gateway = SafetyGateway(audit=AuditLog(), limits=SafetyLimits())
    assert shared.mirror(gateway, tmp_path, stale_after_ms=2000, now=10_000) is False
    assert gateway.fault == shared.NOT_REPORTING
    assert boot.gate(tmp_path, stale_after_ms=2000, now=10_000) == (False, "the safety gateway's state is stale")


def test_activation_with_nothing_staged_is_answered_and_remembered():
    audit = AuditLog()
    dispatcher = RobotOSCommandDispatcher(robot_id="rb_1", guard=CommandGuard(secret="s", now=lambda: 2000), safety=SafetyGateway(audit=audit, limits=SafetyLimits()),
                                          update_state=UpdateState(), audit=audit, now=lambda: 2000, health_snapshot=lambda: {"robot_ready": True})
    command = {"id": "c1", "robotId": "rb_1", "capability": "update.activate", "params": {}, "issuedAt": 1000, "expiresAt": 61_000, "nonce": "n1"}
    command["signature"] = sign_command("s", command)
    first = dispatcher.handle(command).payload
    assert first["ok"] is False and first["reason"] == "no update is staged; activation refused"
    # Delivered again: the same answer, not "replayed command".
    assert dispatcher.handle(command).payload["reason"] == first["reason"]


@pytest.mark.parametrize("change", [{"id": "../../etc"}, {"id": "org.example/../../x"}, {"version": ".."}, {"version": "1.0.0/../../x"}, {"id": "org.example.ok\n"}])
def test_a_signed_package_cannot_name_a_folder_outside_the_store(tmp_path: Path, change):
    store = RobotPackageStore(root=tmp_path / "store", trusted_keys=keys())
    with pytest.raises(PackageError, match="package (id|version)"):
        store.install(params(signed(**change)))
    assert not (tmp_path / "etc").exists() and not (tmp_path / "x").exists()
    assert store.installed == {}


def test_a_silent_streaming_tool_is_given_up_at_the_deadline():
    import sys
    import time

    from hannah_robot_os.resources.metrics import first_line

    started = time.monotonic()
    assert first_line([sys.executable, "-c", "import time; time.sleep(30)"], 0.5) == ""
    assert time.monotonic() - started < 5
    assert first_line([sys.executable, "-c", "print(); print('RAM 1/2MB', flush=True); import time; time.sleep(30)"], 5) == "RAM 1/2MB\n"
