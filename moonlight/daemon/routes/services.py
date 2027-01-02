"""Local offline inference Service Supervisor routes."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from moonlight.config import ensure_home_dirs
from moonlight.daemon.state import DaemonState
from moonlight.services.direct_invoke import (
    DirectInvokeRequest,
    invoke_offline_service,
    save_offline_input_upload,
)
from moonlight.services.memory_guard import MemoryBudgetError

router = APIRouter()
_SENSEVOICE_TAG_RE = re.compile(r"<\|[^|>]+\|>")


def _state(request: Request) -> DaemonState:
    return request.app.state.daemon


@router.get("/api/v1/services")
async def list_services(request: Request) -> list[dict[str, Any]]:
    state = _state(request)
    return [svc.model_dump(mode="json") for svc in state.supervisor.list_services()]


@router.post("/api/v1/services/upload-input")
async def upload_offline_input(
    request: Request,
    file: UploadFile = File(...),  # noqa: B008
) -> dict[str, Any]:
    """Upload a local audio/image sample for direct offline testing (STT/TTS/mflux img2img)."""
    state = _state(request)
    ensure_home_dirs(state.paths)
    data = await file.read()
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds 50MB limit")
    return save_offline_input_upload(
        state.paths.attachments_dir,
        filename=file.filename or "upload.bin",
        content=data,
        mime_type=file.content_type or "application/octet-stream",
    )


@router.post("/api/v1/services/stt/transcribe")
async def transcribe_voice_input(
    request: Request,
    audio: UploadFile = File(...),  # noqa: B008
    language: str = Form("auto"),
    execution_mode: Literal["auto", "code", "service"] = Form("auto"),
) -> dict[str, Any]:
    """Transcribe browser/desktop microphone audio via local SenseVoiceSmall (resident :8101 or direct code)."""
    state = _state(request)
    data = await audio.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty audio payload")
    if len(data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Audio exceeds 25MB limit")

    raw_suffix = Path(audio.filename or "voice.wav").suffix.lower()
    suffix = raw_suffix if raw_suffix in {".wav", ".mp3", ".m4a", ".webm", ".ogg", ".flac"} else ".wav"

    with tempfile.TemporaryDirectory(prefix="moonlight_voice_") as tmp_dir:
        audio_path = Path(tmp_dir) / f"input{suffix}"
        audio_path.write_bytes(data)

        try:
            result = await invoke_offline_service(
                "stt",
                instruction=str(audio_path),
                params={
                    "audio_path": str(audio_path),
                    "language": language or "auto",
                    "use_itn": True,
                },
                execution_mode=execution_mode,
                supervisor=state.supervisor,
                config=state.config,
                paths=state.paths,
                storage=state.storage,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except MemoryBudgetError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    if not result.ok:
        raise HTTPException(
            status_code=502,
            detail=result.error or "SenseVoice transcription failed",
        )

    cleaned_text = _SENSEVOICE_TAG_RE.sub("", result.output_text or "").strip()
    return {
        "ok": True,
        "text": cleaned_text,
        "raw_text": result.output_text or "",
        "language": result.metrics.get("language") or result.data.get("language") or language,
        "emotion": result.metrics.get("emotion") or result.data.get("emotion") or "neutral",
        "execution_mode": result.execution_mode,
        "latency_ms": result.latency_ms,
    }


@router.post("/api/v1/services/{service_id}/invoke")
async def invoke_service_directly(
    request: Request,
    service_id: str,
    req: DirectInvokeRequest,
) -> dict[str, Any]:
    """Directly invoke an offline inference service with user instruction (no LLM tool calling)."""
    state = _state(request)
    try:
        result = await invoke_offline_service(
            service_id,
            instruction=req.instruction,
            params=req.params,
            execution_mode=req.execution_mode,
            supervisor=state.supervisor,
            config=state.config,
            paths=state.paths,
            storage=state.storage,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except MemoryBudgetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return result.model_dump(mode="json")


@router.post("/api/v1/services/{service_id}/{action}")
async def service_action(
    request: Request,
    service_id: str,
    action: str,
) -> dict[str, Any]:
    state = _state(request)
    if action not in {"start", "stop", "preload", "unload"}:
        raise HTTPException(status_code=404, detail=f"Unsupported service action: {action}")

    try:
        if action == "start":
            dto = await state.supervisor.start(service_id)
        elif action == "stop":
            dto = await state.supervisor.stop(service_id)
        elif action == "preload":
            dto = await state.supervisor.preload(service_id)
        else:
            dto = await state.supervisor.unload(service_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except MemoryBudgetError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return dto.model_dump(mode="json")


@router.get("/api/v1/services/{service_id}/logs")
async def get_service_logs(
    request: Request,
    service_id: str,
    lines: int = 200,
) -> dict[str, Any]:
    state = _state(request)
    try:
        logs = state.supervisor.get_logs(service_id, tail=lines)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "id": service_id,
        "logs": logs,
        "lines": logs.splitlines(),
    }
