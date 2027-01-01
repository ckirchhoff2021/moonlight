"""System, health, doctor, memory telemetry, and config routes."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Request

from moonlight.capabilities.doctor import run_doctor
from moonlight.config import MoonlightConfig, save_config
from moonlight.daemon.state import DaemonState

router = APIRouter()


def _state(request: Request) -> DaemonState:
    return request.app.state.daemon


@router.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "status": "ok", "version": "0.1.0"}


@router.get("/api/v1/doctor")
async def get_doctor(request: Request, probe_clis: bool = True) -> dict[str, Any]:
    state = _state(request)
    report = run_doctor(
        paths=state.paths,
        config=state.config,
        probe_clis=probe_clis,
    )
    return report.model_dump(mode="json")


@router.get("/api/v1/system/memory")
async def get_system_memory(request: Request) -> dict[str, Any]:
    state = _state(request)
    mem = state.supervisor.get_memory_status()
    active_services = [
        svc.id
        for svc in state.supervisor.list_services()
        if svc.loaded or svc.status == "starting"
    ]
    return {
        "total_gb": mem.total_gb,
        "used_gb": mem.used_gb,
        "available_gb": mem.available_gb,
        "percent": mem.percent,
        "local_models_budget_gb": mem.budget_gb,
        "active_local_models_gb": mem.active_loaded_gb,
        "active_services": active_services,
    }


@router.get("/api/v1/config")
async def get_config(request: Request) -> dict[str, Any]:
    state = _state(request)
    return state.config.model_dump(mode="json")


@router.put("/api/v1/config")
async def update_config(
    request: Request,
    patch: Annotated[dict[str, Any], Body(...)],
) -> dict[str, Any]:
    state = _state(request)
    current = state.config.model_dump(mode="json")
    for key, val in patch.items():
        if key in {"api_key", "secret", "password", "token"}:
            continue
        if isinstance(val, dict) and isinstance(current.get(key), dict) and key in {
            "daemon",
            "runtime",
            "memory_budget",
        }:
            merged_sub = dict(current[key])
            merged_sub.update(val)
            current[key] = merged_sub
        else:
            current[key] = val

    try:
        updated = MoonlightConfig(**current)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    save_config(updated, paths=state.paths)
    state.config = updated
    state.router.config = updated
    state.supervisor.config = updated
    state.supervisor.memory_guard.budget_gb = updated.memory_budget.local_models_memory_budget_gb
    state.task_runner.config = updated
    state.mcp_bridge.config = updated
    state.skills_scanner.config = updated
    state.skills_scanner.research_cli_root = updated.research_cli_root
    state.studios_manager.config = updated
    state.studios_manager.research_cli_root = updated.research_cli_root
    state.kb_engine.config = updated
    state.memory_manager.config = updated
    state.evolution_manager.config = updated
    state.evolution_manager.l1.config = updated
    state.evolution_manager.l2.config = updated
    state.evolution_manager.rsi.config = updated
    state.evolution_manager.harness_rl.config = updated
    state.tester.config = updated
    for eng in state.engines.values():
        if hasattr(eng, "config"):
            eng.config = updated  # type: ignore[attr-defined]
    if hasattr(state.storage, "_secret_provider"):
        state.storage._secret_provider = lambda: state.config.get_secret_values(paths=state.paths)
    return updated.model_dump(mode="json")
