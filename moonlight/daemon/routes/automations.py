"""Scheduled Automations REST API routes (CRUD, presets, cron preview, manual run, and history)."""

from __future__ import annotations

import os
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from moonlight.automations.cron import compute_next_run_iso, describe_schedule, preview_next_runs
from moonlight.automations.scheduler import AUTOMATION_PRESETS
from moonlight.daemon.state import DaemonState

router = APIRouter()


def _state(request: Request) -> DaemonState:
    return request.app.state.daemon


class CreateAutomationReq(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    enabled: bool = True
    schedule_kind: Literal["cron", "interval", "once"] = "cron"
    cron_expr: str = ""
    interval_minutes: int | None = None
    run_at: str | None = None
    action_kind: Literal["agent_prompt", "cli_dispatch", "capability_check"] = "agent_prompt"
    prompt: str = ""
    cwd: str | None = None
    engine: Literal["deepagents", "native"] = "deepagents"
    mode: Literal["plan", "accept-edits", "auto"] = "accept-edits"
    model_override: str | None = None
    cli_name: str = ""
    cli_args: list[str] = Field(default_factory=list)
    reuse_session: bool = False
    max_runs: int | None = None


class UpdateAutomationReq(BaseModel):
    name: str | None = None
    description: str | None = None
    enabled: bool | None = None
    schedule_kind: Literal["cron", "interval", "once"] | None = None
    cron_expr: str | None = None
    interval_minutes: int | None = None
    run_at: str | None = None
    action_kind: Literal["agent_prompt", "cli_dispatch", "capability_check"] | None = None
    prompt: str | None = None
    cwd: str | None = None
    engine: Literal["deepagents", "native"] | None = None
    mode: Literal["plan", "accept-edits", "auto"] | None = None
    model_override: str | None = None
    cli_name: str | None = None
    cli_args: list[str] | None = None
    reuse_session: bool | None = None
    max_runs: int | None = None


class PreviewScheduleReq(BaseModel):
    schedule_kind: Literal["cron", "interval", "once"] = "cron"
    cron_expr: str = ""
    interval_minutes: int | None = None
    run_at: str | None = None
    count: int = Field(default=3, ge=1, le=10)


class RunAutomationReq(BaseModel):
    wait: bool = False


def _normalize_cwd(raw: str | None) -> str:
    val = (raw or os.getcwd()).strip()
    if val.startswith("~"):
        val = os.path.expanduser(val)
    if os.path.isdir(val):
        val = os.path.realpath(val)
    return val


@router.get("/api/v1/automations")
async def list_automations(
    request: Request,
    enabled_only: bool = False,
) -> dict[str, Any]:
    state = _state(request)
    items = [
        state.automation_scheduler.to_dto(rec)
        for rec in state.storage.list_automations(enabled_only=enabled_only)
    ]
    recent_runs = [
        r.model_dump(mode="json") for r in state.storage.list_automation_runs(limit=25)
    ]
    return {
        "scheduler": state.automation_scheduler.status_snapshot(),
        "automations": items,
        "recent_runs": recent_runs,
    }


@router.get("/api/v1/automations/presets")
async def list_automation_presets() -> dict[str, Any]:
    presets = []
    for p in AUTOMATION_PRESETS:
        item = dict(p)
        item["schedule_label"] = describe_schedule(
            schedule_kind=item["schedule_kind"],
            cron_expr=item.get("cron_expr", ""),
            interval_minutes=item.get("interval_minutes"),
            run_at=item.get("run_at"),
        )
        presets.append(item)
    return {"presets": presets}


@router.post("/api/v1/automations/preview")
async def preview_automation_schedule(req: PreviewScheduleReq) -> dict[str, Any]:
    try:
        next_runs = preview_next_runs(
            schedule_kind=req.schedule_kind,
            cron_expr=req.cron_expr,
            interval_minutes=req.interval_minutes,
            run_at=req.run_at,
            count=req.count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "schedule_label": describe_schedule(
            schedule_kind=req.schedule_kind,
            cron_expr=req.cron_expr,
            interval_minutes=req.interval_minutes,
            run_at=req.run_at,
        ),
        "next_runs": next_runs,
    }


@router.post("/api/v1/automations")
async def create_automation(request: Request, req: CreateAutomationReq) -> dict[str, Any]:
    state = _state(request)
    if req.action_kind == "agent_prompt" and not req.prompt.strip():
        raise HTTPException(status_code=400, detail="prompt is required for agent_prompt automations")
    if req.action_kind == "cli_dispatch" and not req.cli_name.strip():
        raise HTTPException(status_code=400, detail="cli_name is required for cli_dispatch automations")
    if req.max_runs is not None and req.max_runs < 1:
        raise HTTPException(status_code=400, detail="max_runs must be >= 1")

    try:
        # Always validate schedule even when initially disabled
        validated_next = compute_next_run_iso(
            schedule_kind=req.schedule_kind,
            cron_expr=req.cron_expr,
            interval_minutes=req.interval_minutes,
            run_at=req.run_at,
            enabled=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    rec = state.storage.create_automation(
        name=req.name.strip(),
        description=req.description.strip(),
        enabled=req.enabled,
        schedule_kind=req.schedule_kind,
        cron_expr=req.cron_expr.strip(),
        interval_minutes=req.interval_minutes,
        run_at=req.run_at,
        action_kind=req.action_kind,
        prompt=req.prompt,
        cwd=_normalize_cwd(req.cwd),
        engine=req.engine,
        mode=req.mode,
        model_override=req.model_override,
        cli_name=req.cli_name.strip(),
        cli_args=list(req.cli_args),
        reuse_session=req.reuse_session,
        max_runs=req.max_runs,
        next_run_at=validated_next if req.enabled else None,
    )
    return state.automation_scheduler.to_dto(rec)


@router.get("/api/v1/automations/{automation_id}")
async def get_automation(request: Request, automation_id: str) -> dict[str, Any]:
    state = _state(request)
    rec = state.storage.get_automation(automation_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Automation not found: {automation_id}")
    runs = [
        r.model_dump(mode="json")
        for r in state.storage.list_automation_runs(automation_id, limit=50)
    ]
    return {
        "automation": state.automation_scheduler.to_dto(rec),
        "runs": runs,
    }


@router.patch("/api/v1/automations/{automation_id}")
async def update_automation(
    request: Request,
    automation_id: str,
    req: UpdateAutomationReq,
) -> dict[str, Any]:
    state = _state(request)
    existing = state.storage.get_automation(automation_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Automation not found: {automation_id}")

    fields: dict[str, Any] = {}
    for key in req.model_fields_set:
        val = getattr(req, key)
        if key == "cwd" and val is not None:
            fields["cwd"] = _normalize_cwd(val)
        elif key == "name" and val is not None:
            cleaned = val.strip()
            if not cleaned:
                raise HTTPException(status_code=400, detail="name must not be empty")
            fields["name"] = cleaned
        else:
            fields[key] = val

    next_kind = fields.get("schedule_kind", existing.schedule_kind)
    next_cron = fields.get("cron_expr", existing.cron_expr)
    next_interval = fields.get("interval_minutes", existing.interval_minutes)
    next_run_at_spec = fields.get("run_at", existing.run_at)
    next_enabled = fields.get("enabled", existing.enabled)

    schedule_touched = any(
        k in fields for k in ("schedule_kind", "cron_expr", "interval_minutes", "run_at", "enabled")
    )
    if schedule_touched:
        try:
            validated_next = compute_next_run_iso(
                schedule_kind=next_kind,
                cron_expr=next_cron,
                interval_minutes=next_interval,
                run_at=next_run_at_spec,
                enabled=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        fields["next_run_at"] = validated_next if next_enabled else None

    updated = state.storage.update_automation(automation_id, **fields)
    assert updated is not None
    return state.automation_scheduler.to_dto(updated)


@router.delete("/api/v1/automations/{automation_id}")
async def delete_automation(request: Request, automation_id: str) -> dict[str, Any]:
    state = _state(request)
    deleted = state.storage.delete_automation(automation_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Automation not found: {automation_id}")
    return {"ok": True}


@router.post("/api/v1/automations/{automation_id}/run")
async def run_automation_now(
    request: Request,
    automation_id: str,
    req: RunAutomationReq | None = None,
) -> dict[str, Any]:
    state = _state(request)
    wait = bool(req.wait) if req is not None else False
    try:
        run = await state.automation_scheduler.trigger_now(automation_id, wait=wait)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "ok": True,
        "run": run.model_dump(mode="json"),
    }


@router.get("/api/v1/automations/{automation_id}/runs")
async def list_automation_runs(
    request: Request,
    automation_id: str,
    limit: int = 50,
) -> list[dict[str, Any]]:
    state = _state(request)
    if state.storage.get_automation(automation_id) is None:
        raise HTTPException(status_code=404, detail=f"Automation not found: {automation_id}")
    return [
        r.model_dump(mode="json")
        for r in state.storage.list_automation_runs(automation_id, limit=max(1, min(limit, 200)))
    ]
