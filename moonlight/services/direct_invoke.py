"""Direct offline service invocation without routing through any cloud LLM or Agent tool loop."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from moonlight.config import MoonlightConfig, MoonlightPaths, redact_secrets
from moonlight.services.code_runner import RESULT_END, RESULT_START
from moonlight.services.supervisor import ServiceSupervisor
from moonlight.storage.db import Storage
from moonlight.tools.offline import (
    local_embed,
    local_forecast,
    local_image_gen,
    local_stt,
    local_tts,
)

ExecutionMode = Literal["code", "auto", "service"]
CodeRunnerFn = Callable[[str, Path, dict[str, Any]], Awaitable[dict[str, Any]]]


class DirectInvokeRequest(BaseModel):
    """Unified request schema for direct offline inference testing."""

    instruction: str = Field(
        default="",
        description="Primary user instruction / prompt / text / audio path / numeric series.",
    )
    params: dict[str, Any] = Field(
        default_factory=dict,
        description="Optional service-specific parameters (preset, aspect, horizon, documents, etc.).",
    )
    execution_mode: ExecutionMode = Field(
        default="auto",
        description=(
            "'code': zero-deploy one-shot Python inference in isolated venv (no server deployed); "
            "'auto': reuse resident server if already ready, else direct code inference; "
            "'service': deploy/lazy-start resident HTTP server."
        ),
    )


class DirectInvokeResponse(BaseModel):
    """Structured response returned to Web UI and CLI direct offline test panels."""

    ok: bool
    service_id: str
    kind: str  # text | image | audio | embedding | forecast | error
    execution_mode: str = "service"
    latency_ms: float = 0.0
    output_text: str = ""
    output_path: str | None = None
    artifact_id: str | None = None
    media_url: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    data: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return round(dot / (na * nb), 4)


def _parse_numeric_series(raw: Any) -> list[float]:
    if isinstance(raw, list):
        return [float(x) for x in raw]
    text = str(raw or "").strip()
    if not text:
        return []
    tokens = [tok for tok in re.split(r"[\s,;，；\[\]]+", text) if tok]
    values: list[float] = []
    for tok in tokens:
        val = float(tok)
        if not math.isfinite(val):
            raise ValueError(f"Non-finite value in time series: {tok!r}")
        values.append(val)
    return values


def _parse_documents(raw_docs: Any) -> list[str]:
    if raw_docs is None:
        return []
    if isinstance(raw_docs, list):
        return [str(item).strip() for item in raw_docs if str(item).strip()]
    return [line.strip() for line in str(raw_docs).splitlines() if line.strip()]


def _register_media_artifact(
    storage: Storage | None,
    *,
    output_path: str,
    kind: str,
    mime_type: str,
    title: str,
    metadata: dict[str, Any],
) -> tuple[str | None, str | None]:
    if storage is None or not output_path:
        return None, None
    art = storage.create_artifact(
        path=output_path,
        kind=kind,
        mime_type=mime_type,
        title=title[:120],
        metadata=metadata,
    )
    return art.id, f"/api/v1/artifacts/{art.id}/content"


def _moonlight_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _extract_code_runner_result(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
    start_idx = stdout.rfind(RESULT_START)
    end_idx = stdout.rfind(RESULT_END)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        raw_json = stdout[start_idx + len(RESULT_START) : end_idx].strip()
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict):
            return parsed
    err_detail = (stderr or stdout or f"code_runner exited with code {returncode}").strip()
    return {"ok": False, "kind": "error", "error": err_detail[-2000:]}


async def _run_code_subprocess(
    service_id: str,
    python_bin: Path,
    payload: dict[str, Any],
) -> dict[str, Any]:
    if not python_bin.is_file():
        raise FileNotFoundError(
            f"Isolated Python environment for '{service_id}' not found: {python_bin}"
        )
    repo_root = str(_moonlight_repo_root())
    rc_root = str(payload.get("research_cli_root") or "")
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    existing_pp = env.get("PYTHONPATH", "")
    parts = [p for p in (repo_root, rc_root, existing_pp) if p]
    env["PYTHONPATH"] = os.pathsep.join(parts)

    proc = await asyncio.create_subprocess_exec(
        str(python_bin),
        "-m",
        "moonlight.services.code_runner",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=rc_root or repo_root,
        env=env,
    )
    raw_in = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(raw_in), timeout=900.0)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise TimeoutError(f"Direct code inference for '{service_id}' timed out after 900s") from None

    stdout_txt = stdout_b.decode("utf-8", errors="replace")
    stderr_txt = stderr_b.decode("utf-8", errors="replace")
    return _extract_code_runner_result(stdout_txt, stderr_txt, proc.returncode or 0)


async def _invoke_via_direct_code(
    service_id: str,
    instruction: str,
    params: dict[str, Any],
    *,
    supervisor: ServiceSupervisor,
    config: MoonlightConfig,
    paths: MoonlightPaths,
    storage: Storage | None,
    code_runner_fn: CodeRunnerFn | None,
    t0: float,
    secrets: list[str],
) -> DirectInvokeResponse:
    spec = supervisor.registry[service_id]
    runner = code_runner_fn or _run_code_subprocess
    p = dict(params)

    # For TTS direct code inference, auto-transcribe ref_audio via direct STT if ref_text omitted
    if service_id == "tts" and not str(p.get("ref_text") or "").strip():
        ref_raw = p.get("ref_audio")
        ref_path = Path(str(ref_raw)).expanduser() if ref_raw else (paths.voices_dir / "default.wav")
        sidecar = ref_path.with_suffix(".txt")
        if ref_path.is_file() and not sidecar.is_file() and "stt" in supervisor.registry:
            stt_spec = supervisor.registry["stt"]
            stt_payload = {
                "service_id": "stt",
                "instruction": str(ref_path),
                "params": {"audio_path": str(ref_path), "language": str(p.get("lang_code") or "auto"), "use_itn": True},
                "research_cli_root": str(config.research_cli_root.expanduser()),
                "outputs_root": str(config.outputs_root.expanduser()),
                "voices_dir": str(paths.voices_dir),
            }
            stt_out = await runner("stt", stt_spec.python_bin, stt_payload)
            if stt_out.get("ok") and str(stt_out.get("output_text") or "").strip():
                p["ref_text"] = str(stt_out["output_text"]).strip()

    payload = {
        "service_id": service_id,
        "instruction": instruction,
        "params": p,
        "research_cli_root": str(config.research_cli_root.expanduser()),
        "outputs_root": str(config.outputs_root.expanduser()),
        "voices_dir": str(paths.voices_dir),
    }

    raw_res = await runner(service_id, spec.python_bin, payload)
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if not raw_res.get("ok"):
        return DirectInvokeResponse(
            ok=False,
            service_id=service_id,
            kind=str(raw_res.get("kind") or "error"),
            execution_mode="code",
            latency_ms=latency_ms,
            error=redact_secrets(str(raw_res.get("error") or "Direct code inference failed"), secrets),
        )

    kind = str(raw_res.get("kind") or "text")
    out_path = str(raw_res.get("output_path") or "") or None
    art_id: str | None = None
    media_url: str | None = None
    if out_path and kind in {"image", "audio"}:
        mime = "image/png" if kind == "image" else "audio/wav"
        art_id, media_url = _register_media_artifact(
            storage,
            output_path=out_path,
            kind=kind,
            mime_type=mime,
            title=f"{service_id} (code): {instruction.strip()[:48]}",
            metadata={"service_id": service_id, "execution_mode": "code"},
        )

    metrics = dict(raw_res.get("metrics") or {})
    metrics.setdefault("execution_mode", "code")
    return DirectInvokeResponse(
        ok=True,
        service_id=service_id,
        kind=kind,
        execution_mode="code",
        latency_ms=latency_ms,
        output_text=str(raw_res.get("output_text") or ""),
        output_path=out_path,
        artifact_id=art_id,
        media_url=media_url,
        metrics=metrics,
        data=dict(raw_res.get("data") or {}),
    )


async def invoke_offline_service(
    service_id: str,
    instruction: str = "",
    params: dict[str, Any] | None = None,
    *,
    execution_mode: ExecutionMode = "auto",
    supervisor: ServiceSupervisor,
    config: MoonlightConfig,
    paths: MoonlightPaths,
    storage: Storage | None = None,
    http_client: httpx.AsyncClient | None = None,
    code_runner_fn: CodeRunnerFn | None = None,
) -> DirectInvokeResponse:
    """Invoke a local offline service directly via zero-deploy Python code or resident HTTP service."""
    if service_id not in supervisor.registry:
        raise KeyError(f"Unknown offline service: {service_id}")

    t0 = time.perf_counter()
    p = dict(params or {})
    cleaned = instruction.strip()
    secrets = config.get_secret_values(paths=paths)

    def _fail(msg: str, *, kind: str = "error", mode: str = "service") -> DirectInvokeResponse:
        return DirectInvokeResponse(
            ok=False,
            service_id=service_id,
            kind=kind,
            execution_mode=mode,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            error=redact_secrets(msg, secrets),
        )

    # Decide between zero-deploy direct code inference vs resident HTTP service
    should_use_code = execution_mode == "code"
    if execution_mode == "auto":
        dto = supervisor.get_service(service_id)
        is_warm_service = dto.status == "ready" and dto.loaded
        should_use_code = not is_warm_service

    if should_use_code:
        try:
            return await _invoke_via_direct_code(
                service_id,
                cleaned,
                p,
                supervisor=supervisor,
                config=config,
                paths=paths,
                storage=storage,
                code_runner_fn=code_runner_fn,
                t0=t0,
                secrets=secrets,
            )
        except Exception as exc:  # noqa: BLE001
            return _fail(str(exc), mode="code")

    try:
        # 1. Local LLM (Qwen3.5-9B / Qwen3.5-4B)
        if service_id in {"qwen35-9b", "qwen35-4b"}:
            prompt_text = cleaned or str(p.get("prompt") or "").strip()
            if not prompt_text:
                return _fail("请输入要测试的指令或提示词（instruction）。")

            spec = supervisor.registry[service_id]
            base = spec.base_url.rstrip("/")
            system_prompt = str(p.get("system_prompt") or "").strip()
            messages: list[dict[str, str]] = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": prompt_text})

            max_tokens = int(p.get("max_tokens") or 512)
            temperature = float(p.get("temperature") if p.get("temperature") is not None else 0.7)
            model_name = str(p.get("model") or spec.model_name)

            req_body = {
                "model": model_name,
                "messages": messages,
                "max_tokens": max(1, min(max_tokens, 4096)),
                "temperature": max(0.0, min(temperature, 2.0)),
            }

            async with supervisor.track_request(service_id):
                t_req = time.perf_counter()
                if http_client is not None:
                    resp = await http_client.post(f"{base}/v1/chat/completions", json=req_body)
                    status_code = resp.status_code
                    data = resp.json() if resp.content else {}
                elif supervisor._http_requester is not None:
                    status_code, data = await supervisor._http_requester(
                        "POST", f"{base}/v1/chat/completions", req_body, 180.0
                    )
                else:
                    async with httpx.AsyncClient(timeout=180.0) as client:
                        resp = await client.post(f"{base}/v1/chat/completions", json=req_body)
                        status_code = resp.status_code
                        data = resp.json() if resp.content else {}
                req_ms = round((time.perf_counter() - t_req) * 1000.0, 2)

            if status_code >= 400:
                return _fail(f"Local LLM returned HTTP {status_code}: {data}")

            choices = data.get("choices") or []
            content = ""
            reasoning = ""
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                content = str(msg.get("content") or choices[0].get("text") or "").strip()
                reasoning = str(msg.get("reasoning_content") or "").strip()
            usage = data.get("usage") or {}
            comp_tokens = int(usage.get("completion_tokens") or max(1, len(content.split())))
            tok_s = round(comp_tokens / max(req_ms / 1000.0, 0.001), 2)

            return DirectInvokeResponse(
                ok=True,
                service_id=service_id,
                kind="text",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                output_text=content,
                metrics={
                    "request_ms": req_ms,
                    "completion_tokens": comp_tokens,
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "tokens_per_sec": tok_s,
                    "model": data.get("model", model_name),
                },
                data={"reasoning": reasoning, "usage": usage},
            )

        # 2. Local Offline Image Generation (mflux Qwen-Image-2.1)
        if service_id == "mflux-image":
            prompt_text = cleaned or str(p.get("prompt") or "").strip()
            if not prompt_text:
                return _fail("请输入文生图/图生图提示词（instruction）。")

            res = await local_image_gen(
                prompt=prompt_text,
                image_path=p.get("image_path") or None,
                size=p.get("size") or None,
                steps=int(p["steps"]) if p.get("steps") not in (None, "") else None,
                preset=str(p.get("preset") or "fast"),
                aspect=p.get("aspect") or None,
                width=int(p["width"]) if p.get("width") not in (None, "") else None,
                height=int(p["height"]) if p.get("height") not in (None, "") else None,
                seed=int(p["seed"]) if p.get("seed") not in (None, "") else None,
                guidance=float(p["guidance"]) if p.get("guidance") not in (None, "") else None,
                negative_prompt=str(p.get("negative_prompt") or ""),
                image_strength=float(p["image_strength"]) if p.get("image_strength") not in (None, "") else 0.6,
                supervisor=supervisor,
                http_client=http_client,
            )
            if not res.get("ok"):
                return _fail(str(res.get("error") or "mflux generation failed"))

            out_path = str(res.get("output_path") or "")
            art_id, media_url = _register_media_artifact(
                storage,
                output_path=out_path,
                kind="image",
                mime_type="image/png",
                title=f"mflux: {prompt_text[:48]}",
                metadata={"service_id": service_id, "prompt": prompt_text},
            )
            return DirectInvokeResponse(
                ok=True,
                service_id=service_id,
                kind="image",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                output_text=f"已生成图像 ({res.get('width')}×{res.get('height')}, {res.get('steps')} steps)",
                output_path=out_path or None,
                artifact_id=art_id,
                media_url=media_url,
                metrics={
                    "width": res.get("width"),
                    "height": res.get("height"),
                    "steps": res.get("steps"),
                    "seed": res.get("seed"),
                    "elapsed_sec": res.get("elapsed_sec"),
                },
                data=res,
            )

        # 3. Local STT (SenseVoiceSmall)
        if service_id == "stt":
            audio_path = str(p.get("audio_path") or cleaned).strip()
            if not audio_path:
                return _fail("请上传音频文件或填写本地音频路径（audio_path）。")

            res = await local_stt(
                audio_path=audio_path,
                language=str(p.get("language") or "auto"),
                use_itn=bool(p.get("use_itn", True)),
                supervisor=supervisor,
                http_client=http_client,
            )
            if not res.get("ok"):
                return _fail(str(res.get("error") or "STT transcription failed"))

            return DirectInvokeResponse(
                ok=True,
                service_id=service_id,
                kind="text",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                output_text=str(res.get("text") or ""),
                metrics={
                    "language": res.get("language"),
                    "emotion": res.get("emotion"),
                    "event": res.get("event"),
                    "elapsed_sec": res.get("elapsed_sec"),
                },
                data=res,
            )

        # 4. Local TTS / Voice Clone (CosyVoice2 / CosyVoice3)
        if service_id == "tts":
            tts_text = cleaned or str(p.get("text") or "").strip()
            if not tts_text:
                return _fail("请输入要合成语音的文案（instruction）。")

            res = await local_tts(
                text=tts_text,
                mode=str(p.get("mode") or "clone"),
                ref_audio=p.get("ref_audio") or None,
                ref_text=p.get("ref_text") or None,
                instruct=p.get("instruct") or None,
                model=str(p.get("model") or "cosyvoice3"),
                speed=float(p.get("speed") if p.get("speed") is not None else 1.0),
                lang_code=str(p.get("lang_code") or "zh"),
                supervisor=supervisor,
                config=config,
                paths=paths,
                http_client=http_client,
            )
            if not res.get("ok"):
                return _fail(str(res.get("error") or "TTS synthesis failed"))

            out_path = str(res.get("output_path") or "")
            art_id, media_url = _register_media_artifact(
                storage,
                output_path=out_path,
                kind="audio",
                mime_type="audio/wav",
                title=f"tts: {tts_text[:48]}",
                metadata={"service_id": service_id, "model": res.get("model")},
            )
            return DirectInvokeResponse(
                ok=True,
                service_id=service_id,
                kind="audio",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                output_text=f"合成完成 ({res.get('model')}, 时长 {res.get('duration_sec') or '?'}s)",
                output_path=out_path or None,
                artifact_id=art_id,
                media_url=media_url,
                metrics={
                    "model": res.get("model"),
                    "duration_sec": res.get("duration_sec"),
                    "elapsed_sec": res.get("elapsed_sec"),
                    "sample_rate": res.get("sample_rate"),
                },
                data=res,
            )

        # 5. Local Embedding & Semantic Similarity (Qwen3-Embedding-0.6B)
        if service_id == "embedding":
            docs = _parse_documents(p.get("documents"))
            query_text = cleaned or str(p.get("query") or "").strip()

            if not query_text and not docs:
                return _fail("请输入查询文本（instruction）和/或候选文档（documents）。")

            dims = int(p["dimensions"]) if p.get("dimensions") not in (None, "") else None
            if query_text and docs:
                q_res = await local_embed(
                    [query_text],
                    is_query=True,
                    dimensions=dims,
                    instruction=str(p.get("embed_instruction") or "") or None,
                    supervisor=supervisor,
                    http_client=http_client,
                )
                if not q_res.get("ok"):
                    return _fail(str(q_res.get("error") or "Query embedding failed"))
                d_res = await local_embed(
                    docs,
                    is_query=False,
                    dimensions=dims,
                    supervisor=supervisor,
                    http_client=http_client,
                )
                if not d_res.get("ok"):
                    return _fail(str(d_res.get("error") or "Document embedding failed"))

                q_vec = (q_res.get("embeddings") or [[]])[0]
                d_vecs = d_res.get("embeddings") or []
                matches = [
                    {
                        "text": doc,
                        "score": _cosine_similarity(q_vec, vec),
                    }
                    for doc, vec in zip(docs, d_vecs, strict=False)
                ]
                matches.sort(key=lambda item: float(item["score"]), reverse=True)
                summary = "\n".join(f"[{m['score']:.4f}] {m['text']}" for m in matches)
                return DirectInvokeResponse(
                    ok=True,
                    service_id=service_id,
                    kind="embedding",
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    output_text=summary,
                    metrics={
                        "dimension": q_res.get("dimension", len(q_vec)),
                        "document_count": len(docs),
                        "top_score": matches[0]["score"] if matches else 0.0,
                    },
                    data={"query": query_text, "matches": matches},
                )

            # Single or multi-line plain embedding
            texts = _parse_documents(query_text) if "\n" in query_text else ([query_text] if query_text else docs)
            res = await local_embed(
                texts,
                is_query=bool(p.get("is_query", False)),
                dimensions=dims,
                supervisor=supervisor,
                http_client=http_client,
            )
            if not res.get("ok"):
                return _fail(str(res.get("error") or "Embedding failed"))
            embeddings = res.get("embeddings") or []
            first_vec = embeddings[0] if embeddings else []
            preview_vals = [round(float(v), 5) for v in first_vec[:8]]
            return DirectInvokeResponse(
                ok=True,
                service_id=service_id,
                kind="embedding",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                output_text=f"Embedded {len(embeddings)} text(s), dim={res.get('dimension')}, head={preview_vals}",
                metrics={
                    "dimension": res.get("dimension", len(first_vec)),
                    "count": len(embeddings),
                },
                data={"texts": texts, "head": preview_vals},
            )

        # 6. Local Time Series Forecasting (TimesFM 3.0 MLX / 2.5 / Chronos-2)
        if service_id == "timeseries":
            series_src = p.get("series") if p.get("series") not in (None, "") else cleaned
            series = _parse_numeric_series(series_src)
            if len(series) < 2:
                return _fail("请输入至少 2 个数值的时间序列（逗号或空格分隔），例如：10, 12, 15, 14, 18, 21")

            horizon = int(p.get("horizon") or 12)
            model = str(p.get("model") or "timesfm3-mlx")
            return_quantiles = bool(p.get("return_quantiles", True))

            res = await local_forecast(
                series=series,
                horizon=horizon,
                model=model,
                return_quantiles=return_quantiles,
                supervisor=supervisor,
                http_client=http_client,
            )
            if not res.get("ok"):
                return _fail(str(res.get("error") or "Time series forecast failed"))

            forecast = [round(float(x), 4) for x in (res.get("forecast") or [])]
            return DirectInvokeResponse(
                ok=True,
                service_id=service_id,
                kind="forecast",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                output_text=", ".join(str(x) for x in forecast),
                metrics={
                    "model": res.get("model", model),
                    "input_len": len(series),
                    "horizon": len(forecast),
                },
                data={
                    "input_series": series,
                    "forecast": forecast,
                    "quantiles": res.get("quantiles"),
                    "quantile_levels": res.get("quantile_levels"),
                    "model": res.get("model", model),
                },
            )

        return _fail(f"Direct offline invoke is not implemented for service: {service_id}")
    except Exception as exc:  # noqa: BLE001
        return _fail(str(exc))


def save_offline_input_upload(
    attachments_dir: Path,
    *,
    filename: str,
    content: bytes,
    mime_type: str = "application/octet-stream",
) -> dict[str, Any]:
    """Save an uploaded audio/image file under attachments_dir/offline_inputs safely."""
    import uuid

    safe_name = Path(filename or "upload.bin").name
    safe_name = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", safe_name) or "upload.bin"
    dest_dir = attachments_dir / "offline_inputs"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{uuid.uuid4().hex[:10]}_{safe_name}"
    dest.write_bytes(content)
    return {
        "ok": True,
        "path": str(dest),
        "filename": safe_name,
        "mime_type": mime_type,
        "size_bytes": len(content),
    }


__all__ = [
    "DirectInvokeRequest",
    "DirectInvokeResponse",
    "invoke_offline_service",
    "save_offline_input_upload",
]
