"""Moonlight configuration, path resolution, .env whitelist fallback, and secret hygiene."""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

import tomli_w
from dotenv import dotenv_values
from pydantic import BaseModel, Field, model_validator

DEFAULT_RESEARCH_CLI_ROOT = Path("/Users/chenxiang/Downloads/Git/research-cli")
DEFAULT_RSI_CLI_ROOT = Path("/Users/chenxiang/Downloads/Git/deep-mind/rsi-cli")
DEFAULT_OBSIDIAN_VAULT_ROOT = Path("/Users/chenxiang/Downloads/knowledge/knowledge")
DEFAULT_OBSIDIAN_VAULT_ID = "b18e201d8ad48da3"

WHITELISTED_ENV_KEYS: frozenset[str] = frozenset(
    {
        "BRAIN_API_KEY",
        "BRAIN_API_URL",
        "BRAIN_MODEL_NAME",
        "LITE_API_KEY",
        "LITE_API_URL",
        "LITE_MODEL_NAME",
        "SMALL_API_KEY",
        "SMALL_API_URL",
        "SMALL_MODEL_NAME",
        "OPTIMIZER_API_KEY",
        "OPTIMIZER_API_URL",
        "OPTIMIZER_MODEL_NAME",
        "VISION_API_KEY",
        "VISION_API_URL",
        "VISION_MODEL_NAME",
        "EMBED_BASE_URL",
        "EMBED_MODEL",
        "ARK_API_KEY",
        "ARK_BASE_URL",
        "DASHSCOPE_API_KEY",
        "IMAGE_GEN_API_KEY",
        "IMAGE_GEN_BASE_URL",
        "IMAGE_GEN_MODEL",
        "VIDEO_GEN_API_KEY",
        "VIDEO_GEN_BASE_URL",
        "VIDEO_GEN_MODEL",
        "SEEDANCE_2_6_API_KEY",
        "SEEDANCE_2_6_API_URL",
        "SEEDANCE_2_6_MODEL_NAME",
        "SPEECH_API_KEY",
        "SPEECH_BASE_URL",
        "SPEECH_MODEL",
        "TAVILY_API_KEY",
        "GITHUB_TOKEN",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "DEEPSEEK_API_KEY",
        "OPENROUTER_API_KEY",
    }
)

RoleName = Literal[
    "brain",
    "lite",
    "optimizer",
    "vision",
    "embedding",
    "image",
    "video",
    "speech",
    "search",
]

ALL_ROLES: tuple[RoleName, ...] = (
    "brain",
    "lite",
    "optimizer",
    "vision",
    "embedding",
    "image",
    "video",
    "speech",
    "search",
)

ProviderKind = Literal["openai_compat", "anthropic", "gemini", "local_mlx"]
EngineName = Literal["deepagents", "native"]
ModeName = Literal["plan", "accept-edits", "auto"]


def get_repo_root() -> Path:
    """Return the Moonlight repository root directory."""
    return Path(__file__).resolve().parent.parent


class MoonlightPaths(BaseModel):
    """Resolved filesystem paths under MOONLIGHT_HOME (no automatic directory creation)."""

    home: Path
    config_toml: Path
    env_file: Path
    clis_toml: Path
    db_path: Path
    checkpoints_db: Path
    memory_dir: Path
    kb_index_dir: Path
    evolution_dir: Path
    skills_dir: Path
    logs_dir: Path
    attachments_dir: Path
    voices_dir: Path
    daemon_pid: Path

    @classmethod
    def from_env(cls, home_override: Path | str | None = None) -> MoonlightPaths:
        raw_home = (
            str(home_override)
            if home_override is not None
            else os.environ.get("MOONLIGHT_HOME", "~/.moonlight")
        )
        home = Path(raw_home).expanduser().resolve()
        return cls(
            home=home,
            config_toml=home / "config.toml",
            env_file=home / ".env",
            clis_toml=home / "clis.toml",
            db_path=home / "moonlight.db",
            checkpoints_db=home / "checkpoints.db",
            memory_dir=home / "memory",
            kb_index_dir=home / "kb_index",
            evolution_dir=home / "evolution",
            skills_dir=home / "skills",
            logs_dir=home / "logs",
            attachments_dir=home / "attachments",
            voices_dir=home / "voices",
            daemon_pid=home / "daemon.pid",
        )


def ensure_home_dirs(paths: MoonlightPaths | None = None) -> MoonlightPaths:
    """Create MOONLIGHT_HOME subdirectories with safe permissions. Call ONLY on write paths."""
    resolved = paths or MoonlightPaths.from_env()
    resolved.home.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(resolved.home, 0o700)
    except OSError:
        pass
    for sub in (
        resolved.memory_dir,
        resolved.kb_index_dir,
        resolved.evolution_dir,
        resolved.skills_dir,
        resolved.logs_dir,
        resolved.attachments_dir,
        resolved.voices_dir,
    ):
        sub.mkdir(parents=True, exist_ok=True)
    return resolved


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-[A-Za-z0-9_-]{8,}"), "***REDACTED***"),
    (re.compile(r"AIza[A-Za-z0-9_-]{12,}"), "***REDACTED***"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._-]{10,}", re.IGNORECASE), r"\1***REDACTED***"),
    (
        re.compile(
            r'([A-Z0-9_]*(?:API_KEY|TOKEN|SECRET|PASSWORD)[A-Z0-9_]*=)(["\']?)[^\s"\']+\2'
        ),
        r"\1\2***REDACTED***\2",
    ),
)


def redact_secrets(text: str, secret_values: Iterable[str] | None = None) -> str:
    """Scrub literal secret values (>=6 chars) and common API key/Bearer token patterns."""
    if not text:
        return text
    result = text
    if secret_values:
        # Replace longest secrets first to avoid partial substring remnants
        unique = sorted(
            {s for s in secret_values if isinstance(s, str) and len(s) >= 6},
            key=len,
            reverse=True,
        )
        for secret in unique:
            if secret in result:
                result = result.replace(secret, "***REDACTED***")
    for pattern, repl in _SECRET_PATTERNS:
        result = pattern.sub(repl, result)
    return result


def mask_secret_preview(value: str | None) -> str:
    """Return a masked preview (e.g. sk-****1234) without exposing plaintext."""
    if not value:
        return ""
    if len(value) <= 8:
        return "****"
    return f"{value[:3]}****{value[-4:]}"


def _strip_inline_comment(value: str) -> str:
    """Strip unquoted inline `# comment` from URL / model env values."""
    cleaned = value.strip()
    if " #" in cleaned:
        cleaned = cleaned.split(" #", 1)[0].strip()
    elif "\t#" in cleaned:
        cleaned = cleaned.split("\t#", 1)[0].strip()
    return cleaned


def _read_dotenv_readonly(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        parsed = dotenv_values(path)
    except OSError:
        return {}
    result: dict[str, str] = {}
    for k, v in parsed.items():
        if isinstance(k, str) and isinstance(v, str) and v != "":
            is_secret = any(m in k.upper() for m in ("KEY", "TOKEN", "SECRET", "PASSWORD"))
            result[k] = v.strip() if is_secret else _strip_inline_comment(v)
    return result


def _format_env_prefix_display_name(prefix: str) -> str:
    """Convert an env prefix like SEED_2_1 or DEEPSEEK_V4_PRO into a readable label."""
    special = {
        "DEEPSEEK": "DeepSeek",
        "KIMI": "Kimi",
        "OPENAI": "OpenAI",
        "GLM": "GLM",
        "QWEN": "Qwen",
        "GPT": "GPT",
        "ARK": "Ark",
        "SEED": "Seed",
        "LITE": "Lite",
        "BRAIN": "Brain",
        "PRO": "Pro",
        "MINI": "Mini",
        "FLASH": "Flash",
        "MAX": "Max",
    }
    raw_parts = [p for p in prefix.upper().split("_") if p]
    out: list[str] = []
    i = 0
    while i < len(raw_parts):
        part = raw_parts[i]
        # Merge adjacent numeric version tokens like 2 + 1 -> 2.1
        if part.isdigit() and i + 1 < len(raw_parts) and raw_parts[i + 1].isdigit():
            out.append(f"{part}.{raw_parts[i + 1]}")
            i += 2
            continue
        if part in special:
            out.append(special[part])
        elif re.fullmatch(r"[A-Z]\d+", part):
            out.append(part)
        else:
            out.append(part.capitalize())
        i += 1
    return " ".join(out) or prefix


def discover_local_env_providers(
    paths: MoonlightPaths | None = None,
    repo_root: Path | None = None,
) -> dict[str, ProviderConfig]:
    """Discover OpenAI-compatible chat model providers declared in local `.env` files.

    Scans `<repo>/.env` and `MOONLIGHT_HOME/.env` (with `os.environ` value overrides)
    for `<PREFIX>_API_KEY` + (`<PREFIX>_API_URL` | `<PREFIX>_BASE_URL`) +
    (`<PREFIX>_MODEL_NAME` | `<PREFIX>_MODEL`) triplets, preserving declaration order.
    """
    resolved_paths = paths or MoonlightPaths.from_env()
    resolved_repo = repo_root or get_repo_root()

    local_values: dict[str, str] = {}
    ordered_keys: list[str] = []

    for env_path in (resolved_repo / ".env", resolved_paths.env_file):
        parsed = _read_dotenv_readonly(env_path)
        for k, v in parsed.items():
            if k not in local_values:
                ordered_keys.append(k)
            local_values[k] = v

    if not local_values:
        return {}

    # Allow process environment to override values of keys present in local .env
    for k in list(local_values.keys()):
        override = os.environ.get(k)
        if override:
            local_values[k] = override

    # Non-chat media/embedding/search prefixes to exclude from chat brain selector
    non_chat_prefixes = {
        "IMAGE_GEN",
        "VIDEO_GEN",
        "SEEDANCE_2_6",
        "SPEECH",
        "TTS",
        "EMBED",
        "TAVILY",
        "GITHUB",
    }

    prefixes: list[str] = []
    seen_prefixes: set[str] = set()
    suffixes = ("_API_KEY", "_API_URL", "_BASE_URL", "_MODEL_NAME", "_MODEL", "_CONTEXT_WINDOW")
    for key in ordered_keys:
        upper = key.upper()
        for sfx in suffixes:
            if upper.endswith(sfx) and len(upper) > len(sfx):
                pref = upper[: -len(sfx)]
                if pref not in seen_prefixes and pref not in non_chat_prefixes:
                    seen_prefixes.add(pref)
                    prefixes.append(pref)
                break

    from moonlight.runtime.context_meter import parse_context_window_value

    discovered: dict[str, ProviderConfig] = {}
    for pref in prefixes:
        api_key_env = f"{pref}_API_KEY"
        url = local_values.get(f"{pref}_API_URL") or local_values.get(f"{pref}_BASE_URL") or ""
        model = local_values.get(f"{pref}_MODEL_NAME") or local_values.get(f"{pref}_MODEL") or ""
        ctx_win = parse_context_window_value(local_values.get(f"{pref}_CONTEXT_WINDOW"))
        has_key = bool(local_values.get(api_key_env))
        if not (url and model and has_key):
            continue
        pid = f"env_{pref.lower()}"
        discovered[pid] = ProviderConfig(
            id=pid,
            kind="openai_compat",
            display_name=_format_env_prefix_display_name(pref),
            base_url=url,
            api_key_env=api_key_env,
            default_model=model,
            models=[model],
            context_window=ctx_win,
            enabled=True,
            source="local_env",
        )
    return discovered


def resolve_env_map(
    paths: MoonlightPaths | None = None,
    research_cli_root: Path | None = None,
    repo_root: Path | None = None,
    extra_keys: Iterable[str] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Resolve environment values & sources without mutating os.environ or creating files.

    Precedence:
      1. os.environ
      2. MOONLIGHT_HOME/.env
      3. <repo>/.env
      4. RESEARCH_CLI_ROOT/.env (strictly restricted to WHITELISTED_ENV_KEYS)
    """
    resolved_paths = paths or MoonlightPaths.from_env()
    resolved_repo = repo_root or get_repo_root()
    resolved_research = research_cli_root or Path(
        os.environ.get("RESEARCH_CLI_ROOT", str(DEFAULT_RESEARCH_CLI_ROOT))
    ).expanduser()

    allowed_local_keys = set(WHITELISTED_ENV_KEYS)
    if extra_keys:
        allowed_local_keys.update(k for k in extra_keys if k)

    values: dict[str, str] = {}
    sources: dict[str, str] = {}

    # Layer 4 (lowest): RESEARCH_CLI_ROOT/.env — whitelist only!
    research_env = _read_dotenv_readonly(resolved_research / ".env")
    for key in WHITELISTED_ENV_KEYS:
        if key in research_env:
            values[key] = research_env[key]
            sources[key] = "research_env"

    # Layer 3: <repo>/.env
    repo_env = _read_dotenv_readonly(resolved_repo / ".env")
    for key, val in repo_env.items():
        if key in allowed_local_keys or key.endswith(
            ("_API_KEY", "_API_URL", "_BASE_URL", "_MODEL_NAME", "_MODEL", "_TOKEN", "_CONTEXT_WINDOW")
        ):
            values[key] = val
            sources[key] = "repo_env"

    # Layer 2: MOONLIGHT_HOME/.env
    moonlight_env = _read_dotenv_readonly(resolved_paths.env_file)
    for key, val in moonlight_env.items():
        values[key] = val
        sources[key] = "moonlight_env"

    # Layer 1 (highest): process environment
    for key in set(values.keys()) | allowed_local_keys:
        env_val = os.environ.get(key)
        if env_val:
            values[key] = env_val
            sources[key] = "process_env"

    return values, sources


class DaemonConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 4800


class RuntimeConfig(BaseModel):
    default_engine: EngineName = "deepagents"
    default_mode: ModeName = "accept-edits"
    max_turns: int = 24
    compact_token_threshold: int = 60000


class MemoryBudgetConfig(BaseModel):
    total_ram_gb: float = 32.0
    local_models_memory_budget_gb: float = 16.0
    idle_check_interval_sec: int = 30


class ProviderConfig(BaseModel):
    id: str
    kind: ProviderKind = "openai_compat"
    display_name: str
    base_url: str = ""
    api_key_env: str = ""
    default_model: str = ""
    models: list[str] = Field(default_factory=list)
    context_window: int | None = None
    enabled: bool = True
    source: str = "builtin"


class RoleRouteConfig(BaseModel):
    primary: str
    fallbacks: list[str] = Field(default_factory=list)


class KBMountConfig(BaseModel):
    name: str
    path: str
    vault_id: str = ""
    index_file: str = "research/索引.md"
    daily_dir: str = "daily"
    daily_template: str = "templates/日记模板.md"
    is_default: bool = False


def default_providers(env_map: dict[str, str] | None = None) -> dict[str, ProviderConfig]:
    """Return built-in provider templates enriched with non-secret URL/model defaults."""
    env = env_map or {}
    brain_url = env.get("BRAIN_API_URL", "https://api.openai.com/v1")
    brain_model = env.get("BRAIN_MODEL_NAME", "gpt-4o")
    lite_url = env.get("LITE_API_URL") or env.get("SMALL_API_URL") or brain_url
    lite_model = env.get("LITE_MODEL_NAME") or env.get("SMALL_MODEL_NAME") or "gpt-4o-mini"
    lite_key_env = "LITE_API_KEY" if env.get("LITE_API_KEY") or not env.get("SMALL_API_KEY") else "SMALL_API_KEY"
    opt_url = env.get("OPTIMIZER_API_URL", brain_url)
    opt_model = env.get("OPTIMIZER_MODEL_NAME", brain_model)
    vis_url = env.get("VISION_API_URL", brain_url)
    vis_model = env.get("VISION_MODEL_NAME", "gpt-4o")
    openai_url = env.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    ark_url = env.get("ARK_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3")
    embed_url = env.get("EMBED_BASE_URL", "http://127.0.0.1:8104/v1")
    embed_model = env.get("EMBED_MODEL", "Qwen3-Embedding-0.6B-bf16")

    return {
        "research_brain": ProviderConfig(
            id="research_brain",
            kind="openai_compat",
            display_name="Research Brain",
            base_url=brain_url,
            api_key_env="BRAIN_API_KEY",
            default_model=brain_model,
            models=[brain_model],
        ),
        "research_lite": ProviderConfig(
            id="research_lite",
            kind="openai_compat",
            display_name="Research Lite",
            base_url=lite_url,
            api_key_env=lite_key_env,
            default_model=lite_model,
            models=[lite_model],
        ),
        "research_optimizer": ProviderConfig(
            id="research_optimizer",
            kind="openai_compat",
            display_name="Research Optimizer",
            base_url=opt_url,
            api_key_env="OPTIMIZER_API_KEY",
            default_model=opt_model,
            models=[opt_model],
        ),
        "research_vision": ProviderConfig(
            id="research_vision",
            kind="openai_compat",
            display_name="Research Vision",
            base_url=vis_url,
            api_key_env="VISION_API_KEY",
            default_model=vis_model,
            models=[vis_model],
        ),
        "openai": ProviderConfig(
            id="openai",
            kind="openai_compat",
            display_name="OpenAI",
            base_url=openai_url,
            api_key_env="OPENAI_API_KEY",
            default_model="gpt-4o",
            models=["gpt-4o", "gpt-4o-mini", "o3-mini"],
        ),
        "anthropic": ProviderConfig(
            id="anthropic",
            kind="anthropic",
            display_name="Anthropic",
            base_url="https://api.anthropic.com",
            api_key_env="ANTHROPIC_API_KEY",
            default_model="claude-sonnet-4-20250514",
            models=["claude-sonnet-4-20250514", "claude-3-5-haiku-latest"],
        ),
        "gemini": ProviderConfig(
            id="gemini",
            kind="gemini",
            display_name="Google Gemini",
            base_url="https://generativelanguage.googleapis.com",
            api_key_env="GEMINI_API_KEY",
            default_model="gemini-2.5-pro",
            models=["gemini-2.5-pro", "gemini-2.5-flash"],
        ),
        "deepseek": ProviderConfig(
            id="deepseek",
            kind="openai_compat",
            display_name="DeepSeek",
            base_url="https://api.deepseek.com/v1",
            api_key_env="DEEPSEEK_API_KEY",
            default_model="deepseek-chat",
            models=["deepseek-chat", "deepseek-reasoner"],
        ),
        "ark": ProviderConfig(
            id="ark",
            kind="openai_compat",
            display_name="Volcengine Ark",
            base_url=ark_url,
            api_key_env="ARK_API_KEY",
            default_model="doubao-1-5-pro-32k",
            models=["doubao-1-5-pro-32k"],
        ),
        "openrouter": ProviderConfig(
            id="openrouter",
            kind="openai_compat",
            display_name="OpenRouter",
            base_url="https://openrouter.ai/api/v1",
            api_key_env="OPENROUTER_API_KEY",
            default_model="anthropic/claude-sonnet-4",
            models=["anthropic/claude-sonnet-4", "openai/gpt-4o"],
        ),
        "dashscope": ProviderConfig(
            id="dashscope",
            kind="openai_compat",
            display_name="Alibaba DashScope",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            api_key_env="DASHSCOPE_API_KEY",
            default_model="qwen-max",
            models=["qwen-max", "qwen-plus"],
        ),
        "local_qwen": ProviderConfig(
            id="local_qwen",
            kind="local_mlx",
            display_name="Local MLX (Qwen3.5 OptiQ :8103)",
            base_url="http://127.0.0.1:8103/v1",
            api_key_env="",
            default_model="qwen35-9b",
            models=["qwen35-9b", "qwen35-4b"],
            source="local_mlx",
        ),
        "local_embedding": ProviderConfig(
            id="local_embedding",
            kind="local_mlx",
            display_name="Local Embedding (Qwen3-Embedding :8104)",
            base_url=embed_url,
            api_key_env="",
            default_model=embed_model,
            models=[embed_model],
            source="local_mlx",
        ),
    }


def default_routing(providers: dict[str, ProviderConfig]) -> dict[RoleName, RoleRouteConfig]:
    """Return default role-based routing table."""
    brain_model = providers["research_brain"].default_model or "gpt-4o"
    lite_model = providers["research_lite"].default_model or "gpt-4o-mini"
    local_env_list = [p for p in providers.values() if p.source == "local_env" and p.default_model]

    # Respect Layer 1 explicit process environment overrides for BRAIN_* / LITE_*
    if local_env_list and not os.environ.get("BRAIN_API_KEY"):
        first_env = local_env_list[0]
        brain_primary = f"{first_env.id}/{first_env.default_model}"
        brain_fallbacks = [
            f"{p.id}/{p.default_model}" for p in local_env_list[1:]
        ] + ["local_qwen/qwen35-9b"]
    else:
        brain_primary = f"research_brain/{brain_model}"
        brain_fallbacks = ["openai/gpt-4o", "local_qwen/qwen35-9b"]

    lite_env = providers.get("env_lite")
    if lite_env and lite_env.default_model and not os.environ.get("LITE_API_KEY"):
        lite_primary = f"{lite_env.id}/{lite_env.default_model}"
    else:
        lite_primary = f"research_lite/{lite_model}"

    opt_model = providers["research_optimizer"].default_model or brain_model
    vis_model = providers["research_vision"].default_model or "gpt-4o"
    embed_model = providers["local_embedding"].default_model or "Qwen3-Embedding-0.6B-bf16"
    return {
        "brain": RoleRouteConfig(
            primary=brain_primary,
            fallbacks=brain_fallbacks,
        ),
        "lite": RoleRouteConfig(
            primary=lite_primary,
            fallbacks=["local_qwen/qwen35-4b"],
        ),
        "optimizer": RoleRouteConfig(
            primary=f"research_optimizer/{opt_model}",
            fallbacks=[brain_primary],
        ),
        "vision": RoleRouteConfig(
            primary=f"research_vision/{vis_model}",
            fallbacks=["openai/gpt-4o", "gemini/gemini-2.5-pro"],
        ),
        "embedding": RoleRouteConfig(
            primary=f"local_embedding/{embed_model}",
            fallbacks=[],
        ),
        "image": RoleRouteConfig(
            primary="local_mflux/qwen-image-2.1",
            fallbacks=["media-cli/image"],
        ),
        "video": RoleRouteConfig(
            primary="media-cli/seedance-2.6",
            fallbacks=[],
        ),
        "speech": RoleRouteConfig(
            primary="local_speech/cosyvoice3",
            fallbacks=[],
        ),
        "search": RoleRouteConfig(
            primary="tavily/search",
            fallbacks=[],
        ),
    }


def default_kb_mounts() -> list[KBMountConfig]:
    vault_path = os.environ.get("OBSIDIAN_VAULT_ROOT", str(DEFAULT_OBSIDIAN_VAULT_ROOT))
    return [
        KBMountConfig(
            name="obsidian-personal",
            path=vault_path,
            vault_id=DEFAULT_OBSIDIAN_VAULT_ID,
            index_file="research/索引.md",
            daily_dir="daily",
            daily_template="templates/日记模板.md",
            is_default=True,
        )
    ]


class MoonlightConfig(BaseModel):
    """Top-level Moonlight configuration persisted in MOONLIGHT_HOME/config.toml."""

    research_cli_root: Path = Field(
        default_factory=lambda: Path(
            os.environ.get("RESEARCH_CLI_ROOT", str(DEFAULT_RESEARCH_CLI_ROOT))
        ).expanduser()
    )
    rsi_cli_root: Path = Field(
        default_factory=lambda: Path(
            os.environ.get("RSI_CLI_ROOT", str(DEFAULT_RSI_CLI_ROOT))
        ).expanduser()
    )
    outputs_root: Path = Field(
        default_factory=lambda: Path(
            os.environ.get("RESEARCH_CLI_ROOT", str(DEFAULT_RESEARCH_CLI_ROOT))
        ).expanduser()
        / "outputs"
    )
    daemon: DaemonConfig = Field(default_factory=DaemonConfig)
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    memory_budget: MemoryBudgetConfig = Field(default_factory=MemoryBudgetConfig)
    providers: dict[str, ProviderConfig] = Field(default_factory=default_providers)
    routing: dict[RoleName, RoleRouteConfig] = Field(default_factory=dict)
    kb_mounts: list[KBMountConfig] = Field(default_factory=default_kb_mounts)

    @model_validator(mode="before")
    @classmethod
    def _derive_outputs_root(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("outputs_root") is None:
            rc_root = data.get("research_cli_root")
            if rc_root is not None:
                updated = dict(data)
                updated["outputs_root"] = Path(rc_root).expanduser() / "outputs"
                return updated
        return data

    @model_validator(mode="after")
    def _populate_missing_routes(self) -> MoonlightConfig:
        defaults = default_routing(self.providers)
        for role, route in defaults.items():
            if role not in self.routing:
                self.routing[role] = route
        return self

    def resolve_env_all(
        self, paths: MoonlightPaths | None = None
    ) -> tuple[dict[str, str], dict[str, str]]:
        extra_keys = [p.api_key_env for p in self.providers.values() if p.api_key_env]
        return resolve_env_map(
            paths=paths,
            research_cli_root=self.research_cli_root,
            extra_keys=extra_keys,
        )

    def resolve_env(
        self, key: str, default: str | None = None, paths: MoonlightPaths | None = None
    ) -> str | None:
        values, _ = self.resolve_env_all(paths=paths)
        return values.get(key, default)

    def get_secret_values(self, paths: MoonlightPaths | None = None) -> list[str]:
        """Collect all resolved key/token values for redaction scrubbing."""
        values, _ = self.resolve_env_all(paths=paths)
        secrets: list[str] = []
        for k, v in values.items():
            if v and any(marker in k.upper() for marker in ("KEY", "TOKEN", "SECRET", "PASSWORD")):
                secrets.append(v)
        return secrets

    def provider_api_key(
        self, provider_id: str, paths: MoonlightPaths | None = None
    ) -> str | None:
        provider = self.providers.get(provider_id)
        if not provider or not provider.api_key_env:
            return None
        return self.resolve_env(provider.api_key_env, paths=paths)


def _merge_config_data(
    raw: dict[str, Any],
    env_map: dict[str, str],
    local_env_providers: dict[str, ProviderConfig] | None = None,
) -> MoonlightConfig:
    base_providers: dict[str, ProviderConfig] = {}
    if local_env_providers:
        base_providers.update(local_env_providers)
    base_providers.update(default_providers(env_map))
    raw_providers = raw.get("providers")
    if isinstance(raw_providers, dict):
        for pid, pdata in raw_providers.items():
            if isinstance(pdata, dict):
                merged = dict(pdata)
                merged.setdefault("id", pid)
                if pid in base_providers:
                    existing = base_providers[pid].model_dump()
                    existing.update(merged)
                    base_providers[pid] = ProviderConfig(**existing)
                else:
                    base_providers[pid] = ProviderConfig(**merged)

    base_routing = default_routing(base_providers)
    raw_routing = raw.get("routing")
    if isinstance(raw_routing, dict):
        for role, rdata in raw_routing.items():
            if role in ALL_ROLES and isinstance(rdata, dict):
                base_routing[role] = RoleRouteConfig(**rdata)

    kwargs: dict[str, Any] = {}
    for field_name in (
        "research_cli_root",
        "rsi_cli_root",
        "outputs_root",
        "daemon",
        "runtime",
        "memory_budget",
        "kb_mounts",
    ):
        if field_name in raw:
            kwargs[field_name] = raw[field_name]

    if "research_cli_root" in raw and "outputs_root" not in raw:
        kwargs["outputs_root"] = Path(raw["research_cli_root"]).expanduser() / "outputs"

    kwargs["providers"] = base_providers
    kwargs["routing"] = base_routing
    return MoonlightConfig(**kwargs)


def load_config(
    paths: MoonlightPaths | None = None,
    readonly: bool = True,
) -> MoonlightConfig:
    """Load MoonlightConfig from MOONLIGHT_HOME/config.toml + .env defaults.

    When `readonly=True` (default), NEVER creates directories or files on disk.
    """
    resolved_paths = paths or MoonlightPaths.from_env()
    if not readonly:
        ensure_home_dirs(resolved_paths)

    raw_toml: dict[str, Any] = {}
    if resolved_paths.config_toml.is_file():
        with resolved_paths.config_toml.open("rb") as f:
            raw_toml = tomllib.load(f)

    research_root = Path(
        raw_toml.get(
            "research_cli_root",
            os.environ.get("RESEARCH_CLI_ROOT", str(DEFAULT_RESEARCH_CLI_ROOT)),
        )
    ).expanduser()
    env_map, _ = resolve_env_map(paths=resolved_paths, research_cli_root=research_root)
    local_env_provs = discover_local_env_providers(paths=resolved_paths)
    return _merge_config_data(raw_toml, env_map, local_env_providers=local_env_provs)


def _strip_secret_fields(obj: Any) -> Any:
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if k in {"api_key", "secret", "password", "token"} or v is None:
                continue
            cleaned[k] = _strip_secret_fields(v)
        return cleaned
    if isinstance(obj, list):
        return [_strip_secret_fields(item) for item in obj if item is not None]
    if isinstance(obj, Path):
        return str(obj)
    return obj


def save_config(config: MoonlightConfig, paths: MoonlightPaths | None = None) -> Path:
    """Persist MoonlightConfig to MOONLIGHT_HOME/config.toml (never writing API keys)."""
    resolved_paths = ensure_home_dirs(paths)
    payload = _strip_secret_fields(config.model_dump(mode="json", exclude_none=True))
    toml_text = tomli_w.dumps(payload)
    tmp_path = resolved_paths.config_toml.with_suffix(".toml.tmp")
    tmp_path.write_text(toml_text, encoding="utf-8")
    tmp_path.replace(resolved_paths.config_toml)
    return resolved_paths.config_toml


def set_env_secret(
    key: str,
    value: str,
    paths: MoonlightPaths | None = None,
) -> Path:
    """Write or update a secret key in MOONLIGHT_HOME/.env with 0600 permissions."""
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
        raise ValueError(f"Invalid environment variable name: {key!r}")
    if "\n" in value or "\r" in value:
        raise ValueError("Environment variable value must not contain newlines")

    resolved_paths = ensure_home_dirs(paths)
    env_path = resolved_paths.env_file

    lines: list[str] = []
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    formatted_line = f'{key}="{escaped}"'

    updated = False
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            existing_key = stripped.split("=", 1)[0].strip()
            if existing_key.startswith("export "):
                existing_key = existing_key[len("export ") :].strip()
            if existing_key == key:
                new_lines.append(formatted_line)
                updated = True
                continue
        new_lines.append(line)

    if not updated:
        new_lines.append(formatted_line)

    content = "\n".join(new_lines) + "\n"
    fd = os.open(env_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
    finally:
        try:
            os.chmod(env_path, 0o600)
        except OSError:
            pass
    return env_path
