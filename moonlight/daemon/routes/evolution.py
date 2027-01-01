"""Self-Evolution routes (L1 reflect, L2 trace/skill-opt, L3 rsi-cli & harness_rl, approve/reject/rollback)."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from moonlight.daemon.state import DaemonState
from moonlight.evolution.rsi_bridge import MemoryBudgetError
from moonlight.storage.db import ProposalTier

router = APIRouter()


def _state(request: Request) -> DaemonState:
    return request.app.state.daemon


class ReflectReq(BaseModel):
    session_id: str


class SkillOptReq(BaseModel):
    skill_name: str


class RSIReq(BaseModel):
    project: str = "default"
    mode: Literal["rsi", "harness_rl"] = "rsi"
    generations: int = 2
    candidates: int = 2
    steps: int = 5


@router.get("/api/v1/evolution/proposals")
async def list_proposals(
    request: Request,
    tier: ProposalTier | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    state = _state(request)
    props = state.evolution_manager.list_proposals(
        tier=tier,
        status=status,  # type: ignore[arg-type]
        limit=limit,
    )
    return [p.model_dump(mode="json") for p in props]


@router.get("/api/v1/evolution/traces")
async def list_traces(
    request: Request,
    skill_name: str | None = None,
    session_id: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    state = _state(request)
    traces = state.evolution_manager.list_traces(
        session_id=session_id,
        skill_name=skill_name,
        limit=limit,
    )
    return [t.model_dump(mode="json") for t in traces]


@router.get("/api/v1/evolution/rsi")
async def get_rsi_status(request: Request, project: str | None = None) -> dict[str, Any]:
    state = _state(request)
    return state.evolution_manager.get_rsi_status(project=project)


@router.post("/api/v1/evolution/reflect")
async def trigger_reflect(request: Request, req: ReflectReq) -> dict[str, Any]:
    state = _state(request)
    try:
        props = await asyncio.to_thread(
            state.evolution_manager.reflect_session, req.session_id
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "ok": True,
        "proposals": [p.model_dump(mode="json") for p in props],
    }


@router.post("/api/v1/evolution/skill-opt")
async def trigger_skill_opt(request: Request, req: SkillOptReq) -> dict[str, Any]:
    state = _state(request)
    try:
        prop = await asyncio.to_thread(
            state.evolution_manager.propose_skill_optimization, req.skill_name
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "ok": True,
        "proposal": prop.model_dump(mode="json"),
    }


@router.post("/api/v1/evolution/rsi")
async def trigger_rsi(request: Request, req: RSIReq) -> dict[str, Any]:
    state = _state(request)
    try:
        if req.mode == "harness_rl":
            prop = await asyncio.to_thread(
                state.evolution_manager.run_harness_rl,
                req.project,
                steps=req.steps,
            )
        else:
            prop = await asyncio.to_thread(
                state.evolution_manager.run_rsi,
                req.project,
                generations=req.generations,
                candidates=req.candidates,
            )
    except MemoryBudgetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {
        "ok": True,
        "proposal": prop.model_dump(mode="json"),
    }


@router.post("/api/v1/evolution/proposals/{proposal_id}/{action}")
async def act_on_proposal(
    request: Request,
    proposal_id: str,
    action: str,
) -> dict[str, Any]:
    state = _state(request)
    if action not in {"approve", "reject", "rollback"}:
        raise HTTPException(status_code=404, detail=f"Unsupported proposal action: {action}")
    try:
        if action == "approve":
            prop = await asyncio.to_thread(
                state.evolution_manager.approve_proposal, proposal_id
            )
        elif action == "reject":
            prop = await asyncio.to_thread(
                state.evolution_manager.reject_proposal, proposal_id
            )
        else:
            prop = await asyncio.to_thread(
                state.evolution_manager.rollback_proposal, proposal_id
            )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return prop.model_dump(mode="json")
