"""Declarative external CLI adapters, alias resolution, @cli mention parsing, and command builders."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from moonlight.config import (
    DEFAULT_OBSIDIAN_VAULT_ID,
    MoonlightPaths,
)

OutputFormat = Literal["json", "ndjson", "text"]
DispatchMode = Literal["non_interactive", "acp", "cli_args"]


class CLIAdapterSpec(BaseModel):
    """Declarative specification for an external local CLI tool."""

    name: str
    aliases: list[str] = Field(default_factory=list)
    binary: str
    candidate_paths: list[str] = Field(default_factory=list)
    category: str = "general"
    description: str = ""
    capabilities_tags: list[str] = Field(default_factory=list)
    health_cmd: list[str] = Field(default_factory=list)
    version_cmd: list[str] = Field(default_factory=lambda: ["--version"])
    dispatch_mode: DispatchMode = "non_interactive"
    default_args: list[str] = Field(default_factory=list)
    supports_streaming: bool = True
    output_format: OutputFormat = "text"
    requires_approval_in_accept_edits: bool = True
    cost_warning: str = ""
    examples: list[str] = Field(default_factory=list)
    mcp_cmd: list[str] | None = None
    env_passthrough: list[str] = Field(default_factory=list)
    extra_env: dict[str, str] = Field(default_factory=dict)
    fallback_python_module: str | None = None
    fallback_source_dir: str | None = None


class CLIMention(BaseModel):
    """Parsed `@cli ...` mention from user input."""

    cli_name: str
    canonical_name: str
    prompt_or_args: str
    raw_mention: str
    readonly_hint: bool = False


class BuiltCommand(BaseModel):
    """Resolved command vector and execution metadata for TaskRunner."""

    cli_name: str
    binary_path: str
    argv: list[str]
    output_format: OutputFormat
    readonly: bool = False
    requires_approval: bool = True
    fallback_note: str = ""
    extra_env: dict[str, str] = Field(default_factory=dict)


class CLIProbeResult(BaseModel):
    """Live availability and version probe result for a CLI adapter."""

    name: str
    aliases: list[str] = Field(default_factory=list)
    binary: str
    resolved_path: str | None = None
    available: bool = False
    version: str | None = None
    category: str = "general"
    description: str = ""
    capabilities_tags: list[str] = Field(default_factory=list)
    requires_approval_in_accept_edits: bool = True
    cost_warning: str = ""
    examples: list[str] = Field(default_factory=list)
    mcp_cmd: list[str] | None = None
    error: str | None = None

    def to_dto(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "aliases": list(self.aliases),
            "binary": self.binary,
            "resolved_path": self.resolved_path,
            "available": self.available,
            "version": self.version,
            "category": self.category,
            "description": self.description,
            "capabilities_tags": list(self.capabilities_tags),
            "requires_approval_in_accept_edits": self.requires_approval_in_accept_edits,
            "cost_warning": self.cost_warning,
            "examples": list(self.examples),
        }


BUILTIN_ADAPTERS: tuple[CLIAdapterSpec, ...] = (
    CLIAdapterSpec(
        name="media-cli",
        aliases=[],
        binary="media-cli",
        candidate_paths=["~/.local/bin/media-cli"],
        category="multimedia",
        description=(
            "Unified local/cloud multimedia CLI for image generation, video/Seedance 2.6, "
            "drama production, audio/TTS, and MCP bridging."
        ),
        capabilities_tags=["--json", "MCP", "image-gen", "video-gen", "drama", "audio", "background-task"],
        health_cmd=["media-cli", "--json", "doctor"],
        version_cmd=["--version"],
        dispatch_mode="cli_args",
        default_args=[],
        supports_streaming=False,
        output_format="json",
        requires_approval_in_accept_edits=True,
        cost_warning="May invoke paid cloud Seedance / Ark / image-gen APIs depending on subcommand.",
        examples=[
            "@media-cli capabilities",
            "@media-cli image --prompt 'A serene bamboo forest at dawn'",
            "@media-cli video --prompt 'Cyberpunk rain street 5s'",
        ],
        mcp_cmd=["media-cli", "mcp"],
    ),
    CLIAdapterSpec(
        name="codex",
        aliases=["codex-cli"],
        binary="codex",
        candidate_paths=["/opt/homebrew/bin/codex", "~/.local/bin/codex"],
        category="coding-agent",
        description="OpenAI Codex CLI for repository-scale code implementation, refactoring, and review.",
        capabilities_tags=["streaming", "code-gen", "code-review", "refactor", "background-task"],
        health_cmd=["codex", "--version"],
        version_cmd=["--version"],
        dispatch_mode="non_interactive",
        default_args=["exec"],
        supports_streaming=True,
        output_format="text",
        requires_approval_in_accept_edits=True,
        cost_warning="Uses OpenAI / Codex API quota and may edit files in the target workspace.",
        examples=[
            "@codex Add comprehensive unit tests for the auth module",
            "@codex review",
        ],
        mcp_cmd=None,
    ),
    CLIAdapterSpec(
        name="agy",
        aliases=["antigravity-cli"],
        binary="agy",
        candidate_paths=["~/.local/bin/agy"],
        category="coding-agent",
        description="Antigravity CLI agent supporting headless stream-json execution.",
        capabilities_tags=["streaming", "stream-json", "coding-agent", "background-task"],
        health_cmd=["agy", "--version"],
        version_cmd=["--version"],
        dispatch_mode="non_interactive",
        default_args=["-p", "--output-format", "stream-json"],
        supports_streaming=True,
        output_format="ndjson",
        requires_approval_in_accept_edits=True,
        cost_warning="Uses Antigravity cloud model quota and may execute workspace edits/commands.",
        examples=[
            "@agy Inspect recent test failures and propose a fix",
            "@antigravity-cli Summarize the architecture of moonlight/runtime",
        ],
        mcp_cmd=None,
    ),
    CLIAdapterSpec(
        name="hermes",
        aliases=["hermes-cli"],
        binary="hermes",
        candidate_paths=["~/.local/bin/hermes"],
        category="assistant-agent",
        description="Hermes agent CLI supporting oneshot stream-json queries and ACP bridging.",
        capabilities_tags=["streaming", "stream-json", "oneshot", "ACP", "background-task"],
        health_cmd=["hermes", "--version"],
        version_cmd=["--version"],
        dispatch_mode="non_interactive",
        default_args=["chat", "--oneshot", "--format", "stream-json"],
        supports_streaming=True,
        output_format="ndjson",
        requires_approval_in_accept_edits=True,
        cost_warning="Uses external LLM provider quota configured for Hermes.",
        examples=[
            "@hermes Summarize today's engineering tasks and open questions",
            "@hermes-cli Draft a deployment checklist for FastAPI services",
        ],
        mcp_cmd=None,
    ),
    CLIAdapterSpec(
        name="mas",
        aliases=["multi-agents"],
        binary="mas",
        candidate_paths=["~/.local/bin/mas"],
        category="multi-agent",
        description="Multi-Agent System (MAS) CLI for collaborative multi-agent goal execution.",
        capabilities_tags=["streaming", "multi-agent", "research", "autonomous", "background-task"],
        health_cmd=["mas", "--help"],
        version_cmd=["--help"],
        dispatch_mode="non_interactive",
        default_args=["run", "--goal"],
        supports_streaming=True,
        output_format="text",
        requires_approval_in_accept_edits=True,
        cost_warning="Orchestrates multiple LLM agents and may consume significant API tokens.",
        examples=[
            "@mas Compare MLX vs PyTorch inference latency strategies",
            "@multi-agents auto Build a benchmark report script",
        ],
        mcp_cmd=None,
    ),
    CLIAdapterSpec(
        name="obsidian",
        aliases=["obsidian-cli"],
        binary="obsidian",
        candidate_paths=["~/.local/bin/obsidian", "/Applications/Obsidian.app/Contents/MacOS/obsidian-cli"],
        category="knowledge-base",
        description=(
            "Local Obsidian Vault CLI targeting vault b18e201d8ad48da3 for safe note search, "
            "reads, and link-preserving moves."
        ),
        capabilities_tags=["obsidian", "vault", "search", "notes", "links"],
        health_cmd=["obsidian", "version"],
        version_cmd=["version"],
        dispatch_mode="cli_args",
        default_args=[f"vault={DEFAULT_OBSIDIAN_VAULT_ID}"],
        supports_streaming=False,
        output_format="text",
        requires_approval_in_accept_edits=True,
        cost_warning="Write/move commands modify notes inside the local Obsidian Vault (requires Obsidian app running).",
        examples=[
            '@obsidian search query="GRPO"',
            '@obsidian read path="research/索引.md"',
            '@obsidian-cli move path="notes/old.md" to="notes/new.md"',
        ],
        mcp_cmd=None,
    ),
    CLIAdapterSpec(
        name="rsi",
        aliases=["rsi-cli"],
        binary="rsi",
        candidate_paths=["~/.local/bin/rsi"],
        category="self-evolution",
        description=(
            "Safety-guarded Recursive Self-Improvement (RSI) CLI with SQLite evolutionary archive, "
            "Pareto frontier, Train/Val/Holdout anti-reward-hacking gates, and AST safety audits."
        ),
        capabilities_tags=["self-evolution", "pareto", "holdout-gate", "archive", "lineage"],
        health_cmd=["rsi", "--version"],
        version_cmd=["--version"],
        dispatch_mode="cli_args",
        default_args=[],
        supports_streaming=True,
        output_format="text",
        requires_approval_in_accept_edits=True,
        cost_warning="Running `rsi run` calls configured LLM optimizer APIs and modifies target solver files.",
        examples=[
            "@rsi status /path/to/rsi_project",
            "@rsi lineage /path/to/rsi_project",
            "@rsi demo",
        ],
        mcp_cmd=None,
        fallback_python_module="rsi_cli",
        fallback_source_dir="/Users/chenxiang/Downloads/Git/deep-mind/rsi-cli/src",
    ),
    CLIAdapterSpec(
        name="harness-rl",
        aliases=["agent-rl"],
        binary="py.sh",
        candidate_paths=["/Users/chenxiang/Downloads/Git/deep-mind/harness-rl/scripts/py.sh"],
        category="rl-training",
        description=(
            "Apple Silicon 32GB low-concurrency Multi-Hop Search-Agent GRPO training & evaluation CLI "
            "(HotpotQA + Qwen3.5-4B-OptiQ + Mini-Wiki FAISS)."
        ),
        capabilities_tags=["MLX", "GRPO", "QLoRA", "HotpotQA", "eval", "background-task"],
        health_cmd=["py.sh", "-m", "agent_rl", "--help"],
        version_cmd=["-m", "agent_rl", "--help"],
        dispatch_mode="cli_args",
        default_args=["-m", "agent_rl"],
        supports_streaming=True,
        output_format="text",
        requires_approval_in_accept_edits=True,
        cost_warning="Training (`train`) and evaluation (`eval`) use local MLX GPU and ~6-10 GB unified memory.",
        examples=[
            "@harness-rl compare runs/*.json",
            "@harness-rl eval --mode b2",
            "@harness-rl prepare",
        ],
        mcp_cmd=None,
    ),
)

_MEDIA_READONLY_SUBCOMMANDS = frozenset(
    {"doctor", "capabilities", "list", "status", "help", "--help", "-h", "--version", "-V"}
)
_RSI_READONLY_SUBCOMMANDS = frozenset({"status", "lineage", "--version", "-V", "--help", "-h"})
_HARNESS_RL_READONLY_SUBCOMMANDS = frozenset({"compare", "--help", "-h"})
_OBSIDIAN_READONLY_SUBCOMMANDS = frozenset(
    {"version", "help", "search", "read", "list", "files", "folders", "tags", "links", "backlinks", "outline", "info"}
)
_OBSIDIAN_WRITE_SUBCOMMANDS = frozenset(
    {"create", "write", "append", "prepend", "move", "rename", "delete", "rm", "daily", "open"}
)
_CODEX_READONLY_SUBCOMMANDS = frozenset({"review", "--version", "-V", "--help", "-h", "doctor"})

_MENTION_RE = re.compile(r"(?:^|\s)@([A-Za-z0-9][A-Za-z0-9._-]*)")


def _split_args_safe(raw: str) -> list[str]:
    stripped = raw.strip()
    if not stripped:
        return []
    try:
        return shlex.split(stripped)
    except ValueError:
        return stripped.split()


class CLIRegistry:
    """Registry of built-in and user-defined external CLI adapters."""

    def __init__(
        self,
        *,
        paths: MoonlightPaths | None = None,
        adapters: list[CLIAdapterSpec] | None = None,
        load_user_config: bool = True,
    ) -> None:
        self._paths = paths or MoonlightPaths.from_env()
        self._adapters: dict[str, CLIAdapterSpec] = {}
        self._alias_map: dict[str, str] = {}

        base = list(BUILTIN_ADAPTERS) if adapters is None else list(adapters)
        for spec in base:
            self.register(spec)

        if load_user_config:
            self._load_user_clis_toml()

    def register(self, spec: CLIAdapterSpec) -> None:
        key = spec.name.lower()
        # Remove stale aliases if re-registering
        stale = [alias for alias, target in self._alias_map.items() if target == key]
        for alias in stale:
            self._alias_map.pop(alias, None)

        self._adapters[key] = spec
        self._alias_map[key] = key
        for alias in spec.aliases:
            norm = alias.strip().lower()
            if norm:
                self._alias_map[norm] = key

    def _load_user_clis_toml(self) -> None:
        clis_toml = self._paths.clis_toml
        if not clis_toml.is_file():
            return
        try:
            with clis_toml.open("rb") as f:
                raw = tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError):
            return

        cli_table = raw.get("cli", raw)
        if not isinstance(cli_table, dict):
            return

        for name, data in cli_table.items():
            if not isinstance(data, dict):
                continue
            canonical = self.resolve_alias(name) or name.lower()
            if canonical in self._adapters:
                merged = self._adapters[canonical].model_dump()
                merged.update(data)
                merged["name"] = self._adapters[canonical].name
                self.register(CLIAdapterSpec(**merged))
            else:
                payload = dict(data)
                payload.setdefault("name", name)
                payload.setdefault("binary", name)
                self.register(CLIAdapterSpec(**payload))

    def resolve_alias(self, name_or_alias: str) -> str | None:
        cleaned = name_or_alias.strip().lstrip("@").lower()
        if not cleaned:
            return None
        target = self._alias_map.get(cleaned)
        if target and target in self._adapters:
            return self._adapters[target].name
        return None

    def get(self, name_or_alias: str) -> CLIAdapterSpec | None:
        canonical = self.resolve_alias(name_or_alias)
        if canonical is None:
            return None
        return self._adapters.get(canonical.lower())

    def list_adapters(self) -> list[CLIAdapterSpec]:
        return list(self._adapters.values())

    def discover_binary(self, spec_or_name: str | CLIAdapterSpec) -> Path | None:
        spec = (
            spec_or_name
            if isinstance(spec_or_name, CLIAdapterSpec)
            else self.get(spec_or_name)
        )
        if spec is None:
            return None

        # 1. PATH lookup for binary and aliases
        candidates_for_which = [spec.binary, spec.name, *spec.aliases]
        seen_names: set[str] = set()
        for cand in candidates_for_which:
            if not cand or cand in seen_names:
                continue
            seen_names.add(cand)
            found = shutil.which(cand)
            if found:
                return Path(found)

        # 2. Known fallback locations + adapter candidate_paths
        known_paths = list(spec.candidate_paths) + [
            f"~/.local/bin/{spec.binary}",
            f"/opt/homebrew/bin/{spec.binary}",
            f"/usr/local/bin/{spec.binary}",
        ]
        if spec.binary != spec.name:
            known_paths.extend(
                [f"~/.local/bin/{spec.name}", f"/opt/homebrew/bin/{spec.name}"]
            )

        for raw_path in known_paths:
            path = Path(raw_path).expanduser()
            if path.is_file() and os.access(path, os.X_OK):
                return path
        return None

    def _resolve_invocation_prefix(
        self, spec: CLIAdapterSpec, *, binary_override: str | Path | None = None
    ) -> tuple[str | None, list[str], dict[str, str]]:
        """Return `(resolved_binary, argv_prefix, extra_env)` supporting standalone python-module fallbacks."""
        extra_env = dict(spec.extra_env)
        if binary_override is not None:
            return str(binary_override), [str(binary_override)], extra_env

        binary_path = self.discover_binary(spec)
        if binary_path is not None:
            return str(binary_path), [str(binary_path)], extra_env

        if spec.fallback_python_module and spec.fallback_source_dir:
            src_dir = Path(spec.fallback_source_dir).expanduser()
            if src_dir.is_dir():
                existing_pp = extra_env.get("PYTHONPATH") or os.environ.get("PYTHONPATH", "")
                extra_env["PYTHONPATH"] = (
                    f"{src_dir}{os.pathsep}{existing_pp}" if existing_pp else str(src_dir)
                )
                return sys.executable, [sys.executable, "-m", spec.fallback_python_module], extra_env

        return None, [], extra_env

    def probe_cli(
        self,
        name_or_alias: str,
        *,
        probe_version: bool = True,
        timeout_sec: float = 3.0,
    ) -> CLIProbeResult:
        spec = self.get(name_or_alias)
        if spec is None:
            raise KeyError(f"Unknown CLI adapter: {name_or_alias!r}")

        resolved_bin, argv_prefix, extra_env = self._resolve_invocation_prefix(spec)
        if resolved_bin is None:
            return CLIProbeResult(
                name=spec.name,
                aliases=spec.aliases,
                binary=spec.binary,
                resolved_path=None,
                available=False,
                version=None,
                category=spec.category,
                description=spec.description,
                capabilities_tags=spec.capabilities_tags,
                requires_approval_in_accept_edits=spec.requires_approval_in_accept_edits,
                cost_warning=spec.cost_warning,
                examples=spec.examples,
                mcp_cmd=spec.mcp_cmd,
                error="Binary not found in PATH or standard locations",
            )

        version_str: str | None = None
        available = True
        error_msg: str | None = None

        if probe_version:
            cmd = [*argv_prefix, *(spec.version_cmd or ["--version"])]
            run_env = os.environ.copy()
            run_env.update(extra_env)
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    env=run_env,
                    check=False,
                )
                raw = (proc.stdout or proc.stderr or "").strip()
                first_line = raw.splitlines()[0].strip() if raw else ""
                if proc.returncode == 0:
                    version_str = first_line or "ok"
                else:
                    available = False
                    error_msg = first_line or f"exit code {proc.returncode}"
            except subprocess.TimeoutExpired:
                available = False
                error_msg = f"probe timed out after {timeout_sec}s"
            except OSError as exc:
                available = False
                error_msg = str(exc)

        display_path = (
            f"{resolved_bin} -m {spec.fallback_python_module}"
            if len(argv_prefix) > 1 and spec.fallback_python_module
            else resolved_bin
        )
        return CLIProbeResult(
            name=spec.name,
            aliases=spec.aliases,
            binary=spec.binary,
            resolved_path=display_path,
            available=available,
            version=version_str,
            category=spec.category,
            description=spec.description,
            capabilities_tags=spec.capabilities_tags,
            requires_approval_in_accept_edits=spec.requires_approval_in_accept_edits,
            cost_warning=spec.cost_warning,
            examples=spec.examples,
            mcp_cmd=spec.mcp_cmd,
            error=error_msg,
        )

    def probe_all(
        self,
        *,
        probe_version: bool = True,
        timeout_sec: float = 3.0,
    ) -> list[CLIProbeResult]:
        return [
            self.probe_cli(spec.name, probe_version=probe_version, timeout_sec=timeout_sec)
            for spec in self.list_adapters()
        ]

    def parse_cli_mention(self, text: str) -> CLIMention | None:
        return parse_cli_mention(text, registry=self)

    def classify_invocation_readonly(
        self,
        name_or_alias: str,
        prompt_or_args: str | list[str],
    ) -> bool:
        spec = self.get(name_or_alias)
        if spec is None:
            return False

        tokens = (
            list(prompt_or_args)
            if isinstance(prompt_or_args, list)
            else _split_args_safe(prompt_or_args)
        )
        first = tokens[0].lower() if tokens else ""

        if spec.name == "media-cli":
            return first in _MEDIA_READONLY_SUBCOMMANDS

        if spec.name == "obsidian":
            filtered = [t for t in tokens if not t.lower().startswith("vault=")]
            sub = filtered[0].lower() if filtered else ""
            if sub in _OBSIDIAN_WRITE_SUBCOMMANDS:
                return False
            return sub in _OBSIDIAN_READONLY_SUBCOMMANDS

        if spec.name == "codex":
            return first in _CODEX_READONLY_SUBCOMMANDS

        if spec.name == "rsi":
            return first in _RSI_READONLY_SUBCOMMANDS

        if spec.name == "harness-rl":
            return first in _HARNESS_RL_READONLY_SUBCOMMANDS

        return not spec.requires_approval_in_accept_edits

    def build_command(
        self,
        name_or_alias: str,
        prompt_or_args: str | list[str],
        *,
        binary_path: str | Path | None = None,
        extra_args: list[str] | None = None,
        autonomous: bool = False,
        mode: str | None = None,
        model: str | None = None,
        vault_id: str | None = None,
    ) -> BuiltCommand:
        spec = self.get(name_or_alias)
        if spec is None:
            raise KeyError(f"Unknown CLI adapter: {name_or_alias!r}")

        resolved_opt, argv_prefix, extra_env = self._resolve_invocation_prefix(
            spec, binary_override=binary_path
        )
        resolved_bin = resolved_opt or spec.binary
        base_prefix = argv_prefix or [resolved_bin]
        readonly = self.classify_invocation_readonly(spec.name, prompt_or_args)
        extra = list(extra_args or [])
        fallback_note = ""

        if spec.name == "media-cli":
            args = (
                [str(x) for x in prompt_or_args]
                if isinstance(prompt_or_args, list)
                else _split_args_safe(prompt_or_args)
            )
            if not args:
                args = ["capabilities"]
            if "--json" not in args:
                args.append("--json")
            argv = [resolved_bin, *args, *extra]

        elif spec.name == "codex":
            if isinstance(prompt_or_args, list):
                tokens = [str(x) for x in prompt_or_args]
                if tokens and tokens[0] in {"exec", "review"}:
                    argv = [resolved_bin, *tokens, *extra]
                else:
                    argv = [resolved_bin, "exec", " ".join(tokens), *extra]
            else:
                stripped = prompt_or_args.strip()
                tokens = _split_args_safe(stripped)
                if tokens and tokens[0].lower() == "review":
                    argv = [resolved_bin, "review", *tokens[1:], *extra]
                else:
                    argv = [resolved_bin, "exec", stripped, *extra]

        elif spec.name == "agy":
            prompt_str = (
                " ".join(str(x) for x in prompt_or_args)
                if isinstance(prompt_or_args, list)
                else prompt_or_args.strip()
            )
            argv = [resolved_bin, "-p", prompt_str, "--output-format", "stream-json"]
            if mode:
                argv.extend(["--mode", mode])
            if model:
                argv.extend(["--model", model])
            argv.extend(extra)

        elif spec.name == "hermes":
            prompt_str = (
                " ".join(str(x) for x in prompt_or_args)
                if isinstance(prompt_or_args, list)
                else prompt_or_args.strip()
            )
            argv = [
                resolved_bin,
                "chat",
                "-q",
                prompt_str,
                "--oneshot",
                "--format",
                "stream-json",
                *extra,
            ]

        elif spec.name == "mas":
            if isinstance(prompt_or_args, list):
                tokens = [str(x) for x in prompt_or_args]
                if tokens and tokens[0].lower() in {"run", "auto"}:
                    sub = tokens[0].lower()
                    rest = tokens[1:]
                    if "--goal" in rest:
                        argv = [resolved_bin, sub, *rest, *extra]
                    else:
                        argv = [resolved_bin, sub, "--goal", " ".join(rest), *extra]
                else:
                    sub = "auto" if autonomous else "run"
                    argv = [resolved_bin, sub, "--goal", " ".join(tokens), *extra]
            else:
                stripped = prompt_or_args.strip()
                tokens = _split_args_safe(stripped)
                if tokens and tokens[0].lower() == "auto":
                    goal = stripped[len(tokens[0]) :].strip()
                    argv = [resolved_bin, "auto", "--goal", goal, *extra]
                elif tokens and tokens[0].lower() == "run":
                    goal = stripped[len(tokens[0]) :].strip()
                    argv = [resolved_bin, "run", "--goal", goal, *extra]
                else:
                    sub = "auto" if autonomous else "run"
                    argv = [resolved_bin, sub, "--goal", stripped, *extra]

        elif spec.name == "obsidian":
            tokens = (
                [str(x) for x in prompt_or_args]
                if isinstance(prompt_or_args, list)
                else _split_args_safe(prompt_or_args)
            )
            has_vault = any(t.lower().startswith("vault=") for t in tokens)
            target_vault = vault_id or DEFAULT_OBSIDIAN_VAULT_ID
            prefix = [] if has_vault else [f"vault={target_vault}"]
            argv = [resolved_bin, *prefix, *tokens, *extra]
            fallback_note = (
                "If Obsidian desktop app is closed or unreachable, fall back to "
                "KnowledgeEngine direct Vault file operations."
            )

        else:
            # Generic, python-module fallback, or user-defined custom CLI in clis.toml
            if isinstance(prompt_or_args, list):
                tokens = [str(x) for x in prompt_or_args]
                argv = [*base_prefix, *spec.default_args, *tokens, *extra]
            else:
                if spec.dispatch_mode == "cli_args":
                    tokens = _split_args_safe(prompt_or_args)
                    argv = [*base_prefix, *spec.default_args, *tokens, *extra]
                else:
                    argv = [*base_prefix, *spec.default_args, prompt_or_args.strip(), *extra]

        requires_approval = spec.requires_approval_in_accept_edits and not readonly
        return BuiltCommand(
            cli_name=spec.name,
            binary_path=resolved_bin,
            argv=argv,
            output_format=spec.output_format,
            readonly=readonly,
            requires_approval=requires_approval,
            fallback_note=fallback_note,
            extra_env=extra_env,
        )


def parse_cli_mention(
    text: str,
    *,
    registry: CLIRegistry | None = None,
) -> CLIMention | None:
    """Parse `@<cli> <prompt_or_args>` mentions into canonical CLI dispatch metadata.

    Only matches known built-in/configured CLIs or aliases so `@file`, `@kb`, `@skill`,
    or email addresses are never misclassified.
    """
    stripped = text.strip()
    if not stripped:
        return None
    reg = registry or CLIRegistry(load_user_config=False)

    for match in _MENTION_RE.finditer(stripped):
        mention_token = match.group(1)
        canonical = reg.resolve_alias(mention_token)
        if canonical is None:
            continue
        prefix = stripped[: match.start()].strip()
        suffix = stripped[match.end() :].strip()
        rest = suffix if suffix else prefix
        readonly_hint = reg.classify_invocation_readonly(canonical, rest)
        return CLIMention(
            cli_name=mention_token,
            canonical_name=canonical,
            prompt_or_args=rest,
            raw_mention=f"@{mention_token}",
            readonly_hint=readonly_hint,
        )

    return None
