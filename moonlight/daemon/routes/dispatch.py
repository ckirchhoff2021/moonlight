"""External CLI adapter listing, task dispatch, status, cancellation, and live WS logs."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from moonlight.daemon.state import DaemonState
from moonlight.events import EventType

router = APIRouter()


def _state(request: Request) -> DaemonState:
    return request.app.state.daemon


def _state_ws(ws: WebSocket) -> DaemonState:
    return ws.app.state.daemon


class DispatchReq(BaseModel):
    cli_name: str
    prompt_or_args: str | list[str]
    cwd: str | None = None
    session_id: str | None = None
    background: bool = True


@router.get("/api/v1/clis")
async def list_clis(request: Request, probe: bool = False) -> list[dict[str, Any]]:
    state = _state(request)
    probes = state.cli_registry.probe_all(probe_version=probe)
    return [p.to_dto() for p in probes]


@router.post("/api/v1/dispatch")
async def dispatch_cli(request: Request, req: DispatchReq) -> dict[str, Any]:
    state = _state(request)
    try:
        task = await state.task_runner.submit(
            cli_name=req.cli_name,
            prompt_or_args=req.prompt_or_args,
            cwd=req.cwd,
            session_id=req.session_id,
            source="user",
            background=req.background,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "task_id": task.id,
        "status": task.status,
    }


@router.get("/api/v1/tasks")
async def list_tasks(
    request: Request,
    session_id: str | None = None,
    status: str | None = None,
    cli_name: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    state = _state(request)
    tasks = state.storage.list_tasks(
        session_id=session_id,
        status=status,  # type: ignore[arg-type]
        cli_name=cli_name,
        limit=limit,
    )
    return [t.model_dump(mode="json") for t in tasks]


@router.get("/api/v1/tasks/{task_id}")
async def get_task(request: Request, task_id: str) -> dict[str, Any]:
    state = _state(request)
    task = state.storage.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
    data = task.model_dump(mode="json")
    data["logs"] = state.task_runner.get_logs(task_id)
    return data


@router.post("/api/v1/tasks/{task_id}/cancel")
async def cancel_task(request: Request, task_id: str) -> dict[str, Any]:
    state = _state(request)
    task = await state.task_runner.cancel(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
    return {"ok": True, "task": task.model_dump(mode="json")}


@router.websocket("/ws/tasks/{task_id}")
async def ws_task(ws: WebSocket, task_id: str) -> None:
    state = _state_ws(ws)
    task = state.storage.get_task(task_id)
    if task is None:
        await ws.close(code=4404, reason="Task not found")
        return

    await ws.accept()
    try:
        async with state.event_bus.subscribe(f"task:{task_id}") as queue:
            # Send existing buffered log lines first
            existing_logs = state.task_runner.get_logs(task_id, tail_lines=500)
            if existing_logs:
                for line in existing_logs.splitlines():
                    stream = "stderr" if line.startswith("[stderr]") else "stdout"
                    await ws.send_json({"type": "task.log", "line": line, "stream": stream})

            # Refresh task state after log replay
            current = state.storage.get_task(task_id)
            if current is not None and current.status in {"succeeded", "failed", "cancelled"}:
                for art in current.artifacts:
                    await ws.send_json({"type": "artifact.created", "artifact": art})
                await ws.send_json(
                    {
                        "type": "task.status",
                        "status": current.status,
                        "exit_code": current.exit_code,
                        "summary": current.summary,
                    }
                )
                return

            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=1.0)
                except TimeoutError:
                    latest = state.storage.get_task(task_id)
                    if latest is not None and latest.status in {"succeeded", "failed", "cancelled"}:
                        await ws.send_json(
                            {
                                "type": "task.status",
                                "status": latest.status,
                                "exit_code": latest.exit_code,
                                "summary": latest.summary,
                            }
                        )
                        break
                    continue

                if ev.type == EventType.DISPATCH_TASK_PROGRESS:
                    await ws.send_json(
                        {
                            "type": "task.log",
                            "line": str(ev.data.get("line") or ""),
                            "stream": str(ev.data.get("stream") or "stdout"),
                        }
                    )
                elif ev.type == EventType.ARTIFACT_CREATED:
                    art = ev.data.get("artifact")
                    if art is not None:
                        await ws.send_json({"type": "artifact.created", "artifact": art})
                elif ev.type == EventType.DISPATCH_TASK_COMPLETED:
                    await ws.send_json(
                        {
                            "type": "task.status",
                            "status": ev.data.get("status", "succeeded"),
                            "exit_code": ev.data.get("exit_code"),
                            "summary": ev.data.get("summary", ""),
                        }
                    )
                    break
    except WebSocketDisconnect:
        pass
