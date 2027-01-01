"""Standalone stdlib HTTP worker for offline mflux image generation (:8105).

CRITICAL ISOLATION RULE:
  This module runs inside research-cli/.venv-mflux and MUST ONLY import Python
  stdlib modules at top level (plus lazy `mflux`/`mlx` imports inside handlers).
  NEVER import fastapi, uvicorn, pydantic, httpx, or moonlight runtime modules here.
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import os
import random
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

DEFAULT_RESEARCH_CLI_ROOT = Path("/Users/chenxiang/Downloads/Git/research-cli")
DEFAULT_MODEL_SUBPATH = Path("checkpoints") / "Qwen-Image-2.1-mflux-q4"
DEFAULT_OUTPUT_SUBPATH = Path("17_AI图像工作室") / "generated"

# (base_edge, steps)
PRESETS: dict[str, tuple[int, int]] = {
    "fast": (512, 16),
    "balanced": (768, 24),
    "hq": (1024, 30),
    "ultra": (1024, 40),
}

ASPECT_RATIOS: dict[str, tuple[int, int]] = {
    "1:1": (1, 1),
    "16:9": (16, 9),
    "9:16": (9, 16),
    "4:3": (4, 3),
    "3:4": (3, 4),
    "3:2": (3, 2),
    "2:3": (2, 3),
}


def _reject_json_constant(val: str) -> Any:
    raise ValueError(f"Invalid JSON numeric constant: {val}")


class PathContainmentError(ValueError):
    """Raised when an output path escapes the configured outputs_root."""


def _parse_strict_int(
    value: Any,
    name: str,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
) -> int:
    if isinstance(value, bool):
        raise TypeError(f"{name} must be an integer, not bool")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped or not re.fullmatch(r"[+-]?\d+", stripped):
            raise ValueError(f"{name} must be an integer")
        parsed = int(stripped)
    else:
        raise TypeError(f"{name} must be an integer")
    if min_val is not None and parsed < min_val:
        raise ValueError(f"{name} must be >= {min_val}, got {parsed}")
    if max_val is not None and parsed > max_val:
        raise ValueError(f"{name} must be <= {max_val}, got {parsed}")
    return parsed


def _parse_strict_float(
    value: Any,
    name: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
) -> float:
    if isinstance(value, bool):
        raise TypeError(f"{name} must be a number, not bool")
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        try:
            parsed = float(value.strip())
        except ValueError as exc:
            raise ValueError(f"{name} must be a valid number") from exc
    else:
        raise TypeError(f"{name} must be a number")
    if not math.isfinite(parsed):
        raise ValueError(f"{name} must be finite")
    if min_val is not None and parsed < min_val:
        raise ValueError(f"{name} must be >= {min_val}, got {parsed}")
    if max_val is not None and parsed > max_val:
        raise ValueError(f"{name} must be <= {max_val}, got {parsed}")
    return parsed


def _round_to_16(value: float) -> int:
    return max(256, round(value / 16.0) * 16)


def resolve_dimensions(
    preset: str = "balanced",
    aspect: str | None = None,
    width: int | None = None,
    height: int | None = None,
) -> tuple[int, int]:
    """Compute 16-pixel-aligned dimensions from preset, aspect ratio, or explicit size."""
    if preset not in PRESETS:
        valid = ", ".join(PRESETS.keys())
        raise ValueError(f"Unsupported preset {preset!r}; choose from: {valid}")
    if width is not None and (width <= 0 or width > 2048):
        raise ValueError(f"width must be between 1 and 2048, got {width}")
    if height is not None and (height <= 0 or height > 2048):
        raise ValueError(f"height must be between 1 and 2048, got {height}")

    base_edge, _ = PRESETS[preset]

    if width is not None and height is not None:
        w, h = _round_to_16(width), _round_to_16(height)
    elif aspect:
        if aspect not in ASPECT_RATIOS:
            valid = ", ".join(ASPECT_RATIOS.keys())
            raise ValueError(f"Unsupported aspect ratio {aspect!r}; choose from: {valid}")
        rw, rh = ASPECT_RATIOS[aspect]
        if rw >= rh:
            calc_w = width if width is not None else base_edge
            calc_h = height if height is not None else _round_to_16(calc_w * rh / rw)
        else:
            calc_h = height if height is not None else base_edge
            calc_w = width if width is not None else _round_to_16(calc_h * rw / rh)
        w, h = _round_to_16(calc_w), _round_to_16(calc_h)
    else:
        w, h = _round_to_16(width or base_edge), _round_to_16(height or base_edge)

    if w <= 0 or w > 2048 or h <= 0 or h > 2048:
        raise ValueError(f"Resolved dimensions {w}x{h} exceed allowed range 1..2048")
    return w, h


def _slugify(text: str, max_len: int = 24) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", text.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return (cleaned[:max_len] or "image").strip("_")


def _enforce_offline_env() -> dict[str, str]:
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    env = os.environ.copy()
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    return env


def _get_mlx_peak_memory_gb() -> float:
    try:
        import mlx.core as mx  # type: ignore[import-not-found]

        return round(float(mx.get_peak_memory()) / (1024**3), 2)
    except Exception:  # noqa: BLE001
        return 0.0


def _clear_mlx_cache() -> None:
    try:
        import mlx.core as mx  # type: ignore[import-not-found]

        mx.clear_cache()
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"[mflux-worker] mlx cache clear skipped: {exc}\n")


def _is_qwen21_checkpoint(target: Path) -> bool:
    """Detect whether a local mflux checkpoint uses the Qwen-Image-2.1 layout."""
    if (target / "processor").is_dir():
        return True
    name = target.name.lower()
    return "2.1" in name or "qwen21" in name or "qwen-image-21" in name


def _build_mflux_model(target: Path) -> Any:
    """Lazily instantiate the matching mflux QwenImage21 / QwenImage model."""
    from mflux.models.common.config.model_config import ModelConfig  # type: ignore

    if _is_qwen21_checkpoint(target):
        from mflux.models.qwen21.variants.txt2img.qwen_image_21 import (  # type: ignore
            QwenImage21,
        )

        model_cfg = (
            ModelConfig.qwen_image_21()
            if hasattr(ModelConfig, "qwen_image_21")
            else ModelConfig.from_name("qwen-image-2.1")
        )
        return QwenImage21(model_path=str(target), model_config=model_cfg)

    from mflux.models.qwen.variants.txt2img.qwen_image import QwenImage  # type: ignore

    return QwenImage(model_path=str(target), model_config=ModelConfig.from_name("qwen-image"))


class MfluxWorkerState:
    """Thread-safe state & inference engine wrapper for mflux image generation."""

    def __init__(
        self,
        *,
        research_cli_root: Path | None = None,
        outputs_root: Path | None = None,
        model_path: Path | None = None,
        loader_fn: Callable[[Path], Any] | None = None,
        unloader_fn: Callable[[Any], None] | None = None,
        generator_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.research_cli_root = (
            research_cli_root
            or Path(os.environ.get("RESEARCH_CLI_ROOT", str(DEFAULT_RESEARCH_CLI_ROOT))).expanduser()
        )
        self.outputs_root = (
            outputs_root
            or Path(
                os.environ.get(
                    "MOONLIGHT_OUTPUTS_ROOT",
                    str(self.research_cli_root / "outputs"),
                )
            ).expanduser()
        )
        self.model_path = model_path or (self.research_cli_root / DEFAULT_MODEL_SUBPATH)
        self._loader_fn = loader_fn
        self._unloader_fn = unloader_fn
        self._generator_fn = generator_fn

        self._lock = threading.Lock()
        self.model_instance: Any = None
        self.loaded: bool = False
        self.loaded_at: float | None = None
        self.peak_memory_gb: float = 0.0

    def health(self) -> dict[str, Any]:
        with self._lock:
            peak = self.peak_memory_gb
            if self.loaded and self._loader_fn is None:
                live_peak = _get_mlx_peak_memory_gb()
                if live_peak > 0:
                    peak = live_peak
            return {
                "ok": True,
                "service": "mflux-image",
                "loaded": self.loaded,
                "model_path": str(self.model_path),
                "peak_memory_gb": peak,
                "loaded_at": self.loaded_at,
            }

    def load(self, model_path: str | None = None) -> dict[str, Any]:
        _enforce_offline_env()
        target = Path(model_path).expanduser() if model_path else self.model_path
        if not target.is_absolute():
            target = (self.research_cli_root / target).resolve()

        with self._lock:
            if self.loaded and self.model_path == target:
                return {
                    "ok": True,
                    "loaded": True,
                    "model_path": str(self.model_path),
                    "cached": True,
                }

            t0 = time.perf_counter()
            if self._loader_fn is not None:
                self.model_instance = self._loader_fn(target)
                self.model_path = target
                self.loaded = True
                self.loaded_at = time.time()
                return {
                    "ok": True,
                    "loaded": True,
                    "model_path": str(self.model_path),
                    "cached": False,
                    "load_sec": round(time.perf_counter() - t0, 2),
                }

            if not target.exists():
                raise FileNotFoundError(f"mflux model directory does not exist: {target}")

            self.model_instance = _build_mflux_model(target)
            self.model_path = target
            self.loaded = True
            self.loaded_at = time.time()
            self.peak_memory_gb = _get_mlx_peak_memory_gb()
            return {
                "ok": True,
                "loaded": True,
                "model_path": str(self.model_path),
                "cached": False,
                "load_sec": round(time.perf_counter() - t0, 2),
            }

    def unload(self) -> dict[str, Any]:
        with self._lock:
            instance = self.model_instance
            self.model_instance = None
            self.loaded = False
            self.loaded_at = None
            self.peak_memory_gb = 0.0
            if self._unloader_fn is not None and instance is not None:
                self._unloader_fn(instance)
            gc.collect()
            _clear_mlx_cache()
        return {"ok": True, "loaded": False}

    def _resolve_contained_output_dir(self, raw_dir: Any) -> Path:
        if not isinstance(raw_dir, str) or not raw_dir.strip():
            raise ValueError("output_dir must be a non-empty string")
        raw_path = Path(raw_dir.strip()).expanduser()
        if ".." in raw_path.parts:
            raise PathContainmentError("output_dir must not contain '..' traversal segments")
        allowed_root = Path(os.path.realpath(str(self.outputs_root)))
        candidate = raw_path if raw_path.is_absolute() else (allowed_root / raw_path)
        resolved = Path(os.path.realpath(str(candidate)))
        if resolved != allowed_root and not resolved.is_relative_to(allowed_root):
            raise PathContainmentError(
                f"output_dir escapes configured outputs_root: {resolved}"
            )
        return resolved

    def _resolve_contained_output_path(self, raw_path_val: Any) -> Path:
        if not isinstance(raw_path_val, str) or not raw_path_val.strip():
            raise ValueError("output_path must be a non-empty string")
        raw_path = Path(raw_path_val.strip()).expanduser()
        if ".." in raw_path.parts:
            raise PathContainmentError("output_path must not contain '..' traversal segments")
        allowed_root = Path(os.path.realpath(str(self.outputs_root)))
        default_dir = Path(os.path.realpath(str(self.outputs_root / DEFAULT_OUTPUT_SUBPATH)))
        candidate = raw_path if raw_path.is_absolute() else (default_dir / raw_path)
        resolved = Path(os.path.realpath(str(candidate)))
        if resolved == allowed_root or not resolved.is_relative_to(allowed_root):
            raise PathContainmentError(
                f"output_path escapes configured outputs_root: {resolved}"
            )
        return resolved

    def generate(self, payload: dict[str, Any]) -> dict[str, Any]:
        env = _enforce_offline_env()

        raw_prompt = payload.get("prompt")
        if not isinstance(raw_prompt, str) or not raw_prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        prompt = raw_prompt.strip()

        raw_preset = payload.get("preset")
        preset = str(raw_preset) if raw_preset is not None else "balanced"
        aspect = payload.get("aspect")
        if aspect is not None and not isinstance(aspect, str):
            raise ValueError("aspect must be a string")

        raw_w = payload.get("width")
        raw_h = payload.get("height")
        width_val = (
            _parse_strict_int(raw_w, "width", min_val=1, max_val=2048)
            if raw_w is not None
            else None
        )
        height_val = (
            _parse_strict_int(raw_h, "height", min_val=1, max_val=2048)
            if raw_h is not None
            else None
        )
        width, height = resolve_dimensions(
            preset=preset,
            aspect=aspect,
            width=width_val,
            height=height_val,
        )

        _, default_steps = PRESETS[preset]
        steps = (
            _parse_strict_int(payload["steps"], "steps", min_val=1, max_val=100)
            if payload.get("steps") is not None
            else default_steps
        )
        seed = (
            _parse_strict_int(payload["seed"], "seed", min_val=0)
            if payload.get("seed") is not None
            else random.randint(1, 999_999_999)
        )
        negative_prompt = str(payload.get("negative_prompt") or "")
        if payload.get("guidance") is not None:
            guidance = _parse_strict_float(payload["guidance"], "guidance", min_val=0.0, max_val=50.0)
        else:
            guidance = 3.5 if negative_prompt else 1.0

        image_path_raw = payload.get("image_path")
        image_path = Path(str(image_path_raw)).expanduser() if image_path_raw else None
        if image_path is not None and not image_path.is_absolute():
            image_path = (self.research_cli_root / image_path).resolve()
        image_strength = (
            _parse_strict_float(payload["image_strength"], "image_strength", min_val=0.0, max_val=1.0)
            if payload.get("image_strength") is not None
            else 0.6
        )

        if payload.get("output_path") is not None:
            out_path = self._resolve_contained_output_path(payload["output_path"])
        else:
            base_out_dir = (
                self._resolve_contained_output_dir(payload["output_dir"])
                if payload.get("output_dir") is not None
                else (self.outputs_root / DEFAULT_OUTPUT_SUBPATH)
            )
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            slug = _slugify(prompt)
            out_path = base_out_dir / f"local_qwen21_{ts}_{slug}_s{seed}.png"

        out_path.parent.mkdir(parents=True, exist_ok=True)

        req_params: dict[str, Any] = {
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "preset": preset,
            "width": width,
            "height": height,
            "steps": steps,
            "seed": seed,
            "guidance": guidance,
            "image_path": str(image_path) if image_path is not None else None,
            "image_strength": image_strength if image_path is not None else None,
            "output_path": str(out_path),
            "model_path": str(self.model_path),
            "low_ram": bool(payload.get("low_ram", True)),
        }

        t0 = time.perf_counter()
        if self._generator_fn is not None:
            with self._lock:
                self.loaded = True
                if self.loaded_at is None:
                    self.loaded_at = time.time()
                result = self._generator_fn(req_params)
            elapsed = round(time.perf_counter() - t0, 2)
            out = {
                "ok": True,
                "output_path": str(result.get("output_path", out_path)),
                "width": int(result.get("width", width)),
                "height": int(result.get("height", height)),
                "steps": int(result.get("steps", steps)),
                "seed": int(result.get("seed", seed)),
                "guidance": float(result.get("guidance", guidance)),
                "elapsed_sec": float(result.get("elapsed_sec", elapsed)),
            }
            return out

        # Real execution path: try resident QwenImage instance first, or fall back to CLI binary
        with self._lock:
            if not self.loaded or self.model_instance is None:
                mflux_cli = self.research_cli_root / ".venv-mflux" / "bin" / "mflux-generate-qwen-2.1"
                if mflux_cli.is_file() and req_params["low_ram"]:
                    base_model = "qwen-image-2.1" if _is_qwen21_checkpoint(self.model_path) else "qwen-image"
                    cmd = [
                        str(mflux_cli),
                        "--model",
                        str(self.model_path),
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
                        err_msg = (proc.stderr or proc.stdout or "").strip()
                        raise RuntimeError(
                            f"mflux-generate-qwen-2.1 failed (exit {proc.returncode}): {err_msg}"
                        )
                else:
                    # Load via lazy mflux import inside lock
                    if self.model_instance is None:
                        self.model_instance = _build_mflux_model(self.model_path)
                        self.loaded = True
                        self.loaded_at = time.time()

                    generated = self.model_instance.generate_image(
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
                    self.peak_memory_gb = _get_mlx_peak_memory_gb()
            else:
                generated = self.model_instance.generate_image(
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
                self.peak_memory_gb = _get_mlx_peak_memory_gb()

        elapsed = round(time.perf_counter() - t0, 2)
        return {
            "ok": True,
            "output_path": str(out_path),
            "width": width,
            "height": height,
            "steps": steps,
            "seed": seed,
            "guidance": guidance,
            "elapsed_sec": elapsed,
        }


def make_request_handler(state: MfluxWorkerState) -> type[BaseHTTPRequestHandler]:
    """Build a BaseHTTPRequestHandler bound to a specific MfluxWorkerState."""

    class MfluxRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep stdout/stderr concise for service logs
            sys.stderr.write(f"[mflux-worker] {format % args}\n")

        def _send_json(self, status_code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length_hdr = self.headers.get("Content-Length", "0").strip()
            content_length = int(length_hdr) if length_hdr.isdigit() else 0
            if content_length <= 0:
                return {}
            raw = self.rfile.read(content_length)
            if not raw.strip():
                return {}
            parsed = json.loads(raw.decode("utf-8"), parse_constant=_reject_json_constant)
            if not isinstance(parsed, dict):
                raise TypeError("JSON body must be an object")
            return parsed

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/health":
                self._send_json(200, state.health())
                return
            self._send_json(404, {"ok": False, "error": f"Not found: {path}"})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            try:
                body = self._read_json_body()
            except (TypeError, ValueError) as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return
            except json.JSONDecodeError as exc:
                self._send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
                return

            if path == "/load":
                try:
                    res = state.load(body.get("model_path"))
                    self._send_json(200, res)
                except FileNotFoundError as exc:
                    self._send_json(404, {"ok": False, "error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"ok": False, "error": str(exc)})
                return

            if path == "/unload":
                try:
                    self._send_json(200, state.unload())
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"ok": False, "error": str(exc)})
                return

            if path == "/generate":
                try:
                    res = state.generate(body)
                    self._send_json(200, res)
                except PathContainmentError as exc:
                    self._send_json(403, {"ok": False, "error": str(exc)})
                except (TypeError, ValueError) as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                except FileNotFoundError as exc:
                    self._send_json(404, {"ok": False, "error": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"ok": False, "error": str(exc)})
                return

            self._send_json(404, {"ok": False, "error": f"Not found: {path}"})

    return MfluxRequestHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8105,
    state: MfluxWorkerState | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer without starting the forever loop (test-friendly)."""
    worker_state = state or MfluxWorkerState()
    handler_cls = make_request_handler(worker_state)
    ThreadingHTTPServer.allow_reuse_address = True
    return ThreadingHTTPServer((host, port), handler_cls)


def main() -> None:
    parser = argparse.ArgumentParser(description="Moonlight Offline mflux Image Worker (:8105)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8105)
    parser.add_argument("--research-cli-root", default=None)
    parser.add_argument("--outputs-root", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--preload", action="store_true")
    args = parser.parse_args()

    state = MfluxWorkerState(
        research_cli_root=Path(args.research_cli_root).expanduser()
        if args.research_cli_root
        else None,
        outputs_root=Path(args.outputs_root).expanduser() if args.outputs_root else None,
        model_path=Path(args.model).expanduser() if args.model else None,
    )
    if args.preload:
        state.load()

    server = create_server(host=args.host, port=args.port, state=state)
    sys.stderr.write(f"[mflux-worker] listening on http://{args.host}:{args.port}\n")
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
