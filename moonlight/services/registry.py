"""Declarative registry of local offline inference services locked to research-cli."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from moonlight.config import (
    DEFAULT_RESEARCH_CLI_ROOT,
    MoonlightConfig,
    get_repo_root,
)

ServiceTier = Literal["light", "medium", "heavy"]

SERVICE_ORDER: tuple[str, ...] = (
    "qwen35-9b",
    "qwen35-4b",
    "mflux-image",
    "embedding",
    "stt",
    "tts",
    "timeseries",
)


class ServiceSpec(BaseModel):
    """Static configuration and launch specification for a local inference service."""

    id: str
    name: str
    category: str
    description: str
    port: int
    venv: str
    python_bin: Path
    model_name: str
    cmd: list[str]
    est_memory_gb: float
    tier: ServiceTier
    port_group: str | None = None
    idle_unload_minutes: int = 15
    health_url: str
    base_url: str
    supports_unload: bool = False
    unload_url: str | None = None
    load_url: str | None = None
    extra_env: dict[str, str] = Field(default_factory=dict)
    startup_timeout_sec: float = 120.0


def _venv_python(research_cli_root: Path, venv_name: str) -> Path:
    return research_cli_root / venv_name / "bin" / "python"


def _has_optiq_binary(research_cli_root: Path) -> bool:
    venv_dir = research_cli_root / ".venv-optiq"
    optiq_bin = venv_dir / "bin" / "optiq"
    if optiq_bin.is_file():
        return True
    # Only fall back to mlx-lm when .venv-optiq actually exists on disk without optiq.
    return not venv_dir.is_dir()


def _build_qwen_cmd(
    *,
    python_bin: Path,
    model_alias: str,
    port: int,
    use_optiq: bool,
) -> list[str]:
    if use_optiq:
        return [
            str(python_bin),
            "-m",
            "servers.qwen_server",
            "--backend",
            "optiq",
            "--model",
            model_alias,
            "--mtp",
            "--no-thinking",
            "--port",
            str(port),
        ]
    return [
        str(python_bin),
        "-m",
        "servers.qwen_server",
        "--backend",
        "mlx-lm",
        "--model",
        model_alias,
        "--no-thinking",
        "--port",
        str(port),
    ]


def build_service_registry(
    config: MoonlightConfig | None = None,
    *,
    research_cli_root: Path | None = None,
    outputs_root: Path | None = None,
    repo_root: Path | None = None,
    use_optiq: bool | None = None,
) -> dict[str, ServiceSpec]:
    """Build the 7 locked service definitions for local offline inference."""
    rc_root = (
        research_cli_root
        or (config.research_cli_root if config is not None else None)
        or Path(os.environ.get("RESEARCH_CLI_ROOT", str(DEFAULT_RESEARCH_CLI_ROOT))).expanduser()
    )
    out_root = (
        outputs_root
        or (config.outputs_root if config is not None else None)
        or (rc_root / "outputs")
    )
    moonlight_root = repo_root or get_repo_root()
    optiq_enabled = _has_optiq_binary(rc_root) if use_optiq is None else use_optiq

    optiq_py = _venv_python(rc_root, ".venv-optiq")
    mflux_py = _venv_python(rc_root, ".venv-mflux")
    core_py = _venv_python(rc_root, ".venv")
    tts_py = _venv_python(rc_root, ".venv-tts")
    cosy_py = _venv_python(rc_root, ".venv-cosyvoice")

    existing_pypath = os.environ.get("PYTHONPATH", "")
    mflux_pypath = (
        f"{moonlight_root}{os.pathsep}{existing_pypath}"
        if existing_pypath
        else str(moonlight_root)
    )

    specs = [
        ServiceSpec(
            id="qwen35-9b",
            name="Qwen3.5 9B OptiQ",
            category="llm",
            description="Local 9B 4-bit MLX LLM (OpenAI/Anthropic compatible) on :8103",
            port=8103,
            venv=".venv-optiq",
            python_bin=optiq_py,
            model_name="Qwen3.5-9B-OptiQ-4bit",
            cmd=_build_qwen_cmd(
                python_bin=optiq_py,
                model_alias="9b",
                port=8103,
                use_optiq=optiq_enabled,
            ),
            est_memory_gb=7.5,
            tier="heavy",
            port_group="llm-8103",
            idle_unload_minutes=15,
            health_url="http://127.0.0.1:8103/v1/models",
            base_url="http://127.0.0.1:8103",
            supports_unload=False,
        ),
        ServiceSpec(
            id="qwen35-4b",
            name="Qwen3.5 4B OptiQ",
            category="llm",
            description="Lightweight local 4B 4-bit MLX LLM on :8103",
            port=8103,
            venv=".venv-optiq",
            python_bin=optiq_py,
            model_name="Qwen3.5-4B-OptiQ-4bit",
            cmd=_build_qwen_cmd(
                python_bin=optiq_py,
                model_alias="4b",
                port=8103,
                use_optiq=optiq_enabled,
            ),
            est_memory_gb=3.8,
            tier="medium",
            port_group="llm-8103",
            idle_unload_minutes=15,
            health_url="http://127.0.0.1:8103/v1/models",
            base_url="http://127.0.0.1:8103",
            supports_unload=False,
        ),
        ServiceSpec(
            id="mflux-image",
            name="Qwen-Image 2.1 (mflux)",
            category="image",
            description="100% offline MLX text-to-image & img2img generation on :8105",
            port=8105,
            venv=".venv-mflux",
            python_bin=mflux_py,
            model_name="Qwen-Image-2.1-mflux-q4",
            cmd=[
                str(mflux_py),
                "-m",
                "moonlight.services.mflux_worker",
                "--host",
                "127.0.0.1",
                "--port",
                "8105",
            ],
            est_memory_gb=8.5,
            tier="heavy",
            port_group=None,
            idle_unload_minutes=10,
            health_url="http://127.0.0.1:8105/health",
            base_url="http://127.0.0.1:8105",
            supports_unload=True,
            load_url="http://127.0.0.1:8105/load",
            unload_url="http://127.0.0.1:8105/unload",
            extra_env={
                "PYTHONPATH": mflux_pypath,
                "RESEARCH_CLI_ROOT": str(rc_root),
                "MOONLIGHT_OUTPUTS_ROOT": str(out_root),
                "HF_HUB_OFFLINE": "1",
                "TRANSFORMERS_OFFLINE": "1",
            },
        ),
        ServiceSpec(
            id="embedding",
            name="Qwen3 Embedding 0.6B",
            category="embedding",
            description="Local MLX OpenAI-compatible text embeddings & similarity on :8104",
            port=8104,
            venv=".venv",
            python_bin=core_py,
            model_name="Qwen3-Embedding-0.6B-bf16",
            cmd=[
                str(core_py),
                "-m",
                "servers.embedding_server",
                "--host",
                "127.0.0.1",
                "--port",
                "8104",
            ],
            est_memory_gb=1.5,
            tier="light",
            port_group=None,
            idle_unload_minutes=30,
            health_url="http://127.0.0.1:8104/health",
            base_url="http://127.0.0.1:8104",
            supports_unload=True,
            load_url="http://127.0.0.1:8104/load",
            unload_url="http://127.0.0.1:8104/unload",
        ),
        ServiceSpec(
            id="stt",
            name="SenseVoiceSmall STT",
            category="stt",
            description="Local MLX multilingual speech-to-text recognition on :8101",
            port=8101,
            venv=".venv-tts",
            python_bin=tts_py,
            model_name="SenseVoiceSmall",
            cmd=[
                str(tts_py),
                "-m",
                "servers.stt_server",
                "--host",
                "127.0.0.1",
                "--port",
                "8101",
            ],
            est_memory_gb=1.0,
            tier="light",
            port_group=None,
            idle_unload_minutes=30,
            health_url="http://127.0.0.1:8101/health",
            base_url="http://127.0.0.1:8101",
            supports_unload=True,
            load_url="http://127.0.0.1:8101/load",
            unload_url="http://127.0.0.1:8101/unload",
        ),
        ServiceSpec(
            id="tts",
            name="CosyVoice2/3 TTS",
            category="tts",
            description="Local MLX zero-shot voice cloning & speech synthesis on :8102",
            port=8102,
            venv=".venv-cosyvoice",
            python_bin=cosy_py,
            model_name="CosyVoice3-0.5B-fp16",
            cmd=[
                str(cosy_py),
                "-m",
                "servers.tts_server",
                "--host",
                "127.0.0.1",
                "--port",
                "8102",
            ],
            est_memory_gb=1.8,
            tier="light",
            port_group=None,
            idle_unload_minutes=20,
            health_url="http://127.0.0.1:8102/health",
            base_url="http://127.0.0.1:8102",
            supports_unload=True,
            load_url="http://127.0.0.1:8102/load",
            unload_url="http://127.0.0.1:8102/unload",
        ),
        ServiceSpec(
            id="timeseries",
            name="TimesFM / Chronos Forecasting",
            category="timeseries",
            description="Local time-series forecasting (TimesFM 3.0 MLX / 2.5 / Chronos-2) on :8000",
            port=8000,
            venv=".venv",
            python_bin=core_py,
            model_name="timesfm3-mlx,tsfm25,chronos2",
            cmd=[
                str(core_py),
                "-m",
                "servers.main",
                "--models",
                "timesfm3-mlx,tsfm25,chronos2",
                "--host",
                "127.0.0.1",
                "--port",
                "8000",
            ],
            est_memory_gb=2.5,
            tier="medium",
            port_group=None,
            idle_unload_minutes=20,
            health_url="http://127.0.0.1:8000/health",
            base_url="http://127.0.0.1:8000",
            supports_unload=False,
        ),
    ]
    return {spec.id: spec for spec in specs}


def get_service_spec(
    service_id: str,
    config: MoonlightConfig | None = None,
) -> ServiceSpec:
    """Look up a single service specification by ID."""
    registry = build_service_registry(config=config)
    if service_id not in registry:
        available = ", ".join(registry.keys())
        raise KeyError(f"Unknown service {service_id!r}. Available: {available}")
    return registry[service_id]
