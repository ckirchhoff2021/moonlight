"""Provider management (secret-safe) and role-based model routing endpoints."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from moonlight.config import (
    ALL_ROLES,
    WHITELISTED_ENV_KEYS,
    ProviderConfig,
    RoleRouteConfig,
    _read_dotenv_readonly,
    default_providers,
    mask_secret_preview,
    save_config,
    set_env_secret,
)
from moonlight.daemon.state import DaemonState

router = APIRouter()


def _state(request: Request) -> DaemonState:
    return request.app.state.daemon


def _provider_to_dto(state: DaemonState, pid: str, prov: ProviderConfig) -> dict[str, Any]:
    raw_key = state.config.provider_api_key(pid, paths=state.paths)
    return {
        "id": prov.id,
        "kind": prov.kind,
        "display_name": prov.display_name,
        "base_url": prov.base_url,
        "api_key_env": prov.api_key_env,
        "has_key": bool(raw_key),
        "api_key_preview": mask_secret_preview(raw_key),
        "default_model": prov.default_model,
        "models": list(prov.models),
        "enabled": prov.enabled,
        "source": prov.source,
    }


class ProviderWriteReq(BaseModel):
    id: str
    kind: str = "openai_compat"
    display_name: str = ""
    base_url: str = ""
    api_key_env: str = ""
    default_model: str = ""
    models: list[str] = Field(default_factory=list)
    enabled: bool = True
    api_key: str | None = None


class BulkProvidersReq(BaseModel):
    providers: list[ProviderWriteReq]


def _save_single_provider(state: DaemonState, req: ProviderWriteReq) -> dict[str, Any]:
    existing = state.config.providers.get(req.id)
    api_key_env = req.api_key_env or (existing.api_key_env if existing else "")
    if req.api_key:
        if not api_key_env:
            safe_id = "".join(c if c.isalnum() else "_" for c in req.id.upper()).strip("_")
            api_key_env = f"{safe_id or 'CUSTOM'}_API_KEY"
        try:
            set_env_secret(api_key_env, req.api_key, paths=state.paths)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    models = list(req.models)
    if req.default_model and req.default_model not in models:
        models.insert(0, req.default_model)

    try:
        prov = ProviderConfig(
            id=req.id,
            kind=req.kind,  # type: ignore[arg-type]
            display_name=req.display_name or (existing.display_name if existing else req.id),
            base_url=req.base_url,
            api_key_env=api_key_env,
            default_model=req.default_model or (models[0] if models else ""),
            models=models,
            enabled=req.enabled,
        )
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    state.config.providers[req.id] = prov
    save_config(state.config, paths=state.paths)
    return _provider_to_dto(state, req.id, prov)


@router.get("/api/v1/providers")
async def list_providers(request: Request) -> list[dict[str, Any]]:
    state = _state(request)
    return [
        _provider_to_dto(state, pid, prov)
        for pid, prov in state.config.providers.items()
    ]


@router.post("/api/v1/providers")
async def upsert_provider(request: Request, req: ProviderWriteReq) -> dict[str, Any]:
    state = _state(request)
    return _save_single_provider(state, req)


@router.put("/api/v1/providers")
async def update_providers_bulk(
    request: Request,
    req: BulkProvidersReq,
) -> list[dict[str, Any]]:
    state = _state(request)
    return [_save_single_provider(state, item) for item in req.providers]


@router.put("/api/v1/providers/{provider_id}")
async def update_provider(
    request: Request,
    provider_id: str,
    patch: Annotated[dict[str, Any], Body(...)],
) -> dict[str, Any]:
    state = _state(request)
    existing = state.config.providers.get(provider_id)
    base = existing.model_dump() if existing else {"id": provider_id, "display_name": provider_id}
    for k, v in patch.items():
        if k != "id":
            base[k] = v
    base["id"] = provider_id
    try:
        req = ProviderWriteReq(**base)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _save_single_provider(state, req)


@router.delete("/api/v1/providers/{provider_id}")
async def delete_provider(request: Request, provider_id: str) -> dict[str, Any]:
    state = _state(request)
    if provider_id not in state.config.providers:
        raise HTTPException(status_code=404, detail=f"Provider not found: {provider_id}")
    state.config.providers.pop(provider_id, None)
    save_config(state.config, paths=state.paths)
    return {"ok": True}


@router.post("/api/v1/providers/{provider_id}/test")
async def test_provider(request: Request, provider_id: str) -> dict[str, Any]:
    state = _state(request)
    if provider_id not in state.config.providers:
        raise HTTPException(status_code=404, detail=f"Provider not found: {provider_id}")
    res = await state.router.test_provider_connection(provider_id)
    return {
        "ok": res.ok,
        "latency_ms": res.latency_ms,
        "ttft_ms": res.ttft_ms,
        "models": res.models,
        "error": res.error or None,
    }


@router.post("/api/v1/providers/import-env")
async def import_env_providers(request: Request) -> dict[str, Any]:
    state = _state(request)
    rc_env_path = state.config.research_cli_root.expanduser() / ".env"
    rc_env = _read_dotenv_readonly(rc_env_path)
    existing_local = _read_dotenv_readonly(state.paths.env_file)

    imported: list[str] = []
    for key in sorted(WHITELISTED_ENV_KEYS):
        val = rc_env.get(key)
        if not val:
            continue
        if key not in existing_local or not existing_local[key]:
            set_env_secret(key, val, paths=state.paths)
            imported.append(key)

    env_map, _ = state.config.resolve_env_all(paths=state.paths)
    refreshed_defaults = default_providers(env_map)
    for pid, def_prov in refreshed_defaults.items():
        if pid not in state.config.providers:
            state.config.providers[pid] = def_prov
        else:
            cur = state.config.providers[pid]
            if not cur.base_url and def_prov.base_url:
                cur.base_url = def_prov.base_url
            if not cur.default_model and def_prov.default_model:
                cur.default_model = def_prov.default_model
    save_config(state.config, paths=state.paths)

    providers = [
        _provider_to_dto(state, pid, prov)
        for pid, prov in state.config.providers.items()
    ]
    return {"ok": True, "imported": imported, "providers": providers}


@router.get("/api/v1/routing")
async def get_routing(request: Request) -> dict[str, Any]:
    state = _state(request)
    return {
        role: route.model_dump(mode="json")
        for role, route in state.config.routing.items()
    }


@router.put("/api/v1/routing")
async def update_routing(
    request: Request,
    payload: Annotated[dict[str, Any], Body(...)],
) -> dict[str, Any]:
    state = _state(request)
    for role, route_data in payload.items():
        if role not in ALL_ROLES:
            raise HTTPException(status_code=422, detail=f"Unknown routing role: {role}")
        if not isinstance(route_data, dict):
            raise HTTPException(status_code=422, detail=f"Invalid route payload for {role}")
        state.config.routing[role] = RoleRouteConfig(**route_data)  # type: ignore[index]
    save_config(state.config, paths=state.paths)
    return {
        role: route.model_dump(mode="json")
        for role, route in state.config.routing.items()
    }
