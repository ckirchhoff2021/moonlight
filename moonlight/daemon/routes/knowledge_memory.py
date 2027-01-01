"""Obsidian Knowledge Base (4-layer progressive retrieval + daily journal) and Memory CRUD routes."""

from __future__ import annotations

import inspect
import mimetypes
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from moonlight.config import KBMountConfig
from moonlight.daemon.state import DaemonState
from moonlight.knowledge.journal import append_daily, write_note

router = APIRouter()


def _state(request: Request) -> DaemonState:
    return request.app.state.daemon


class KBMountReq(BaseModel):
    name: str
    path: str
    vault_id: str = ""
    index_file: str = "research/索引.md"
    daily_dir: str = "daily"
    daily_template: str = "templates/日记模板.md"
    is_default: bool = False


class KBSearchReq(BaseModel):
    query: str
    mount: str | None = None
    top_k: int = 10


class KBReindexReq(BaseModel):
    mount: str | None = None
    force: bool = False


class KBDailyReq(BaseModel):
    entry: str
    section: str = "done"
    date: str | None = None
    mount: str | None = None


class KBNoteReq(BaseModel):
    rel_path: str
    title: str
    category: str = "research"
    body: str = ""
    tags: list[str] = Field(default_factory=list)
    mount: str | None = None


class MemoryCreateReq(BaseModel):
    layer: str = "episodic"
    title: str
    content: str
    scope_cwd: str | None = None
    source_session_id: str | None = None
    confidence: float = 0.85
    pinned: bool = False


def _validate_rel_path(path: str) -> str:
    if "\x00" in path:
        raise HTTPException(status_code=422, detail="Path must not contain null bytes")
    return path


class MemoryUpdateReq(BaseModel):
    title: str | None = None
    content: str | None = None
    layer: str | None = None
    scope_cwd: str | None = None
    pinned: bool | None = None


# ------------------------------------------------------------------
# Knowledge Base
# ------------------------------------------------------------------


@router.get("/api/v1/kb/mounts")
async def list_kb_mounts(request: Request) -> list[dict[str, Any]]:
    state = _state(request)
    return [m.model_dump(mode="json") for m in state.kb_engine.list_mounts()]


@router.post("/api/v1/kb/mounts")
async def add_kb_mount(request: Request, req: KBMountReq) -> dict[str, Any]:
    state = _state(request)
    mount = KBMountConfig(**req.model_dump())
    added = state.kb_engine.add_mount(mount, persist=True)
    return added.model_dump(mode="json")


@router.get("/api/v1/kb/index")
async def get_kb_index(request: Request, mount: str | None = None) -> dict[str, Any]:
    state = _state(request)
    try:
        return state.kb_engine.get_index(mount_name=mount)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/api/v1/kb/search")
async def search_kb(request: Request, req: KBSearchReq) -> dict[str, Any]:
    state = _state(request)
    try:
        return state.kb_engine.search(req.query, mount_name=req.mount, top_k=req.top_k)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/v1/kb/read")
async def read_kb_note(
    request: Request,
    path: str,
    start_line: int | None = None,
    end_line: int | None = None,
    heading: str | None = None,
    mount: str | None = None,
) -> dict[str, Any]:
    state = _state(request)
    _validate_rel_path(path)
    try:
        return state.kb_engine.read_section(
            path,
            start_line=start_line,
            end_line=end_line,
            heading=heading,
            mount_name=mount,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/v1/kb/asset")
async def get_kb_asset(
    request: Request,
    path: str,
    note_path: str | None = None,
    mount: str | None = None,
) -> FileResponse:
    """Serve an image or media asset referenced by an Obsidian Knowledge Base note."""
    state = _state(request)
    _validate_rel_path(path)
    if note_path:
        _validate_rel_path(note_path)
    try:
        target = state.kb_engine.resolve_asset(path, note_path=note_path, mount_name=mount)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(path=str(target), media_type=media_type, filename=target.name)


@router.post("/api/v1/kb/reindex")
async def reindex_kb(
    request: Request,
    req: Annotated[KBReindexReq, Body(default_factory=KBReindexReq)],
) -> dict[str, Any]:
    state = _state(request)
    try:
        res = state.kb_engine.reindex(mount_name=req.mount, force=req.force)
        return {"ok": True, **res}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/v1/kb/daily")
async def append_kb_daily(request: Request, req: KBDailyReq) -> dict[str, Any]:
    state = _state(request)
    try:
        return append_daily(
            state.kb_engine,
            req.entry,
            section=req.section,
            date=req.date,
            mount_name=req.mount,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/api/v1/kb/notes")
async def create_kb_note(request: Request, req: KBNoteReq) -> dict[str, Any]:
    state = _state(request)
    _validate_rel_path(req.rel_path)
    try:
        return write_note(
            state.kb_engine,
            req.rel_path,
            title=req.title,
            category=req.category,
            body=req.body,
            tags=req.tags,
            mount_name=req.mount,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


# ------------------------------------------------------------------
# Memories
# ------------------------------------------------------------------


@router.get("/api/v1/memories")
async def list_memories(
    request: Request,
    layer: str | None = None,
    query: str | None = None,
    cwd: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    state = _state(request)
    if query and query.strip():
        res = state.memory_manager.search(
            query.strip(),
            layer=layer,
            scope_cwd=cwd,
            top_k=min(limit, 50),
            record_hits=False,
        )
        return list(res.get("items", []))
    recs = state.memory_manager.list(layer=layer, scope_cwd=cwd, limit=limit)
    return [r.model_dump(mode="json", exclude={"embedding_blob"}) for r in recs]


@router.post("/api/v1/memories")
async def create_memory(request: Request, req: MemoryCreateReq) -> dict[str, Any]:
    state = _state(request)
    rec = state.memory_manager.add(
        layer=req.layer,
        title=req.title,
        content=req.content,
        scope_cwd=req.scope_cwd or "",
        source_session_id=req.source_session_id,
        confidence=req.confidence,
        pinned=req.pinned,
    )
    return rec.model_dump(mode="json", exclude={"embedding_blob"})


@router.patch("/api/v1/memories/{memory_id}")
async def update_memory(
    request: Request,
    memory_id: str,
    req: MemoryUpdateReq,
) -> dict[str, Any]:
    state = _state(request)
    update_kwargs: dict[str, Any] = {
        "title": req.title,
        "content": req.content,
        "layer": req.layer,
        "pinned": req.pinned,
    }
    if (
        req.scope_cwd is not None
        and "scope_cwd" in inspect.signature(state.memory_manager.update).parameters
    ):
        update_kwargs["scope_cwd"] = req.scope_cwd
    rec = state.memory_manager.update(memory_id, **update_kwargs)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Memory not found: {memory_id}")
    return rec.model_dump(mode="json", exclude={"embedding_blob"})


@router.delete("/api/v1/memories/{memory_id}")
async def delete_memory(request: Request, memory_id: str) -> dict[str, Any]:
    state = _state(request)
    deleted = state.memory_manager.delete(memory_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Memory not found: {memory_id}")
    return {"ok": True}


@router.post("/api/v1/memories/{memory_id}/export-kb")
async def export_memory_to_kb(
    request: Request,
    memory_id: str,
    body: Annotated[dict[str, Any], Body(default_factory=dict)],
) -> dict[str, Any]:
    state = _state(request)
    rel_path = body.get("rel_path")
    if isinstance(rel_path, str):
        _validate_rel_path(rel_path)
    try:
        return state.memory_manager.export_to_kb(
            memory_id,
            rel_path=rel_path,
            category=str(body.get("category") or "memory-archive"),
            mount_name=body.get("mount"),
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
