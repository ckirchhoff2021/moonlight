"""Offline inference Built-in tools backed by ServiceSupervisor.lazy_start."""

from __future__ import annotations

import json
import mimetypes
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from moonlight.config import MoonlightConfig, MoonlightPaths, load_config
from moonlight.services.supervisor import ServiceSupervisor
from moonlight.tools.registry import ToolSpec

HttpClientFactory = Callable[[float], httpx.AsyncClient]


class LocalSTTArgs(BaseModel):
    audio_path: str = Field(description="Path to the audio file (.wav/.mp3/.m4a/.webm/.ogg).")
    language: str = Field(default="auto", description="Language hint or 'auto'.")
    use_itn: bool = Field(default=True, description="Enable inverse text normalization.")


class LocalTTSArgs(BaseModel):
    text: str = Field(description="Text to synthesize into speech.")
    mode: str = Field(default="clone", description="Synthesis mode (default 'clone').")
    ref_audio: str | None = Field(
        default=None,
        description="Reference audio path; defaults to MOONLIGHT_HOME/voices/default.wav.",
    )
    ref_text: str | None = Field(
        default=None,
        description="Transcript of reference audio (auto-transcribed via local_stt if omitted).",
    )
    instruct: str | None = Field(default=None, description="Optional style instruction.")
    model: str = Field(default="cosyvoice3", description="TTS model key (cosyvoice3 or cosyvoice2).")
    speed: float = Field(default=1.0, ge=0.5, le=2.0, description="Speech speed multiplier.")
    lang_code: str = Field(default="zh", description="Language code (e.g. 'zh', 'en').")
    output_path: str | None = Field(
        default=None,
        description="Optional output WAV path; defaults under outputs_root/25_语音实验室/.",
    )


class LocalImageGenArgs(BaseModel):
    prompt: str = Field(description="Image generation prompt (Chinese or English).")
    image_path: str | None = Field(default=None, description="Optional reference image for img2img.")
    size: str | None = Field(default=None, description="Optional size like '512x512' or '1024x576'.")
    steps: int | None = Field(default=None, description="Inference steps override.")
    preset: str = Field(
        default="balanced",
        description="Quality preset: fast (512/16), balanced (768/24), hq (1024/30), ultra (1024/40).",
    )
    aspect: str | None = Field(default=None, description="Aspect ratio (e.g. '16:9', '1:1').")
    seed: int | None = Field(default=None, description="Random seed.")
    negative_prompt: str = Field(default="", description="Negative prompt.")


class LocalEmbedArgs(BaseModel):
    texts: list[str] = Field(description="List of strings to embed.")
    is_query: bool = Field(
        default=False,
        description="Set True when embedding search queries for retrieval.",
    )
    dimensions: int | None = Field(default=None, description="Optional truncated vector dimension.")


class LocalForecastArgs(BaseModel):
    series: list[float] = Field(description="Historical univariate numeric time series.")
    horizon: int = Field(default=12, ge=1, le=1024, description="Forecast horizon steps.")
    model: str = Field(
        default="timesfm3-mlx",
        description="Forecast model key: timesfm3-mlx, tsfm25, or chronos2.",
    )
    return_quantiles: bool = Field(default=True, description="Return quantile intervals.")


@asynccontextmanager
async def _open_http_client(
    timeout: float,
    http_client: httpx.AsyncClient | None = None,
    client_factory: HttpClientFactory | None = None,
):
    if http_client is not None:
        yield http_client
        return
    if client_factory is not None:
        client = client_factory(timeout)
        async with client:
            yield client
        return
    async with httpx.AsyncClient(timeout=timeout) as client:
        yield client


def _parse_size_string(size: str | None) -> tuple[int | None, int | None]:
    if not size:
        return None, None
    cleaned = size.strip().lower().replace("×", "x")
    if "x" not in cleaned:
        return None, None
    parts = cleaned.split("x", 1)
    try:
        w = int(parts[0].strip())
        h = int(parts[1].strip())
    except ValueError:
        return None, None
    return w, h


def _error_payload(message: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"ok": False, "error": message}
    payload.update(extra)
    return payload


def _dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


async def local_stt(
    audio_path: str,
    language: str = "auto",
    use_itn: bool = True,
    *,
    supervisor: ServiceSupervisor,
    http_client: httpx.AsyncClient | None = None,
    client_factory: HttpClientFactory | None = None,
) -> dict[str, Any]:
    """Transcribe an audio file locally via SenseVoiceSmall (:8101)."""
    src = Path(audio_path).expanduser()
    if not src.is_file():
        return _error_payload(f"Audio file not found: {src}")

    spec = supervisor.registry["stt"]
    url = f"{spec.base_url.rstrip('/')}/transcribe"
    mime_type, _ = mimetypes.guess_type(src.name)
    mime = mime_type or "application/octet-stream"
    audio_bytes = src.read_bytes()

    async with (
        supervisor.track_request("stt"),
        _open_http_client(120.0, http_client=http_client, client_factory=client_factory) as client,
    ):
        resp = await client.post(
            url,
            files={"file": (src.name, audio_bytes, mime)},
            data={
                "language": language,
                "use_itn": "true" if use_itn else "false",
            },
        )
        if resp.status_code >= 400:
            return _error_payload(
                f"STT server returned HTTP {resp.status_code}: {resp.text}",
                status_code=resp.status_code,
            )
        data = resp.json()
        return {
            "ok": bool(data.get("ok", True)),
            "text": str(data.get("text", "")),
            "language": data.get("language", language),
            "emotion": data.get("emotion", "neutral"),
            "event": data.get("event", "Speech"),
            "elapsed_sec": data.get("elapsed_sec", 0.0),
            "audio_path": str(src),
        }


async def local_tts(
    text: str,
    mode: str = "clone",
    ref_audio: str | None = None,
    ref_text: str | None = None,
    instruct: str | None = None,
    model: str = "cosyvoice3",
    speed: float = 1.0,
    lang_code: str = "zh",
    output_path: str | None = None,
    *,
    supervisor: ServiceSupervisor,
    config: MoonlightConfig,
    paths: MoonlightPaths,
    http_client: httpx.AsyncClient | None = None,
    client_factory: HttpClientFactory | None = None,
) -> dict[str, Any]:
    """Synthesize speech locally via CosyVoice2/3 (:8102) with zero-shot voice cloning."""
    cleaned_text = text.strip()
    if not cleaned_text:
        return _error_payload("Text for TTS synthesis must not be empty.")

    if ref_audio:
        ref_path = Path(ref_audio).expanduser()
    else:
        default_wav = paths.voices_dir / "default.wav"
        if not default_wav.is_file():
            return _error_payload(
                "No reference voice configured: pass `ref_audio` & `ref_text`, or place a "
                f"default voice sample at {default_wav}."
            )
        ref_path = default_wav

    if not ref_path.is_file():
        return _error_payload(f"Reference audio file not found: {ref_path}")

    resolved_ref_text = (ref_text or "").strip()
    if not resolved_ref_text:
        sidecar_txt = ref_path.with_suffix(".txt")
        if sidecar_txt.is_file():
            resolved_ref_text = sidecar_txt.read_text(encoding="utf-8").strip()

    if not resolved_ref_text:
        stt_result = await local_stt(
            str(ref_path),
            language=lang_code or "auto",
            use_itn=True,
            supervisor=supervisor,
            http_client=http_client,
            client_factory=client_factory,
        )
        if not stt_result.get("ok") or not str(stt_result.get("text", "")).strip():
            return _error_payload(
                "Reference transcript (`ref_text`) is required for voice cloning and "
                f"auto-STT transcription failed: {stt_result.get('error', 'empty transcript')}."
            )
        resolved_ref_text = str(stt_result["text"]).strip()

    if output_path:
        resolved_out = Path(output_path).expanduser()
    else:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        resolved_out = config.outputs_root / "25_语音实验室" / f"tts_{ts}.wav"
    resolved_out.parent.mkdir(parents=True, exist_ok=True)

    spec = supervisor.registry["tts"]
    base_url = spec.base_url.rstrip("/")

    async with (
        supervisor.track_request("tts"),
        _open_http_client(300.0, http_client=http_client, client_factory=client_factory) as client,
    ):
        load_resp = await client.post(f"{base_url}/load", json={"model": model})
        if load_resp.status_code >= 400:
            return _error_payload(
                f"TTS /load failed (HTTP {load_resp.status_code}): {load_resp.text}",
                status_code=load_resp.status_code,
            )

        synth_body: dict[str, Any] = {
            "model": model,
            "text": cleaned_text,
            "ref_audio": str(ref_path),
            "ref_text": resolved_ref_text,
            "output_path": str(resolved_out),
            "speed": float(speed),
            "lang_code": lang_code,
        }
        if instruct:
            synth_body["instruct"] = instruct

        synth_resp = await client.post(f"{base_url}/synthesize", json=synth_body)
        if synth_resp.status_code >= 400:
            return _error_payload(
                f"TTS /synthesize failed (HTTP {synth_resp.status_code}): {synth_resp.text}",
                status_code=synth_resp.status_code,
            )
        data = synth_resp.json()
        return {
            "ok": bool(data.get("ok", True)),
            "mode": mode,
            "model": data.get("model", model),
            "output_path": str(data.get("output_path", resolved_out)),
            "sample_rate": data.get("sample_rate"),
            "duration_sec": data.get("duration_sec"),
            "elapsed_sec": data.get("elapsed_sec"),
            "chunks": data.get("chunks"),
            "ref_audio": str(ref_path),
            "ref_text": resolved_ref_text,
        }


async def local_image_gen(
    prompt: str,
    image_path: str | None = None,
    size: str | None = None,
    steps: int | None = None,
    preset: str = "balanced",
    aspect: str | None = None,
    width: int | None = None,
    height: int | None = None,
    seed: int | None = None,
    guidance: float | None = None,
    negative_prompt: str = "",
    image_strength: float = 0.6,
    output_path: str | None = None,
    *,
    supervisor: ServiceSupervisor,
    http_client: httpx.AsyncClient | None = None,
    client_factory: HttpClientFactory | None = None,
) -> dict[str, Any]:
    """Generate or restyle an image offline via mflux Qwen-Image-2.1 (:8105)."""
    cleaned_prompt = prompt.strip()
    if not cleaned_prompt:
        return _error_payload("Image generation prompt must not be empty.")

    parsed_w, parsed_h = _parse_size_string(size)
    final_w = width if width is not None else parsed_w
    final_h = height if height is not None else parsed_h

    payload: dict[str, Any] = {
        "prompt": cleaned_prompt,
        "preset": preset,
    }
    if image_path:
        payload["image_path"] = str(Path(image_path).expanduser())
        payload["image_strength"] = float(image_strength)
    if aspect:
        payload["aspect"] = aspect
    if final_w is not None:
        payload["width"] = int(final_w)
    if final_h is not None:
        payload["height"] = int(final_h)
    if steps is not None:
        payload["steps"] = int(steps)
    if seed is not None:
        payload["seed"] = int(seed)
    if guidance is not None:
        payload["guidance"] = float(guidance)
    if negative_prompt:
        payload["negative_prompt"] = negative_prompt
    if output_path:
        payload["output_path"] = str(Path(output_path).expanduser())

    spec = supervisor.registry["mflux-image"]
    url = f"{spec.base_url.rstrip('/')}/generate"

    async with (
        supervisor.track_request("mflux-image"),
        _open_http_client(900.0, http_client=http_client, client_factory=client_factory) as client,
    ):
        resp = await client.post(url, json=payload)
        if resp.status_code >= 400:
            return _error_payload(
                f"mflux /generate failed (HTTP {resp.status_code}): {resp.text}",
                status_code=resp.status_code,
            )
        data = resp.json()
        return {
            "ok": bool(data.get("ok", True)),
            "output_path": str(data.get("output_path", "")),
            "width": data.get("width"),
            "height": data.get("height"),
            "steps": data.get("steps"),
            "seed": data.get("seed"),
            "guidance": data.get("guidance"),
            "elapsed_sec": data.get("elapsed_sec"),
        }


async def local_embed(
    texts: list[str] | str,
    is_query: bool = False,
    dimensions: int | None = None,
    instruction: str | None = None,
    model: str | None = None,
    *,
    supervisor: ServiceSupervisor,
    http_client: httpx.AsyncClient | None = None,
    client_factory: HttpClientFactory | None = None,
) -> dict[str, Any]:
    """Compute local text embeddings via Qwen3-Embedding-0.6B (:8104)."""
    items = [texts] if isinstance(texts, str) else list(texts)
    if not items:
        return _error_payload("texts must not be empty.")

    spec = supervisor.registry["embedding"]
    url = f"{spec.base_url.rstrip('/')}/v1/embeddings"
    body: dict[str, Any] = {
        "model": model or spec.model_name,
        "input": items,
        "is_query": bool(is_query),
    }
    if dimensions is not None:
        body["dimensions"] = int(dimensions)
    if instruction:
        body["instruction"] = instruction

    async with (
        supervisor.track_request("embedding"),
        _open_http_client(60.0, http_client=http_client, client_factory=client_factory) as client,
    ):
        resp = await client.post(url, json=body)
        if resp.status_code >= 400:
            return _error_payload(
                f"Embedding /v1/embeddings failed (HTTP {resp.status_code}): {resp.text}",
                status_code=resp.status_code,
            )
        data = resp.json()
        raw_items = data.get("data", [])
        embeddings = [item.get("embedding", []) for item in raw_items]
        dim = len(embeddings[0]) if embeddings else 0
        return {
            "ok": True,
            "model": data.get("model", spec.model_name),
            "embeddings": embeddings,
            "count": len(embeddings),
            "dimension": dim,
            "usage": data.get("usage", {}),
        }


async def local_forecast(
    series: list[float],
    horizon: int = 12,
    model: str = "timesfm3-mlx",
    return_quantiles: bool = True,
    *,
    supervisor: ServiceSupervisor,
    http_client: httpx.AsyncClient | None = None,
    client_factory: HttpClientFactory | None = None,
) -> dict[str, Any]:
    """Forecast a univariate numeric time series locally via TimesFM / Chronos (:8000)."""
    if not series:
        return _error_payload("series must not be empty.")
    if horizon < 1:
        return _error_payload("horizon must be >= 1.")

    spec = supervisor.registry["timeseries"]
    url = f"{spec.base_url.rstrip('/')}/{model.strip('/')}/predict"
    body = {
        "series": [float(x) for x in series],
        "horizon": int(horizon),
        "return_quantiles": bool(return_quantiles),
    }

    async with (
        supervisor.track_request("timeseries"),
        _open_http_client(120.0, http_client=http_client, client_factory=client_factory) as client,
    ):
        resp = await client.post(url, json=body)
        if resp.status_code >= 400:
            return _error_payload(
                f"TimeSeries /{model}/predict failed (HTTP {resp.status_code}): {resp.text}",
                status_code=resp.status_code,
            )
        data = resp.json()
        result = data.get("result", data)
        return {
            "ok": True,
            "model": data.get("model", model),
            "forecast": result.get("forecast", []),
            "quantiles": result.get("quantiles"),
            "quantile_levels": result.get("quantile_levels"),
        }


def build_offline_tools(
    supervisor: ServiceSupervisor | None = None,
    config: MoonlightConfig | None = None,
    paths: MoonlightPaths | None = None,
    *,
    http_client: httpx.AsyncClient | None = None,
    client_factory: HttpClientFactory | None = None,
    **_: Any,
) -> list[ToolSpec]:
    """Build all 5 offline ToolSpec definitions bound to supervisor/config/paths."""
    resolved_paths = paths or MoonlightPaths.from_env()
    resolved_config = config or (
        supervisor.config if supervisor is not None else load_config(paths=resolved_paths, readonly=True)
    )
    resolved_sup = supervisor or ServiceSupervisor(resolved_config, paths=resolved_paths)

    async def _tool_local_stt(
        audio_path: str,
        language: str = "auto",
        use_itn: bool = True,
    ) -> str:
        res = await local_stt(
            audio_path=audio_path,
            language=language,
            use_itn=use_itn,
            supervisor=resolved_sup,
            http_client=http_client,
            client_factory=client_factory,
        )
        return _dumps(res)

    async def _tool_local_tts(
        text: str,
        mode: str = "clone",
        ref_audio: str | None = None,
        ref_text: str | None = None,
        instruct: str | None = None,
        model: str = "cosyvoice3",
        speed: float = 1.0,
        lang_code: str = "zh",
        output_path: str | None = None,
    ) -> str:
        res = await local_tts(
            text=text,
            mode=mode,
            ref_audio=ref_audio,
            ref_text=ref_text,
            instruct=instruct,
            model=model,
            speed=speed,
            lang_code=lang_code,
            output_path=output_path,
            supervisor=resolved_sup,
            config=resolved_config,
            paths=resolved_paths,
            http_client=http_client,
            client_factory=client_factory,
        )
        return _dumps(res)

    async def _tool_local_image_gen(
        prompt: str,
        image_path: str | None = None,
        size: str | None = None,
        steps: int | None = None,
        preset: str = "balanced",
        aspect: str | None = None,
        seed: int | None = None,
        negative_prompt: str = "",
    ) -> str:
        res = await local_image_gen(
            prompt=prompt,
            image_path=image_path,
            size=size,
            steps=steps,
            preset=preset,
            aspect=aspect,
            seed=seed,
            negative_prompt=negative_prompt,
            supervisor=resolved_sup,
            http_client=http_client,
            client_factory=client_factory,
        )
        return _dumps(res)

    async def _tool_local_embed(
        texts: list[str],
        is_query: bool = False,
        dimensions: int | None = None,
    ) -> str:
        res = await local_embed(
            texts=texts,
            is_query=is_query,
            dimensions=dimensions,
            supervisor=resolved_sup,
            http_client=http_client,
            client_factory=client_factory,
        )
        return _dumps(res)

    async def _tool_local_forecast(
        series: list[float],
        horizon: int = 12,
        model: str = "timesfm3-mlx",
        return_quantiles: bool = True,
    ) -> str:
        res = await local_forecast(
            series=series,
            horizon=horizon,
            model=model,
            return_quantiles=return_quantiles,
            supervisor=resolved_sup,
            http_client=http_client,
            client_factory=client_factory,
        )
        return _dumps(res)

    return [
        ToolSpec(
            name="local_stt",
            description="Transcribe an audio file offline using local SenseVoiceSmall (:8101).",
            args_schema=LocalSTTArgs,
            func=_tool_local_stt,
            category="offline",
            compact_safe=True,
        ),
        ToolSpec(
            name="local_tts",
            description=(
                "Synthesize speech offline with zero-shot voice cloning via CosyVoice2/3 (:8102)."
            ),
            args_schema=LocalTTSArgs,
            func=_tool_local_tts,
            category="offline",
            compact_safe=True,
        ),
        ToolSpec(
            name="local_image_gen",
            description="Generate or restyle an image offline via mflux Qwen-Image-2.1 (:8105).",
            args_schema=LocalImageGenArgs,
            func=_tool_local_image_gen,
            category="offline",
            compact_safe=True,
        ),
        ToolSpec(
            name="local_embed",
            description="Compute dense embeddings offline via Qwen3-Embedding-0.6B (:8104).",
            args_schema=LocalEmbedArgs,
            func=_tool_local_embed,
            category="offline",
            compact_safe=True,
        ),
        ToolSpec(
            name="local_forecast",
            description="Forecast a numeric time series offline via TimesFM / Chronos (:8000).",
            args_schema=LocalForecastArgs,
            func=_tool_local_forecast,
            category="offline",
            compact_safe=True,
        ),
    ]


build_tools = build_offline_tools

__all__ = [
    "LocalEmbedArgs",
    "LocalForecastArgs",
    "LocalImageGenArgs",
    "LocalSTTArgs",
    "LocalTTSArgs",
    "build_offline_tools",
    "build_tools",
    "local_embed",
    "local_forecast",
    "local_image_gen",
    "local_stt",
    "local_tts",
]
