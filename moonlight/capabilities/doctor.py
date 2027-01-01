"""Strictly read-only environment & local capability health diagnostics (`moonlight doctor`)."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Any, Literal

import psutil
from pydantic import BaseModel, Field
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from moonlight.config import (
    DEFAULT_OBSIDIAN_VAULT_ROOT,
    MoonlightConfig,
    MoonlightPaths,
    load_config,
    mask_secret_preview,
    redact_secrets,
    resolve_env_map,
)

CheckStatus = Literal["ok", "warn", "error"]

VENV_SPECS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (".venv", "Core / TimeSeries / Embedding", ("mlx_embeddings", "fastapi")),
    (".venv-optiq", "Qwen3.5 OptiQ & Harness-RL", ("optiq", "mlx_lm")),
    (".venv-tts", "STT (SenseVoiceSmall / Qwen3-TTS)", ("mlx_audio",)),
    (".venv-cosyvoice", "TTS / Voice Clone (CosyVoice2/3)", ("mlx_audio_plus", "mlx_audio")),
    (".venv-mflux", "Offline Image Gen (mflux)", ("mflux",)),
)

CHECKPOINT_NAMES: tuple[str, ...] = (
    "Qwen3.5-9B-OptiQ-4bit",
    "Qwen3.5-4B-OptiQ-4bit",
    "Qwen-Image-2.1-mflux-q4",
    "Qwen3-Embedding-0.6B-bf16",
    "SenseVoiceSmall",
    "CosyVoice3-0.5B-fp16",
    "CosyVoice2-0.5B-fp16",
    "timesfm-3.0-pytorch",
    "timesfm-2.5-200m-transformers",
    "chronos-2",
)

# (name, aliases, candidate_paths, version_args)
EXTERNAL_CLI_SPECS: tuple[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    ("media-cli", (), ("~/.local/bin/media-cli",), ("--version",)),
    ("codex", ("codex-cli",), ("/opt/homebrew/bin/codex", "~/.local/bin/codex"), ("--version",)),
    ("agy", ("antigravity-cli",), ("~/.local/bin/agy",), ("--version",)),
    ("hermes", ("hermes-cli",), ("~/.local/bin/hermes",), ("--version",)),
    ("mas", ("multi-agents",), ("~/.local/bin/mas",), ("--help",)),
    ("obsidian", ("obsidian-cli",), ("~/.local/bin/obsidian",), ("version",)),
)

API_KEY_CHECK_NAMES: tuple[tuple[str, str], ...] = (
    ("BRAIN_API_KEY", "Research Brain"),
    ("LITE_API_KEY", "Research Lite"),
    ("SMALL_API_KEY", "Research Small"),
    ("OPTIMIZER_API_KEY", "Research Optimizer"),
    ("VISION_API_KEY", "Research Vision"),
    ("OPENAI_API_KEY", "OpenAI"),
    ("ANTHROPIC_API_KEY", "Anthropic"),
    ("GEMINI_API_KEY", "Google Gemini"),
    ("DEEPSEEK_API_KEY", "DeepSeek"),
    ("ARK_API_KEY", "Volcengine Ark"),
    ("OPENROUTER_API_KEY", "OpenRouter"),
    ("DASHSCOPE_API_KEY", "Alibaba DashScope"),
    ("IMAGE_GEN_API_KEY", "Image Gen"),
    ("VIDEO_GEN_API_KEY", "Video Gen"),
    ("SEEDANCE_2_6_API_KEY", "Seedance 2.6"),
    ("SPEECH_API_KEY", "Speech API"),
    ("TAVILY_API_KEY", "Tavily Search"),
    ("GITHUB_TOKEN", "GitHub Token"),
)


class DoctorCheckItem(BaseModel):
    id: str
    group: str
    name: str
    status: CheckStatus
    message: str = ""
    path: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class DoctorGroupSummary(BaseModel):
    id: str
    title: str
    status: CheckStatus
    ok_count: int = 0
    warn_count: int = 0
    error_count: int = 0
    items: list[DoctorCheckItem] = Field(default_factory=list)


class DoctorReport(BaseModel):
    generated_at: str
    overall_status: CheckStatus
    ok: bool
    moonlight_home: str
    moonlight_home_exists: bool
    hardware: dict[str, Any] = Field(default_factory=dict)
    groups: dict[str, DoctorGroupSummary] = Field(default_factory=dict)
    summary: dict[str, int] = Field(default_factory=dict)


def _aggregate_status(items: list[DoctorCheckItem]) -> CheckStatus:
    if any(i.status == "error" for i in items):
        return "error"
    if any(i.status == "warn" for i in items):
        return "warn"
    return "ok"


def _summarize_group(group_id: str, title: str, items: list[DoctorCheckItem]) -> DoctorGroupSummary:
    return DoctorGroupSummary(
        id=group_id,
        title=title,
        status=_aggregate_status(items),
        ok_count=sum(1 for i in items if i.status == "ok"),
        warn_count=sum(1 for i in items if i.status == "warn"),
        error_count=sum(1 for i in items if i.status == "error"),
        items=items,
    )


def _inspect_venv_packages(venv_dir: Path, required_packages: tuple[str, ...]) -> dict[str, bool]:
    """Check installed packages inside a venv by scanning site-packages without executing code."""
    site_dirs = sorted(venv_dir.glob("lib/python*/site-packages"))
    if not site_dirs:
        return {pkg: False for pkg in required_packages}

    entries: set[str] = set()
    for site_dir in site_dirs:
        try:
            for child in site_dir.iterdir():
                name = child.name.lower()
                entries.add(name)
                if name.endswith(".dist-info"):
                    dist_base = name[: -len(".dist-info")].rsplit("-", 1)[0]
                    entries.add(dist_base.replace("-", "_"))
                if name.endswith(".py"):
                    entries.add(name[:-3])
        except OSError:
            continue

    result: dict[str, bool] = {}
    for pkg in required_packages:
        norm = pkg.lower().replace("-", "_")
        result[pkg] = norm in entries or pkg.lower() in entries
    return result


def _resolve_cli_binary(
    name: str,
    aliases: tuple[str, ...],
    candidates: tuple[str, ...],
) -> Path | None:
    for candidate_name in (name, *aliases):
        found = shutil.which(candidate_name)
        if found:
            return Path(found)
    for raw in candidates:
        p = Path(raw).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return p
    return None


def _probe_cli_version(
    binary: Path,
    version_args: tuple[str, ...],
    timeout_sec: float = 3.0,
) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [str(binary), *version_args],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        raw = (proc.stdout or proc.stderr or "").strip()
        first_line = raw.splitlines()[0].strip() if raw else ""
        if proc.returncode == 0:
            return True, first_line or "ok"
        return False, first_line or f"exit {proc.returncode}"
    except subprocess.TimeoutExpired:
        return False, f"timeout ({timeout_sec}s)"
    except OSError as exc:
        return False, str(exc)


def _check_hardware(config: MoonlightConfig) -> tuple[dict[str, Any], DoctorGroupSummary]:
    sys_name = platform.system()
    machine = platform.machine()
    vm = psutil.virtual_memory()
    total_gb = round(vm.total / (1024**3), 2)
    available_gb = round(vm.available / (1024**3), 2)
    is_apple_silicon = sys_name == "Darwin" and machine == "arm64"

    hw_info = {
        "os": sys_name,
        "os_release": platform.release(),
        "machine": machine,
        "python": platform.python_version(),
        "is_apple_silicon": is_apple_silicon,
        "total_ram_gb": total_gb,
        "available_ram_gb": available_gb,
        "local_models_budget_gb": config.memory_budget.local_models_memory_budget_gb,
    }

    items = [
        DoctorCheckItem(
            id="hw_arch",
            group="hardware",
            name="CPU / Architecture",
            status="ok" if is_apple_silicon else "warn",
            message=(
                f"Apple Silicon ({sys_name} {machine})"
                if is_apple_silicon
                else f"Non-Apple-Silicon host ({sys_name} {machine}); MLX features unavailable"
            ),
            details={"os": sys_name, "machine": machine, "is_apple_silicon": is_apple_silicon},
        ),
        DoctorCheckItem(
            id="hw_memory",
            group="hardware",
            name="Unified Memory",
            status="ok" if total_gb >= 24.0 else "warn",
            message=(
                f"{total_gb:.1f} GB total / {available_gb:.1f} GB available "
                f"(local model budget {config.memory_budget.local_models_memory_budget_gb:.1f} GB)"
            ),
            details={
                "total_ram_gb": total_gb,
                "available_ram_gb": available_gb,
                "budget_gb": config.memory_budget.local_models_memory_budget_gb,
            },
        ),
    ]
    return hw_info, _summarize_group("hardware", "1. Hardware & Memory", items)


def _check_research_venvs(config: MoonlightConfig) -> DoctorGroupSummary:
    root = config.research_cli_root
    items: list[DoctorCheckItem] = [
        DoctorCheckItem(
            id="research_cli_root",
            group="research_cli_venvs",
            name="research-cli root",
            status="ok" if root.is_dir() else "error",
            message="mounted" if root.is_dir() else f"missing directory: {root}",
            path=str(root),
        )
    ]

    for venv_name, purpose, req_pkgs in VENV_SPECS:
        venv_dir = root / venv_name
        py_bin = venv_dir / "bin" / "python"
        if not venv_dir.is_dir() or not py_bin.exists():
            items.append(
                DoctorCheckItem(
                    id=f"venv_{venv_name}",
                    group="research_cli_venvs",
                    name=f"{venv_name} ({purpose})",
                    status="error" if root.is_dir() else "warn",
                    message=f"python missing at {py_bin}",
                    path=str(venv_dir),
                    details={"packages": {p: False for p in req_pkgs}},
                )
            )
            continue

        pkg_status = _inspect_venv_packages(venv_dir, req_pkgs)
        missing_pkgs = [p for p, ok in pkg_status.items() if not ok]
        status: CheckStatus = "ok" if not missing_pkgs else "warn"
        msg = (
            f"ready ({', '.join(req_pkgs)})"
            if not missing_pkgs
            else f"python ok; missing packages: {', '.join(missing_pkgs)}"
        )
        items.append(
            DoctorCheckItem(
                id=f"venv_{venv_name}",
                group="research_cli_venvs",
                name=f"{venv_name} ({purpose})",
                status=status,
                message=msg,
                path=str(py_bin),
                details={"packages": pkg_status},
            )
        )

    return _summarize_group("research_cli_venvs", "2. research-cli & 5 Isolated Venvs", items)


def _check_checkpoints(config: MoonlightConfig) -> DoctorGroupSummary:
    ckpt_root = config.research_cli_root / "checkpoints"
    items: list[DoctorCheckItem] = []
    for name in CHECKPOINT_NAMES:
        ckpt_dir = ckpt_root / name
        exists = ckpt_dir.is_dir()
        items.append(
            DoctorCheckItem(
                id=f"ckpt_{name}",
                group="checkpoints",
                name=name,
                status="ok" if exists else "warn",
                message="present" if exists else f"missing at {ckpt_dir}",
                path=str(ckpt_dir),
                details={"exists": exists},
            )
        )
    return _summarize_group("checkpoints", "3. Local Model Checkpoints", items)


def _check_external_clis(
    *,
    probe_clis: bool = True,
    cli_timeout_sec: float = 3.0,
) -> DoctorGroupSummary:
    items: list[DoctorCheckItem] = []
    for name, aliases, candidates, version_args in EXTERNAL_CLI_SPECS:
        binary = _resolve_cli_binary(name, aliases, candidates)
        if binary is None:
            items.append(
                DoctorCheckItem(
                    id=f"cli_{name}",
                    group="external_clis",
                    name=name,
                    status="warn",
                    message="not found in PATH or standard locations",
                    path=None,
                    details={"aliases": list(aliases), "available": False, "version": None},
                )
            )
            continue

        if probe_clis:
            ok, version_msg = _probe_cli_version(binary, version_args, timeout_sec=cli_timeout_sec)
            items.append(
                DoctorCheckItem(
                    id=f"cli_{name}",
                    group="external_clis",
                    name=name,
                    status="ok" if ok else "warn",
                    message=version_msg,
                    path=str(binary),
                    details={
                        "aliases": list(aliases),
                        "available": ok,
                        "version": version_msg if ok else None,
                    },
                )
            )
        else:
            items.append(
                DoctorCheckItem(
                    id=f"cli_{name}",
                    group="external_clis",
                    name=name,
                    status="ok",
                    message=f"executable found ({binary})",
                    path=str(binary),
                    details={"aliases": list(aliases), "available": True, "version": None},
                )
            )

    return _summarize_group("external_clis", "4. External Local CLIs", items)


def _check_obsidian_vault(config: MoonlightConfig) -> DoctorGroupSummary:
    mounts = config.kb_mounts
    if not mounts:
        return _summarize_group(
            "obsidian_vault",
            "5. Obsidian Knowledge Base",
            [
                DoctorCheckItem(
                    id="kb_none",
                    group="obsidian_vault",
                    name="KB Mounts",
                    status="warn",
                    message="no knowledge base mounts configured",
                )
            ],
        )

    default_mount = next((m for m in mounts if m.is_default), mounts[0])
    env_vault = os.environ.get("OBSIDIAN_VAULT_ROOT")
    if env_vault and (
        not default_mount.path or default_mount.path == str(DEFAULT_OBSIDIAN_VAULT_ROOT)
    ):
        vault_path = Path(env_vault).expanduser()
    elif default_mount.path:
        vault_path = Path(default_mount.path).expanduser()
    elif env_vault:
        vault_path = Path(env_vault).expanduser()
    else:
        vault_path = DEFAULT_OBSIDIAN_VAULT_ROOT

    index_path = vault_path / default_mount.index_file
    template_path = vault_path / default_mount.daily_template
    daily_dir = vault_path / default_mount.daily_dir

    items = [
        DoctorCheckItem(
            id="kb_vault_root",
            group="obsidian_vault",
            name=f"Vault ({default_mount.name})",
            status="ok" if vault_path.is_dir() else "warn",
            message=(
                f"mounted (vault_id={default_mount.vault_id or 'local'})"
                if vault_path.is_dir()
                else f"missing vault directory: {vault_path}"
            ),
            path=str(vault_path),
            details={"vault_id": default_mount.vault_id, "mount_count": len(mounts)},
        ),
        DoctorCheckItem(
            id="kb_index_file",
            group="obsidian_vault",
            name=f"Index ({default_mount.index_file})",
            status="ok" if index_path.is_file() else "warn",
            message="readable" if index_path.is_file() else f"missing: {index_path}",
            path=str(index_path),
        ),
        DoctorCheckItem(
            id="kb_daily_template",
            group="obsidian_vault",
            name=f"Daily Template ({default_mount.daily_template})",
            status="ok" if template_path.is_file() else "warn",
            message="readable" if template_path.is_file() else f"missing: {template_path}",
            path=str(template_path),
            details={"daily_dir_exists": daily_dir.is_dir()},
        ),
    ]
    return _summarize_group("obsidian_vault", "5. Obsidian Knowledge Base", items)


def _check_evolution_bases(config: MoonlightConfig) -> DoctorGroupSummary:
    skill_opt = config.research_cli_root / "skills" / "skill-optimizer"
    harness_rl = config.research_cli_root / "harness_rl"
    rsi_cli = config.rsi_cli_root

    items = [
        DoctorCheckItem(
            id="evo_skill_optimizer",
            group="evolution_bases",
            name="skill-optimizer",
            status="ok" if (skill_opt / "SKILL.md").is_file() else "warn",
            message="ready" if (skill_opt / "SKILL.md").is_file() else f"missing at {skill_opt}",
            path=str(skill_opt),
        ),
        DoctorCheckItem(
            id="evo_harness_rl",
            group="evolution_bases",
            name="harness_rl",
            status="ok" if harness_rl.is_dir() else "warn",
            message="ready" if harness_rl.is_dir() else f"missing at {harness_rl}",
            path=str(harness_rl),
        ),
        DoctorCheckItem(
            id="evo_rsi_cli",
            group="evolution_bases",
            name="rsi-cli",
            status="ok" if (rsi_cli / "src").is_dir() or rsi_cli.is_dir() else "warn",
            message="ready" if rsi_cli.is_dir() else f"missing at {rsi_cli}",
            path=str(rsi_cli),
        ),
    ]
    return _summarize_group("evolution_bases", "6. Self-Evolution Bases", items)


def _check_api_keys(
    config: MoonlightConfig,
    paths: MoonlightPaths,
) -> DoctorGroupSummary:
    extra_keys = [p.api_key_env for p in config.providers.values() if p.api_key_env]
    env_values, env_sources = resolve_env_map(
        paths=paths,
        research_cli_root=config.research_cli_root,
        extra_keys=extra_keys,
    )

    seen_keys: set[str] = set()
    key_entries: list[tuple[str, str]] = []
    for key_name, label in API_KEY_CHECK_NAMES:
        seen_keys.add(key_name)
        key_entries.append((key_name, label))
    for provider in config.providers.values():
        if provider.api_key_env and provider.api_key_env not in seen_keys:
            seen_keys.add(provider.api_key_env)
            key_entries.append((provider.api_key_env, provider.display_name))

    items: list[DoctorCheckItem] = []
    for key_name, label in key_entries:
        val = env_values.get(key_name)
        source = env_sources.get(key_name, "missing")
        has_key = bool(val)
        preview = mask_secret_preview(val)
        items.append(
            DoctorCheckItem(
                id=f"key_{key_name.lower()}",
                group="api_keys",
                name=f"{key_name} ({label})",
                status="ok" if has_key else "warn",
                message=f"configured ({preview}) via {source}" if has_key else "not set",
                details={
                    "key_name": key_name,
                    "has_key": has_key,
                    "preview": preview,
                    "source": source,
                },
            )
        )

    return _summarize_group("api_keys", "7. API Key Readiness (Masked)", items)


def run_doctor(
    *,
    paths: MoonlightPaths | None = None,
    config: MoonlightConfig | None = None,
    probe_clis: bool = True,
    cli_timeout_sec: float = 3.0,
) -> DoctorReport:
    """Run all 7 read-only diagnostic checks without mutating MOONLIGHT_HOME or external trees."""
    resolved_paths = paths or MoonlightPaths.from_env()
    resolved_config = config or load_config(paths=resolved_paths, readonly=True)

    hw_info, hw_group = _check_hardware(resolved_config)
    groups: dict[str, DoctorGroupSummary] = {
        "hardware": hw_group,
        "research_cli_venvs": _check_research_venvs(resolved_config),
        "checkpoints": _check_checkpoints(resolved_config),
        "external_clis": _check_external_clis(
            probe_clis=probe_clis, cli_timeout_sec=cli_timeout_sec
        ),
        "obsidian_vault": _check_obsidian_vault(resolved_config),
        "evolution_bases": _check_evolution_bases(resolved_config),
        "api_keys": _check_api_keys(resolved_config, resolved_paths),
    }

    all_items = [item for grp in groups.values() for item in grp.items]
    ok_count = sum(1 for i in all_items if i.status == "ok")
    warn_count = sum(1 for i in all_items if i.status == "warn")
    error_count = sum(1 for i in all_items if i.status == "error")

    overall: CheckStatus = "error" if error_count > 0 else ("warn" if warn_count > 0 else "ok")
    report = DoctorReport(
        generated_at=datetime.now(UTC).isoformat(),
        overall_status=overall,
        ok=error_count == 0,
        moonlight_home=str(resolved_paths.home),
        moonlight_home_exists=resolved_paths.home.exists(),
        hardware=hw_info,
        groups=groups,
        summary={
            "total": len(all_items),
            "ok": ok_count,
            "warn": warn_count,
            "error": error_count,
        },
    )

    # Extra defense-in-depth: scrub any accidental resolved secret value from text fields
    secrets = resolved_config.get_secret_values(paths=resolved_paths)
    if secrets:
        for grp in report.groups.values():
            for item in grp.items:
                item.message = redact_secrets(item.message, secrets)
    return report


def format_doctor_report(report: DoctorReport, console: Console | None = None) -> str:
    """Format a DoctorReport as Rich tables and return the rendered string."""
    buf = StringIO()
    target_console = console or Console(file=buf, force_terminal=False, width=108)

    status_badge = {
        "ok": "[green]OK[/green]",
        "warn": "[yellow]WARN[/yellow]",
        "error": "[red]ERROR[/red]",
    }

    target_console.print(
        Panel(
            f"Overall: {status_badge[report.overall_status]} | "
            f"Checks: {report.summary.get('ok', 0)} ok, "
            f"{report.summary.get('warn', 0)} warn, "
            f"{report.summary.get('error', 0)} error\n"
            f"MOONLIGHT_HOME: {report.moonlight_home} "
            f"(exists={report.moonlight_home_exists})",
            title="Moonlight Doctor (Read-Only)",
        )
    )

    for grp in report.groups.values():
        table = Table(title=f"{grp.title} [{grp.status.upper()}]", show_lines=False)
        table.add_column("Item", style="bold", no_wrap=True)
        table.add_column("Status", no_wrap=True)
        table.add_column("Details")
        for item in grp.items:
            table.add_row(item.name, status_badge[item.status], item.message)
        target_console.print(table)

    return buf.getvalue()
