"""Zero-deploy, one-shot direct Python code inference runner for local Apple Silicon models.

CRITICAL ISOLATION RULE:
  This module is executed directly inside each model's isolated `research-cli` venv
  (`.venv`, `.venv-optiq`, `.venv-mflux`, `.venv-tts`, `.venv-cosyvoice`).
  Top-level imports MUST be Python standard library only. All model libraries
  (`mlx_lm`, `mlx_embeddings`, `mlx_audio`, `mflux`, `timesfm3`, `numpy`, etc.)
  are imported lazily inside the specific handler function.

Protocol:
  - Reads one JSON object from stdin:
      {"service_id": "...", "instruction": "...", "params": {...},
       "research_cli_root": "...", "outputs_root": "...", "voices_dir": "..."}
  - Prints a single JSON result line wrapped between RESULT_START and RESULT_END markers.
  - Exits immediately upon completion so macOS / Metal releases 100% of unified memory.
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

RESULT_START = "__MOONLIGHT_CODE_RESULT_START__"
RESULT_END = "__MOONLIGHT_CODE_RESULT_END__"

DEFAULT_EMBED_INSTRUCTION = (
    "Given a web search query, retrieve relevant passages that answer the query"
)


def _enforce_offline_env() -> dict[str, str]:
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    env = os.environ.copy()
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    return env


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


def _slugify(text: str, max_len: int = 24) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", text.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return (cleaned[:max_len] or "image").strip("_")


def _find_ffmpeg(rc_root: Path) -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for venv_name in (".venv", ".venv-tts", ".venv-cosyvoice"):
        lib_dir = rc_root / venv_name / "lib"
        if lib_dir.exists():
            for p in lib_dir.rglob("ffmpeg-macos*"):
                if p.is_file():
                    return str(p)
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# 1. Local LLM (Qwen3.5-9B / Qwen3.5-4B via mlx_lm directly)
# ---------------------------------------------------------------------------


def _run_qwen_llm(
    service_id: str,
    instruction: str,
    params: dict[str, Any],
    rc_root: Path,
) -> dict[str, Any]:
    prompt_text = instruction.strip() or str(params.get("prompt") or "").strip()
    if not prompt_text:
        raise ValueError("请输入要测试的指令或提示词（instruction）。")

    ckpt_name = "Qwen3.5-9B-OptiQ-4bit" if service_id == "qwen35-9b" else "Qwen3.5-4B-OptiQ-4bit"
    model_dir = rc_root / "checkpoints" / ckpt_name
    if not model_dir.exists():
        raise FileNotFoundError(f"本地模型权重不存在: {model_dir}")

    t_load0 = time.perf_counter()
    from mlx_lm import load, stream_generate  # type: ignore[import-not-found]
    from mlx_lm.sample_utils import make_sampler  # type: ignore[import-not-found]

    model, tokenizer = load(str(model_dir))
    load_sec = round(time.perf_counter() - t_load0, 2)

    system_prompt = str(params.get("system_prompt") or "").strip()
    messages: list[dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt_text})

    if hasattr(tokenizer, "apply_chat_template"):
        try:
            formatted = tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
                enable_thinking=bool(params.get("enable_thinking", False)),
            )
        except TypeError:
            formatted = tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
            )
    else:
        formatted = prompt_text

    max_tokens = max(1, min(int(params.get("max_tokens") or 512), 4096))
    temperature = max(0.0, min(float(params.get("temperature") if params.get("temperature") is not None else 0.7), 2.0))
    sampler = make_sampler(temp=temperature)

    t_gen0 = time.perf_counter()
    chunks: list[str] = []
    gen_tokens = 0
    gen_tps = 0.0
    prompt_tokens = 0

    for response in stream_generate(
        model,
        tokenizer,
        prompt=formatted,
        max_tokens=max_tokens,
        sampler=sampler,
    ):
        if getattr(response, "text", None):
            chunks.append(str(response.text))
        gen_tokens = int(getattr(response, "generation_tokens", gen_tokens) or gen_tokens)
        gen_tps = float(getattr(response, "generation_tps", gen_tps) or gen_tps)
        prompt_tokens = int(getattr(response, "prompt_tokens", prompt_tokens) or prompt_tokens)

    gen_sec = round(time.perf_counter() - t_gen0, 2)
    full_text = "".join(chunks).strip()
    reasoning = ""
    think_match = re.search(r"<think>(.*?)</think>", full_text, flags=re.DOTALL)
    if think_match:
        reasoning = think_match.group(1).strip()
        full_text = re.sub(r"<think>.*?</think>", "", full_text, flags=re.DOTALL).strip()

    tok_s = round(gen_tps, 2) if gen_tps > 0 else round(gen_tokens / max(gen_sec, 0.001), 2)
    return {
        "ok": True,
        "kind": "text",
        "output_text": full_text,
        "metrics": {
            "execution_mode": "code",
            "model": ckpt_name,
            "load_sec": load_sec,
            "gen_sec": gen_sec,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": gen_tokens,
            "tokens_per_sec": tok_s,
        },
        "data": {"reasoning": reasoning, "model": ckpt_name},
    }


# ---------------------------------------------------------------------------
# 2. Local Image Generation (mflux Qwen-Image-2.1 directly)
# ---------------------------------------------------------------------------


def _run_mflux_image(
    instruction: str,
    params: dict[str, Any],
    rc_root: Path,
    outputs_root: Path,
) -> dict[str, Any]:
    from moonlight.services.mflux_worker import (
        DEFAULT_MODEL_SUBPATH,
        DEFAULT_OUTPUT_SUBPATH,
        PRESETS,
        _build_mflux_model,
        _is_qwen21_checkpoint,
        resolve_dimensions,
    )

    prompt = instruction.strip() or str(params.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("请输入文生图/图生图提示词（instruction）。")

    model_path = rc_root / DEFAULT_MODEL_SUBPATH
    if not model_path.exists():
        raise FileNotFoundError(f"mflux 模型权重不存在: {model_path}")

    preset = str(params.get("preset") or "fast")
    aspect = params.get("aspect") or None
    width_val = int(params["width"]) if params.get("width") not in (None, "") else None
    height_val = int(params["height"]) if params.get("height") not in (None, "") else None
    width, height = resolve_dimensions(preset=preset, aspect=aspect, width=width_val, height=height_val)
    _, default_steps = PRESETS[preset]
    steps = int(params["steps"]) if params.get("steps") not in (None, "") else default_steps
    seed = int(params["seed"]) if params.get("seed") not in (None, "") else random.randint(1, 999_999_999)
    negative_prompt = str(params.get("negative_prompt") or "")
    guidance = (
        float(params["guidance"])
        if params.get("guidance") not in (None, "")
        else (3.5 if negative_prompt else 1.0)
    )
    image_path_raw = params.get("image_path")
    image_path = Path(str(image_path_raw)).expanduser() if image_path_raw else None
    image_strength = float(params.get("image_strength") if params.get("image_strength") is not None else 0.6)

    out_dir = outputs_root / DEFAULT_OUTPUT_SUBPATH
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = out_dir / f"local_qwen21_{ts}_{_slugify(prompt)}_s{seed}.png"

    t0 = time.perf_counter()
    env = _enforce_offline_env()
    mflux_cli = rc_root / ".venv-mflux" / "bin" / "mflux-generate-qwen-2.1"
    if mflux_cli.is_file() and bool(params.get("low_ram", True)):
        base_model = "qwen-image-2.1" if _is_qwen21_checkpoint(model_path) else "qwen-image"
        cmd = [
            str(mflux_cli),
            "--model",
            str(model_path),
            "--base-model",
            base_model,
            "--prompt",
            prompt,
            "--width",
            str(width),
            "--height",
            str(height),
            "--steps",
            str(steps),
            "--seed",
            str(seed),
            "--guidance",
            str(guidance),
            "--low-ram",
            "--output",
            str(out_path),
        ]
        if negative_prompt:
            cmd.extend(["--negative-prompt", negative_prompt])
        if image_path is not None:
            cmd.extend(["--image", str(image_path), str(image_strength)])
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"mflux-generate-qwen-2.1 failed (exit {proc.returncode}): {err}")
    else:
        model = _build_mflux_model(model_path)
        generated = model.generate_image(
            seed=seed,
            prompt=prompt,
            num_inference_steps=steps,
            height=height,
            width=width,
            guidance=guidance,
            image_path=str(image_path) if image_path is not None else None,
            image_strength=image_strength if image_path is not None else None,
            negative_prompt=negative_prompt or None,
        )
        generated.save(path=str(out_path), export_json_metadata=False)

    elapsed = round(time.perf_counter() - t0, 2)
    return {
        "ok": True,
        "kind": "image",
        "output_text": f"已通过直接代码推理生成图像 ({width}×{height}, {steps} steps, 耗时 {elapsed}s)",
        "output_path": str(out_path),
        "metrics": {
            "execution_mode": "code",
            "width": width,
            "height": height,
            "steps": steps,
            "seed": seed,
            "elapsed_sec": elapsed,
        },
        "data": {
            "output_path": str(out_path),
            "width": width,
            "height": height,
            "steps": steps,
            "seed": seed,
            "elapsed_sec": elapsed,
        },
    }


# ---------------------------------------------------------------------------
# 3. Local STT (SenseVoiceSmall directly in .venv-tts)
# ---------------------------------------------------------------------------


def _run_stt(instruction: str, params: dict[str, Any], rc_root: Path) -> dict[str, Any]:
    audio_raw = str(params.get("audio_path") or instruction).strip()
    if not audio_raw:
        raise ValueError("请上传音频文件或填写本地音频路径（audio_path）。")
    src = Path(audio_raw).expanduser()
    if not src.is_file():
        raise FileNotFoundError(f"音频文件不存在: {src}")

    model_dir = rc_root / "checkpoints" / "SenseVoiceSmall"
    if not model_dir.exists():
        raise FileNotFoundError(f"SenseVoiceSmall 模型目录不存在: {model_dir}")

    language = str(params.get("language") or "auto")
    use_itn = bool(params.get("use_itn", True))

    t0 = time.perf_counter()
    import mlx.core as mx  # type: ignore[import-not-found]
    from mlx_audio.stt.models.sensevoice import ModelConfig  # type: ignore[import-not-found]
    from mlx_audio.stt.models.sensevoice.sensevoice import (  # type: ignore[import-not-found]
        SenseVoiceSmall,
    )

    cfg = ModelConfig.from_dict(json.loads((model_dir / "config.json").read_text(encoding="utf-8")))
    model = SenseVoiceSmall(cfg)
    weights = mx.load(str(model_dir / "model.safetensors"))
    weights = SenseVoiceSmall.sanitize(weights)
    weights = {k: v.astype(mx.float32) for k, v in weights.items()}
    model.load_weights(list(weights.items()), strict=False)
    mx.eval(model.parameters())
    model = SenseVoiceSmall.post_load_hook(model, model_dir)

    with tempfile.TemporaryDirectory(prefix="ml_stt_") as td:
        audio_for_infer = src
        if src.suffix.lower() != ".wav":
            ffmpeg = _find_ffmpeg(rc_root)
            if ffmpeg:
                norm_wav = Path(td) / "norm.wav"
                subprocess.run(
                    [ffmpeg, "-y", "-i", str(src), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(norm_wav)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                audio_for_infer = norm_wav

        result = model.generate(str(audio_for_infer), language=language, use_itn=use_itn)

    elapsed = round(time.perf_counter() - t0, 2)
    seg = result.segments[0] if getattr(result, "segments", None) else {}
    return {
        "ok": True,
        "kind": "text",
        "output_text": (getattr(result, "text", "") or "").strip(),
        "metrics": {
            "execution_mode": "code",
            "language": seg.get("language", language),
            "emotion": seg.get("emotion", "neutral"),
            "event": seg.get("event", "Speech"),
            "elapsed_sec": elapsed,
        },
        "data": {
            "text": (getattr(result, "text", "") or "").strip(),
            "language": seg.get("language", language),
            "emotion": seg.get("emotion", "neutral"),
            "event": seg.get("event", "Speech"),
            "elapsed_sec": elapsed,
        },
    }


# ---------------------------------------------------------------------------
# 4. Local TTS (CosyVoice2 / CosyVoice3 directly in .venv-cosyvoice)
# ---------------------------------------------------------------------------


def _split_tts_sentences(text: str, max_chars: int = 55) -> list[str]:
    cleaned = re.sub(r"\s+", " ", text.strip())
    parts = [p.strip() for p in re.split(r"(?<=[。！？!?；;])", cleaned) if p.strip()]
    merged: list[str] = []
    for p in parts:
        if merged and len(merged[-1]) + len(p) <= max_chars and (len(merged[-1]) < 18 or len(p) < 12):
            merged[-1] += p
        else:
            merged.append(p)
    return merged or [cleaned]


def _run_tts(
    instruction: str,
    params: dict[str, Any],
    rc_root: Path,
    outputs_root: Path,
    voices_dir: Path,
) -> dict[str, Any]:
    text = instruction.strip() or str(params.get("text") or "").strip()
    if not text:
        raise ValueError("请输入要合成语音的文案（instruction）。")

    model_key = str(params.get("model") or "cosyvoice3").lower()
    ckpt_name = "CosyVoice2-0.5B-fp16" if model_key == "cosyvoice2" else "CosyVoice3-0.5B-fp16"
    model_dir = rc_root / "checkpoints" / ckpt_name
    if not model_dir.exists():
        raise FileNotFoundError(f"TTS 模型目录不存在: {model_dir}")

    ref_raw = params.get("ref_audio")
    if ref_raw:
        ref_path = Path(str(ref_raw)).expanduser()
    else:
        default_wav = voices_dir / "default.wav"
        if not default_wav.is_file():
            raise FileNotFoundError(
                f"需要提供参考音色音频（ref_audio），或在 {default_wav} 放置默认参考音频。"
            )
        ref_path = default_wav
    if not ref_path.is_file():
        raise FileNotFoundError(f"参考音频不存在: {ref_path}")

    ref_text = str(params.get("ref_text") or "").strip()
    if not ref_text:
        sidecar = ref_path.with_suffix(".txt")
        if sidecar.is_file():
            ref_text = sidecar.read_text(encoding="utf-8").strip()
    if not ref_text:
        raise ValueError("声音复刻需要参考音频对应的原话文本（ref_text）。")

    speed = max(0.5, min(2.0, float(params.get("speed") if params.get("speed") is not None else 1.0)))
    lang_code = str(params.get("lang_code") or "zh")
    instruct = str(params.get("instruct") or "").strip() or None

    out_dir = outputs_root / "25_语音实验室"
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    out_path = out_dir / f"tts_code_{ts}.wav"

    t0 = time.perf_counter()
    import numpy as np  # type: ignore[import-not-found]
    import soundfile as sf  # type: ignore[import-not-found]
    from mlx_audio.tts.generate import load_audio  # type: ignore[import-not-found]
    from mlx_audio.tts.utils import load_model  # type: ignore[import-not-found]

    model = load_model(model_path=str(model_dir))
    sr = int(model.sample_rate)

    with tempfile.TemporaryDirectory(prefix="ml_tts_") as td:
        norm_ref = ref_path
        if ref_path.suffix.lower() not in {".wav", ".mp3", ".flac"}:
            ffmpeg = _find_ffmpeg(rc_root)
            if ffmpeg:
                dst = Path(td) / "ref_norm.wav"
                subprocess.run(
                    [ffmpeg, "-y", "-i", str(ref_path), "-ar", "24000", "-ac", "1", str(dst)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                norm_ref = dst

        ref_arr = load_audio(str(norm_ref), sample_rate=sr, volume_normalize=False)
        sentences = _split_tts_sentences(text)
        sent_audios: list[Any] = []
        for sent in sentences:
            gen_kwargs: dict[str, Any] = {
                "text": sent,
                "speed": speed,
                "lang_code": lang_code,
                "ref_audio": ref_arr,
                "ref_text": ref_text,
                "verbose": False,
            }
            if instruct:
                gen_kwargs["instruct_text"] = instruct
            try:
                results = model.generate(**gen_kwargs)
            except TypeError:
                gen_kwargs.pop("instruct_text", None)
                results = model.generate(**gen_kwargs)
            chunks = [np.asarray(r.audio, dtype=np.float32).reshape(-1) for r in results]
            if chunks:
                sent_audios.append(np.concatenate(chunks))

        if not sent_audios:
            raise RuntimeError("CosyVoice 未生成任何音频数据。")

        if len(sent_audios) == 1:
            full_audio = sent_audios[0]
        else:
            fade = max(1, int(sr * 0.01))
            pause = np.zeros(int(sr * 0.12), dtype=np.float32)
            out_segs: list[Any] = []
            for idx, seg in enumerate(sent_audios):
                s = seg.astype(np.float32, copy=True)
                if len(s) > fade * 2:
                    ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
                    s[:fade] *= ramp
                    s[-fade:] *= ramp[::-1]
                out_segs.append(s)
                if idx < len(sent_audios) - 1:
                    out_segs.append(pause)
            full_audio = np.concatenate(out_segs)

        sf.write(str(out_path), full_audio, sr)

    elapsed = round(time.perf_counter() - t0, 2)
    duration = round(len(full_audio) / sr, 2)
    return {
        "ok": True,
        "kind": "audio",
        "output_text": f"直接代码合成完成 ({model_key}, 时长 {duration}s, 耗时 {elapsed}s)",
        "output_path": str(out_path),
        "metrics": {
            "execution_mode": "code",
            "model": model_key,
            "duration_sec": duration,
            "elapsed_sec": elapsed,
            "sample_rate": sr,
        },
        "data": {
            "model": model_key,
            "output_path": str(out_path),
            "duration_sec": duration,
            "elapsed_sec": elapsed,
            "sample_rate": sr,
        },
    }


# ---------------------------------------------------------------------------
# 5. Local Embedding (Qwen3-Embedding-0.6B directly in .venv)
# ---------------------------------------------------------------------------


def _run_embedding(instruction: str, params: dict[str, Any], rc_root: Path) -> dict[str, Any]:
    docs = _parse_documents(params.get("documents"))
    query_text = instruction.strip() or str(params.get("query") or "").strip()
    if not query_text and not docs:
        raise ValueError("请输入查询文本（instruction）和/或候选文档（documents）。")

    model_dir = rc_root / "checkpoints" / "Qwen3-Embedding-0.6B-bf16"
    if not model_dir.exists():
        raise FileNotFoundError(f"Embedding 模型目录不存在: {model_dir}")

    dims = int(params["dimensions"]) if params.get("dimensions") not in (None, "") else None

    t0 = time.perf_counter()
    import mlx.core as mx  # type: ignore[import-not-found]
    from mlx_embeddings.utils import load  # type: ignore[import-not-found]

    model, tokenizer = load(str(model_dir))

    def _encode(texts: list[str], *, is_query: bool) -> list[list[float]]:
        task = str(params.get("embed_instruction") or DEFAULT_EMBED_INSTRUCTION).strip()
        vectors: list[Any] = []
        for raw_t in texts:
            inp = f"Instruct: {task}\nQuery:{raw_t}" if is_query else raw_t
            ids = tokenizer(inp, return_tensors="mlx", truncation=True, max_length=2048)
            emb = model(ids["input_ids"], attention_mask=ids["attention_mask"]).text_embeds[0].astype(mx.float32)
            if dims is not None and 0 < dims < emb.shape[0]:
                emb = emb[:dims]
                emb = emb / (mx.sqrt(mx.sum(emb * emb)) + 1e-12)
            vectors.append(emb)
        stacked = mx.stack(vectors)
        mx.eval(stacked)
        return stacked.tolist()

    if query_text and docs:
        q_vec = _encode([query_text], is_query=True)[0]
        d_vecs = _encode(docs, is_query=False)
        matches = [
            {"text": doc, "score": _cosine_similarity(q_vec, vec)}
            for doc, vec in zip(docs, d_vecs, strict=False)
        ]
        matches.sort(key=lambda item: float(item["score"]), reverse=True)
        elapsed = round(time.perf_counter() - t0, 2)
        summary = "\n".join(f"[{m['score']:.4f}] {m['text']}" for m in matches)
        return {
            "ok": True,
            "kind": "embedding",
            "output_text": summary,
            "metrics": {
                "execution_mode": "code",
                "dimension": len(q_vec),
                "document_count": len(docs),
                "top_score": matches[0]["score"] if matches else 0.0,
                "elapsed_sec": elapsed,
            },
            "data": {"query": query_text, "matches": matches},
        }

    texts = _parse_documents(query_text) if "\n" in query_text else ([query_text] if query_text else docs)
    vecs = _encode(texts, is_query=bool(params.get("is_query", False)))
    first_vec = vecs[0] if vecs else []
    head = [round(float(v), 5) for v in first_vec[:8]]
    elapsed = round(time.perf_counter() - t0, 2)
    return {
        "ok": True,
        "kind": "embedding",
        "output_text": f"Embedded {len(vecs)} text(s), dim={len(first_vec)}, head={head}",
        "metrics": {
            "execution_mode": "code",
            "dimension": len(first_vec),
            "count": len(vecs),
            "elapsed_sec": elapsed,
        },
        "data": {"texts": texts, "head": head},
    }


# ---------------------------------------------------------------------------
# 6. Local Time Series Forecasting (TimesFM 3.0 MLX / 2.5 / Chronos-2 in .venv)
# ---------------------------------------------------------------------------


def _run_timeseries(instruction: str, params: dict[str, Any], rc_root: Path) -> dict[str, Any]:
    series_src = params.get("series") if params.get("series") not in (None, "") else instruction
    series = _parse_numeric_series(series_src)
    if len(series) < 2:
        raise ValueError("请输入至少 2 个数值的时间序列（逗号或空格分隔）。")

    horizon = max(1, min(int(params.get("horizon") or 12), 1024))
    model_key = str(params.get("model") or "timesfm3-mlx").strip().lower()
    return_quantiles = bool(params.get("return_quantiles", True))

    rc_str = str(rc_root)
    tsfm_src = str(rc_root / "checkpoints" / "timesfm" / "src")
    for p in (tsfm_src, rc_str):
        if p not in sys.path:
            sys.path.insert(0, p)

    t0 = time.perf_counter()
    import numpy as np  # type: ignore[import-not-found]

    quantiles_out: Any = None
    quantile_levels: list[float] | None = None

    if model_key in {"timesfm3-mlx", "timesfm3"}:
        ckpt_dir = str(rc_root / "checkpoints" / "timesfm-3.0-pytorch")
        if model_key == "timesfm3-mlx":
            from timesfm3.mlx import TimesFM3Forecaster  # type: ignore[import-not-found]

            forecaster = TimesFM3Forecaster.from_pretrained(ckpt_dir, per_core_batch_size=4, compile=True)
        else:
            from timesfm3 import TimesFM3Forecaster  # type: ignore[import-not-found]

            forecaster = TimesFM3Forecaster.from_pretrained(ckpt_dir)
        out = forecaster.predict(
            np.array(series, dtype=np.float32),
            horizon=horizon,
            return_quantiles=return_quantiles,
        )
        forecast = [round(float(x), 4) for x in out.forecast.tolist()]
        if return_quantiles and getattr(out, "quantiles", None) is not None:
            quantiles_out = out.quantiles.tolist()
            quantile_levels = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]
    elif model_key == "tsfm25":
        from servers import tsfm25  # type: ignore[import-not-found]

        tsfm25.load_model()
        resp = tsfm25.predict(tsfm25.PredictRequest(series=series, horizon=horizon, return_quantiles=return_quantiles))
        forecast = [round(float(x), 4) for x in resp.result.forecast]
        quantiles_out = resp.result.quantiles
        quantile_levels = resp.result.quantile_levels
    elif model_key == "chronos2":
        from servers import chronos2  # type: ignore[import-not-found]

        chronos2.load_model()
        resp = chronos2.predict(chronos2.PredictRequest(series=series, horizon=horizon, return_quantiles=return_quantiles))
        forecast = [round(float(x), 4) for x in resp.result.forecast]
        quantiles_out = resp.result.quantiles
        quantile_levels = resp.result.quantile_levels
    else:
        raise ValueError(f"不支持的时序模型: {model_key}（可选: timesfm3-mlx, timesfm3, tsfm25, chronos2）")

    elapsed = round(time.perf_counter() - t0, 2)
    return {
        "ok": True,
        "kind": "forecast",
        "output_text": ", ".join(str(x) for x in forecast),
        "metrics": {
            "execution_mode": "code",
            "model": model_key,
            "input_len": len(series),
            "horizon": len(forecast),
            "elapsed_sec": elapsed,
        },
        "data": {
            "input_series": series,
            "forecast": forecast,
            "quantiles": quantiles_out,
            "quantile_levels": quantile_levels,
            "model": model_key,
        },
    }


def dispatch_code_inference(payload: dict[str, Any]) -> dict[str, Any]:
    """Run one-shot direct inference for a given payload dict."""
    _enforce_offline_env()
    service_id = str(payload.get("service_id") or "").strip()
    instruction = str(payload.get("instruction") or "")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
    rc_root = Path(str(payload.get("research_cli_root") or "/Users/chenxiang/Downloads/Git/research-cli")).expanduser()
    outputs_root = Path(str(payload.get("outputs_root") or (rc_root / "outputs"))).expanduser()
    voices_dir = Path(str(payload.get("voices_dir") or (Path.home() / ".moonlight" / "voices"))).expanduser()

    if service_id in {"qwen35-9b", "qwen35-4b"}:
        return _run_qwen_llm(service_id, instruction, params, rc_root)
    if service_id == "mflux-image":
        return _run_mflux_image(instruction, params, rc_root, outputs_root)
    if service_id == "stt":
        return _run_stt(instruction, params, rc_root)
    if service_id == "tts":
        return _run_tts(instruction, params, rc_root, outputs_root, voices_dir)
    if service_id == "embedding":
        return _run_embedding(instruction, params, rc_root)
    if service_id == "timeseries":
        return _run_timeseries(instruction, params, rc_root)
    raise ValueError(f"Unsupported direct code inference service: {service_id}")


def main() -> None:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise TypeError("stdin payload must be a JSON object")
        result = dispatch_code_inference(payload)
    except Exception as exc:  # noqa: BLE001
        result = {"ok": False, "kind": "error", "error": str(exc)}

    sys.stdout.write(f"\n{RESULT_START}\n{json.dumps(result, ensure_ascii=False)}\n{RESULT_END}\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
