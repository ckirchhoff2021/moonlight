"""OpenAI-compatible /v1/models and /v1/chat/completions endpoints."""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from moonlight.config import redact_secrets
from moonlight.daemon.state import DaemonState
from moonlight.events import EventType
from moonlight.runtime.engine import TurnContext

router = APIRouter()


def _state(request: Request) -> DaemonState:
    return request.app.state.daemon


class ChatMessageIn(BaseModel):
    role: str
    content: Any = ""


class ChatCompletionsReq(BaseModel):
    model: str = "moonlight/brain"
    messages: list[ChatMessageIn] = Field(default_factory=list)
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    engine: Literal["deepagents", "native"] | None = None
    mode: Literal["plan", "accept-edits", "auto"] | None = None


def _flatten_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return str(content or "")


def _resolve_model_override(model: str) -> str | None:
    cleaned = model.strip()
    if not cleaned or cleaned in {"moonlight", "moonlight/brain", "brain", "default"}:
        return None
    if cleaned.startswith("moonlight/"):
        sub = cleaned[len("moonlight/") :]
        if sub in {"brain", "lite", "optimizer", "vision"}:
            return None
        return sub
    return cleaned


@router.get("/v1/models")
async def list_openai_models(request: Request) -> dict[str, Any]:
    state = _state(request)
    created = int(time.time())
    models: list[dict[str, Any]] = [
        {
            "id": "moonlight/brain",
            "object": "model",
            "created": created,
            "owned_by": "moonlight",
        }
    ]
    seen = {"moonlight/brain"}
    for pid, prov in state.config.providers.items():
        if not prov.enabled:
            continue
        for m in prov.models or ([prov.default_model] if prov.default_model else []):
            mid = f"{pid}/{m}"
            if mid not in seen:
                seen.add(mid)
                models.append(
                    {
                        "id": mid,
                        "object": "model",
                        "created": created,
                        "owned_by": pid,
                    }
                )
    return {"object": "list", "data": models}


@router.post("/v1/chat/completions")
async def chat_completions(request: Request, req: ChatCompletionsReq) -> Any:
    state = _state(request)
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())

    system_parts: list[str] = []
    history: list[dict[str, Any]] = []
    for msg in req.messages:
        txt = _flatten_content(msg.content)
        if msg.role == "system":
            system_parts.append(txt)
        else:
            history.append({"role": msg.role, "content": txt})

    user_message = history.pop()["content"] if history else ""

    engine = state.get_engine(req.engine or state.config.runtime.default_engine)
    ctx = TurnContext(
        session_id=f"openai_{uuid.uuid4().hex[:12]}",
        turn_id=uuid.uuid4().hex,
        user_message=user_message,
        cwd=Path(os.getcwd()),
        mode=req.mode or "plan",
        model_override=_resolve_model_override(req.model),
        system_prompt="\n\n".join(system_parts),
        history=history,
        max_turns=state.config.runtime.max_turns,
    )

    secrets = state.config.get_secret_values(paths=state.paths)

    if not req.stream:
        text_parts: list[str] = []
        usage: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        try:
            async for ev in engine.run_turn(ctx):
                if ev.type == EventType.ASSISTANT_TEXT_DELTA:
                    delta = str(ev.data.get("delta") or ev.data.get("text") or "")
                    if delta:
                        text_parts.append(delta)
                elif ev.type == EventType.TURN_COMPLETED:
                    if not text_parts and ev.data.get("text"):
                        text_parts.append(str(ev.data["text"]))
                    if isinstance(ev.data.get("usage"), dict):
                        u = ev.data["usage"]
                        usage = {
                            "prompt_tokens": int(u.get("prompt_tokens", 0)),
                            "completion_tokens": int(u.get("completion_tokens", 0)),
                            "total_tokens": int(u.get("total_tokens", 0)),
                        }
                elif ev.type == EventType.TURN_FAILED:
                    err = redact_secrets(str(ev.data.get("error") or "Agent turn failed"), secrets)
                    text_parts.append(f"Error: {err}")
        except Exception as exc:  # noqa: BLE001
            safe_err = redact_secrets(str(exc), secrets)
            return JSONResponse(
                status_code=500,
                content={"error": {"message": safe_err, "type": "server_error"}},
            )

        return {
            "id": completion_id,
            "object": "chat.completion",
            "created": created,
            "model": req.model,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": redact_secrets("".join(text_parts), secrets),
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": usage,
        }

    async def _sse_chunks() -> AsyncIterator[str]:
        role_chunk = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": req.model,
            "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(role_chunk, ensure_ascii=False)}\n\n"

        emitted_any_text = False
        try:
            async for ev in engine.run_turn(ctx):
                if ev.type == EventType.ASSISTANT_TEXT_DELTA:
                    delta = redact_secrets(
                        str(ev.data.get("delta") or ev.data.get("text") or ""),
                        secrets,
                    )
                    if delta:
                        emitted_any_text = True
                        chunk = {
                            "id": completion_id,
                            "object": "chat.completion.chunk",
                            "created": created,
                            "model": req.model,
                            "choices": [{"index": 0, "delta": {"content": delta}, "finish_reason": None}],
                        }
                        yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                elif ev.type == EventType.TURN_COMPLETED and not emitted_any_text and ev.data.get("text"):
                    txt = redact_secrets(str(ev.data["text"]), secrets)
                    chunk = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": req.model,
                        "choices": [{"index": 0, "delta": {"content": txt}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                elif ev.type == EventType.TURN_FAILED and ev.data.get("error"):
                    err_txt = redact_secrets(str(ev.data["error"]), secrets)
                    err_chunk = {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": req.model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"content": f"\n[Error: {err_txt}]"},
                                "finish_reason": None,
                            }
                        ],
                    }
                    yield f"data: {json.dumps(err_chunk, ensure_ascii=False)}\n\n"
        except Exception as exc:  # noqa: BLE001
            err_txt = redact_secrets(str(exc), secrets)
            err_chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": req.model,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": f"\n[Error: {err_txt}]"},
                        "finish_reason": None,
                    }
                ],
            }
            yield f"data: {json.dumps(err_chunk, ensure_ascii=False)}\n\n"

        stop_chunk = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": req.model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
        yield f"data: {json.dumps(stop_chunk, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        _sse_chunks(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
