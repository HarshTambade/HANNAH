"""In-memory task spine for asynchronous HANNAH work."""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

TaskStatus = Literal["pending", "running", "paused", "completed", "cancelled", "failed"]


@dataclass
class Task:
    id: str
    title: str
    prompt: str
    status: TaskStatus = "pending"
    progress: float = 0.0
    result: dict[str, Any] | None = None
    error: str | None = None
    pending_action: dict[str, Any] | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=8000)


class TaskApproval(BaseModel):
    approved: bool


# The spine lives in memory, so it is bounded: finished tasks are dropped
# oldest first, and callers can't store unbounded results or actions.
MAX_TASKS = 1000
MAX_RESULT_BYTES = 64_000
MAX_PENDING_ACTION_BYTES = 16_000
MAX_ERROR_CHARS = 2000
_FINISHED = {"completed", "cancelled", "failed"}

_TASKS: dict[str, Task] = {}
_LOCK = threading.RLock()


def _bounded_json(value: Any, limit: int, label: str) -> Any:
    try:
        size = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"{label} must be JSON.")
    if size > limit:
        raise HTTPException(status_code=413, detail=f"{label} is larger than {limit} bytes.")
    return value


def create_task(title: str, prompt: str) -> Task:
    task = Task(id=str(uuid.uuid4()), title=title, prompt=prompt)
    with _LOCK:
        if len(_TASKS) >= MAX_TASKS:
            finished = [item for item in _TASKS.values() if item.status in _FINISHED]
            if not finished:
                raise HTTPException(status_code=429, detail="Too many unfinished tasks. Finish or cancel one first.")
            del _TASKS[min(finished, key=lambda item: item.updated_at).id]
        _TASKS[task.id] = task
    return task


def get_task(task_id: str) -> Task:
    with _LOCK:
        task = _TASKS.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


def list_tasks() -> list[Task]:
    with _LOCK:
        return list(_TASKS.values())


def update_task(task_id: str, **changes: Any) -> Task:
    with _LOCK:
        task = _TASKS.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found.")
        for key, value in changes.items():
            setattr(task, key, value)
        task.updated_at = time.time()
        return task


router = APIRouter()


@router.post("")
async def create(payload: TaskCreate) -> dict[str, Any]:
    task = create_task(payload.title, payload.prompt)
    return _serialize(task)


@router.get("")
async def list_all() -> list[dict[str, Any]]:
    return [_serialize(task) for task in list_tasks()]


@router.get("/{task_id}")
async def get_one(task_id: str) -> dict[str, Any]:
    return _serialize(get_task(task_id))


@router.post("/{task_id}/pause")
async def pause(task_id: str) -> dict[str, Any]:
    task = get_task(task_id)
    if task.status not in {"pending", "running"}:
        raise HTTPException(status_code=409, detail="Task cannot be paused.")
    return _serialize(update_task(task_id, status="paused"))


@router.post("/{task_id}/resume")
async def resume(task_id: str) -> dict[str, Any]:
    task = get_task(task_id)
    if task.status != "paused":
        raise HTTPException(status_code=409, detail="Task is not paused.")
    return _serialize(update_task(task_id, status="pending"))


@router.post("/{task_id}/start")
async def start(task_id: str) -> dict[str, Any]:
    task = get_task(task_id)
    if task.status not in {"pending", "paused"}:
        raise HTTPException(status_code=409, detail="Task cannot be started.")
    return _serialize(update_task(task_id, status="running", progress=task.progress or 0.05))


@router.post("/{task_id}/progress")
async def progress(task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    task = get_task(task_id)
    if task.status in {"completed", "cancelled", "failed"}:
        raise HTTPException(status_code=409, detail="Task is already finished.")
    changes: dict[str, Any] = {}
    if "progress" in payload:
        try:
            changes["progress"] = max(0.0, min(1.0, float(payload["progress"])))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Progress must be a number.")
    if "status" in payload and payload["status"] in {"pending", "running", "paused"}:
        changes["status"] = payload["status"]
    if "pendingAction" in payload:
        changes["pending_action"] = _bounded_json(payload["pendingAction"], MAX_PENDING_ACTION_BYTES, "pendingAction")
    return _serialize(update_task(task_id, **changes))


@router.post("/{task_id}/cancel")
async def cancel(task_id: str) -> dict[str, Any]:
    task = get_task(task_id)
    if task.status in {"completed", "cancelled"}:
        raise HTTPException(status_code=409, detail="Task is already finished.")
    return _serialize(update_task(task_id, status="cancelled"))


def _require_unfinished(task_id: str) -> None:
    if get_task(task_id).status in _FINISHED:
        raise HTTPException(status_code=409, detail="Task is already finished.")


@router.post("/{task_id}/complete")
async def complete(task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    _require_unfinished(task_id)
    result = _bounded_json(payload.get("result"), MAX_RESULT_BYTES, "result")
    return _serialize(update_task(task_id, status="completed", progress=1.0, result=result))


@router.post("/{task_id}/fail")
async def fail(task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    _require_unfinished(task_id)
    error = payload.get("error")
    if error is not None and not isinstance(error, str):
        raise HTTPException(status_code=400, detail="error must be a string.")
    return _serialize(update_task(task_id, status="failed", error=error[:MAX_ERROR_CHARS] if error else error))


@router.post("/{task_id}/approve")
async def approve(task_id: str, payload: TaskApproval) -> dict[str, Any]:
    task = get_task(task_id)
    if task.pending_action is None:
        raise HTTPException(status_code=409, detail="Task has no pending action.")
    if not payload.approved:
        update_task(task_id, pending_action=None, status="cancelled")
        return _serialize(get_task(task_id))
    update_task(task_id, pending_action=None, status="pending")
    return _serialize(get_task(task_id))


def _serialize(task: Task) -> dict[str, Any]:
    return {
        "id": task.id,
        "title": task.title,
        "prompt": task.prompt,
        "status": task.status,
        "progress": task.progress,
        "result": task.result,
        "error": task.error,
        "pendingAction": task.pending_action,
        "createdAt": task.created_at,
        "updatedAt": task.updated_at,
    }