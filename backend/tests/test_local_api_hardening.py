from __future__ import annotations

import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

_test_root = Path(tempfile.mkdtemp(prefix="hannah-hardening-tests-"))
os.environ.setdefault("HANNAH_AUDIT_LOG", str(_test_root / "import-audit.jsonl"))
os.environ.setdefault("HANNAH_WORKSPACE", str(_test_root / "workspace"))
os.environ.setdefault("HANNAH_HOST", "127.0.0.1")
os.environ.setdefault("HANNAH_CORS_ORIGINS", "http://localhost")

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import main, side_effect_ledger, task_spine
from backend.audit_logger import AuditLogger


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(main, "audit_logger", AuditLogger(tmp_path / "hannah_audit.jsonl"))
    main.pending_approvals.clear()
    main.approval_sockets.clear()
    with TestClient(main.app, base_url="http://127.0.0.1:8000") as test_client:
        yield test_client
    main.pending_approvals.clear()
    main.approval_sockets.clear()


@pytest.mark.parametrize("host", ["127.0.0.1:8000", "localhost", "localhost:8000", "[::1]:8000"])
def test_loopback_host_names_are_served(client: TestClient, host: str) -> None:
    assert client.get("/api/health", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("host", ["attacker.example", "attacker.example:8000", "192.168.1.20:8000", "", "[::1"])
def test_dns_rebinding_hosts_are_refused(client: TestClient, monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    monkeypatch.delenv("HANNAH_ALLOWED_HOSTS", raising=False)
    response = client.get("/api/health", headers={"host": host})
    assert response.status_code == 400
    # The loopback-only kernel event feed checks the client address, which a
    # rebound page shares; the Host check is what keeps it private.
    assert client.get("/api/senses/events", headers={"host": host}).status_code == 400


def test_extra_hosts_can_be_allowed(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HANNAH_ALLOWED_HOSTS", "hannah.internal")
    assert client.get("/api/health", headers={"host": "hannah.internal:8000"}).status_code == 200


def test_websocket_from_a_rebound_host_is_closed(client: TestClient) -> None:
    session_id = "rebinding-session-0123456789-abcdefghijkl"
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            f"/api/ws/approvals/{session_id}",
            headers={"origin": "http://localhost", "host": "attacker.example"},
        ) as websocket:
            websocket.receive_json()
    assert session_id not in main.approval_sockets


def test_agent_history_is_returned_without_the_system_prompt_and_can_be_sent_back(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_id = "history-session-0123456789-abcdefghijklmn"

    async def fake_complete(_messages, **_kwargs):
        return SimpleNamespace(content='{"reply":"Hi.","emotion":"happy"}', tool_calls=[], provider="Groq", model="test-model")

    monkeypatch.setattr(main.router, "complete", fake_complete)
    # websocket_connect always uses ws://testserver; give it a loopback Host.
    headers = {"origin": "http://localhost", "host": "127.0.0.1:8000"}
    with client.websocket_connect(f"/api/ws/approvals/{session_id}", headers=headers) as websocket:
        assert websocket.receive_json() == {"type": "ready"}
        first = client.post("/api/agent", json={"session_id": session_id, "messages": [{"role": "user", "content": "Hello"}]})
        assert first.status_code == 200
        history = first.json()["messages"]
        assert [message["role"] for message in history] == ["user"]
        assert main.SYSTEM_PROMPT not in str(history)

        follow_up = client.post(
            "/api/agent",
            json={
                "session_id": session_id,
                "messages": [*history, {"role": "assistant", "content": "Hi."}, {"role": "user", "content": "And again"}],
            },
        )
        assert follow_up.status_code == 200, follow_up.text


def test_task_spine_bounds_results_and_finished_tasks(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    task = client.post("/api/tasks", json={"title": "Report", "prompt": "Write it"}).json()
    too_big = client.post(f"/api/tasks/{task['id']}/complete", json={"result": "x" * (task_spine.MAX_RESULT_BYTES + 1)})
    assert too_big.status_code == 413
    assert client.post(f"/api/tasks/{task['id']}/fail", json={"error": {"nested": True}}).status_code == 400
    assert client.post(f"/api/tasks/{task['id']}/complete", json={"result": {"ok": True}}).status_code == 200
    assert client.post(f"/api/tasks/{task['id']}/fail", json={"error": "late"}).status_code == 409

    monkeypatch.setattr(task_spine, "_TASKS", {})
    monkeypatch.setattr(task_spine, "MAX_TASKS", 2)
    first = client.post("/api/tasks", json={"title": "One", "prompt": "1"}).json()
    client.post("/api/tasks", json={"title": "Two", "prompt": "2"})
    assert client.post("/api/tasks", json={"title": "Three", "prompt": "3"}).status_code == 429
    client.post(f"/api/tasks/{first['id']}/cancel")
    assert client.post("/api/tasks", json={"title": "Three", "prompt": "3"}).status_code == 200
    assert client.get(f"/api/tasks/{first['id']}").status_code == 404


def test_side_effect_ledger_is_bounded(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(side_effect_ledger, "_ENTRIES", {})
    monkeypatch.setattr(side_effect_ledger, "MAX_ENTRIES", 2)
    first = client.post("/api/side-effects", json={"action": "send", "target": "a"}).json()
    client.post("/api/side-effects", json={"action": "send", "target": "b"})
    assert client.post("/api/side-effects", json={"action": "send", "target": "c"}).status_code == 429
    assert client.post(f"/api/side-effects/{first['id']}/undo").status_code == 200
    assert client.post("/api/side-effects", json={"action": "send", "target": "c"}).status_code == 200
    assert client.get(f"/api/side-effects/{first['id']}").status_code == 404
