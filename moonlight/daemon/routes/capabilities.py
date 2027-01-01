"""Skills, Web Studios, and Live Capability Testing routes."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from moonlight.capabilities.skills import SkillSource
from moonlight.daemon.state import CapabilityTestRunState, DaemonState

router = APIRouter()


def _state(request: Request) -> DaemonState:
    return request.app.state.daemon


def _state_ws(ws: WebSocket) -> DaemonState:
    return ws.app.state.daemon


class CapabilityTestReq(BaseModel):
    mode: Literal["quick", "full", "single"] = "quick"
    category: Literal["service", "cli", "skill", "kb", "evolution", "provider", "studio"] | None = None
    target_id: str | None = None


class SkillMountReq(BaseModel):
    skill_name: str
    cwd: str
    mode: Literal["symlink", "copy"] = "symlink"


class SkillUnmountReq(BaseModel):
    skill_name: str
    cwd: str


@router.get("/api/v1/skills")
async def list_skills(
    request: Request,
    include_content: bool = True,
    query: str = "",
    category: str | None = None,
    source: SkillSource | None = None,
    ready_only: bool = False,
    cwd: str | None = None,
    workspace_only: bool = False,
    active_only: bool = False,
) -> list[dict[str, Any]]:
    state = _state(request)
    skills = state.skills_scanner.list_skills(
        include_content=include_content,
        query=query,
        category=category,
        source=source,
        ready_only=ready_only,
        cwd=cwd,
        workspace_only=workspace_only,
        active_only=active_only,
    )
    return [s.model_dump(mode="json") for s in skills]


@router.post("/api/v1/skills/mount")
async def mount_skill(request: Request, req: SkillMountReq) -> dict[str, Any]:
    """Mount a skill from the library into `<cwd>/.agents/skills/<skill_name>` (Codex standard)."""
    state = _state(request)
    try:
        return state.skills_scanner.mount_skill_to_workspace(
            req.skill_name,
            req.cwd,
            mode=req.mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/api/v1/skills/unmount")
async def unmount_skill(request: Request, req: SkillUnmountReq) -> dict[str, Any]:
    """Unmount a previously mounted skill from `<cwd>/.agents/skills/<skill_name>`."""
    state = _state(request)
    try:
        return state.skills_scanner.unmount_skill_from_workspace(req.skill_name, req.cwd)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.get("/api/v1/studios")
async def list_studios(request: Request) -> list[dict[str, Any]]:
    state = _state(request)
    return [s.model_dump(mode="json") for s in state.studios_manager.list_studios()]


@router.post("/api/v1/studios/{studio_id}/{action}")
async def studio_action(
    request: Request,
    studio_id: str,
    action: str,
) -> dict[str, Any]:
    state = _state(request)
    if action not in {"start", "stop"}:
        raise HTTPException(status_code=404, detail=f"Unsupported studio action: {action}")
    try:
        if action == "start":
            dto = await state.studios_manager.start_studio(studio_id)
        else:
            dto = await state.studios_manager.stop_studio(studio_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return dto.model_dump(mode="json")


async def _run_full_capability_test_bg(
    state: DaemonState,
    run_state: CapabilityTestRunState,
) -> None:
    try:
        async for ev in state.tester.run_full_live_test(run_id=run_state.run_id):
            payload = ev.to_ws_payload()
            if ev.type == "test.item" and ev.status == "completed":
                run_state.results.append(payload)
            if ev.type == "test.completed":
                run_state.push_event(payload)
                run_state.finish(ev.summary)
                return
            run_state.push_event(payload)
        run_state.finish({"total": len(run_state.results)})
    except Exception as exc:  # noqa: BLE001
        err_payload = {
            "type": "test.completed",
            "run_id": run_state.run_id,
            "summary": {"total": len(run_state.results), "error": str(exc)},
        }
        run_state.push_event(err_payload)
        run_state.finish(err_payload["summary"])


@router.post("/api/v1/capabilities/test")
async def run_capability_test(
    request: Request,
    req: CapabilityTestReq,
) -> dict[str, Any]:
    state = _state(request)
    if req.mode == "quick":
        report = await state.tester.run_quick_check()
        results = [r.model_dump(mode="json") for r in report.results]
        return {
            "run_id": report.run_id,
            "status": "completed",
            "results": results,
            "summary": {
                "status": report.status,
                "total": report.total,
                "passed": report.passed,
                "failed": report.failed,
                "duration_ms": report.duration_ms,
            },
        }

    if req.mode == "single":
        if not req.category or not req.target_id:
            raise HTTPException(
                status_code=422,
                detail="Both 'category' and 'target_id' are required for single capability test",
            )
        run_id = uuid.uuid4().hex
        item = await state.tester.run_card_smoke_test(req.category, req.target_id)
        return {
            "run_id": run_id,
            "status": "completed",
            "results": [item.model_dump(mode="json")],
            "summary": {
                "total": 1,
                "passed": 1 if item.ok else 0,
                "failed": 0 if item.ok else 1,
                "duration_ms": item.latency_ms,
            },
        }

    # mode == "full"
    run_id = uuid.uuid4().hex
    run_state = CapabilityTestRunState(run_id=run_id, mode="full", status="running")
    state.capability_test_runs[run_id] = run_state
    run_state.task = asyncio.create_task(
        _run_full_capability_test_bg(state, run_state),
        name=f"moonlight-captest-{run_id[:8]}",
    )
    await asyncio.sleep(0)
    return {
        "run_id": run_id,
        "status": "running",
    }


@router.websocket("/ws/tests/{run_id}")
async def ws_capability_test(ws: WebSocket, run_id: str) -> None:
    state = _state_ws(ws)
    run_state = state.capability_test_runs.get(run_id)
    if run_state is None:
        await ws.close(code=4404, reason="Test run not found")
        return

    await ws.accept()
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    existing_events = list(run_state.events)
    already_done = run_state.status == "completed"
    if not already_done:
        run_state.subscribers.add(queue)

    try:
        for payload in existing_events:
            await ws.send_json(payload)
        if already_done:
            return
        while True:
            msg = await queue.get()
            if msg is None:
                break
            await ws.send_json(msg)
    except WebSocketDisconnect:
        pass
    finally:
        run_state.subscribers.discard(queue)
