"""Skills scanner, YAML frontmatter parser, tech-reports expansion, and readiness checker."""

from __future__ import annotations

import os
import re
import shutil
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from moonlight.config import (
    DEFAULT_RESEARCH_CLI_ROOT,
    MoonlightConfig,
    MoonlightPaths,
    get_repo_root,
    load_config,
    resolve_env_map,
)

SkillSource = Literal[
    "workspace",
    "moonlight",
    "agents",
    "codex",
    "user-global",
    "research-cli",
    "deep-mind",
]
SkillMountType = Literal["symlink", "copy", "local"]
ACTIVE_SKILL_SOURCES: frozenset[str] = frozenset(
    {"workspace", "moonlight", "agents", "codex", "user-global"}
)
LIBRARY_SKILL_SOURCES: frozenset[str] = frozenset({"research-cli", "deep-mind"})
DEFAULT_DEEP_MIND_ROOT = Path("/Users/chenxiang/Downloads/Git/deep-mind")
CODEX_MOUNT_SUBDIR = Path(".agents") / "skills"

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_CHECKPOINT_RE = re.compile(r"checkpoints/([A-Za-z0-9._-]+)")
_VENV_RE = re.compile(r"(?<!\w)(\.venv(?:-[a-z0-9_]+)?)(?![A-Za-z0-9_-])")
_ENV_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9_]*(?:_API_KEY|_TOKEN))\b")
_CODE_BLOCK_RE = re.compile(r"```(?:bash|sh|zsh|text|python)?\n(.*?)```", re.DOTALL)

_IGNORED_ENV_PLACEHOLDERS: frozenset[str] = frozenset(
    {"YOUR_API_KEY", "API_KEY", "MY_API_KEY", "ACCESS_TOKEN", "YOUR_TOKEN"}
)

_KNOWN_SKILL_DEPS: dict[str, dict[str, Any]] = {
    "local-image-generator": {
        "category": "offline-inference",
        "venvs": [".venv-mflux"],
        "checkpoints": ["Qwen-Image-2.1-mflux-q4"],
        "envs": [],
        "routing_hint": "Offline zero-cost MLX image generation (.venv-mflux); use `image-generator` for cloud multi-image fusion or 2K editing.",
    },
    "image-generator": {
        "category": "image-video",
        "venvs": [".venv"],
        "checkpoints": [],
        "envs": ["IMAGE_GEN_API_KEY"],
        "routing_hint": "Cloud Seedream image generation/editing; use `local-image-generator` for offline zero-cost generation.",
    },
    "video-generator": {
        "category": "image-video",
        "venvs": [".venv"],
        "checkpoints": [],
        "envs": ["VIDEO_GEN_API_KEY"],
        "routing_hint": "Cloud Seedance video generation; pair with `drama-video-creator` for multi-scene storyboards.",
    },
    "drama-video-creator": {
        "category": "image-video",
        "venvs": [".venv"],
        "checkpoints": [],
        "envs": ["VIDEO_GEN_API_KEY", "IMAGE_GEN_API_KEY"],
        "routing_hint": "End-to-end drama short video pipeline (script -> storyboard -> voice -> video).",
    },
    "poster-video-creator": {
        "category": "image-video",
        "venvs": [".venv"],
        "checkpoints": [],
        "envs": ["VIDEO_GEN_API_KEY", "IMAGE_GEN_API_KEY"],
        "routing_hint": "Multi-reference stylized poster/MV video generation.",
    },
    "picture-book": {
        "category": "image-video",
        "venvs": [".venv"],
        "checkpoints": [],
        "envs": ["IMAGE_GEN_API_KEY"],
        "routing_hint": "HTML curated knowledge picture-book workflow; use `picture-book-creator` for Markdown storybooks.",
    },
    "picture-book-creator": {
        "category": "image-video",
        "venvs": [".venv"],
        "checkpoints": [],
        "envs": ["IMAGE_GEN_API_KEY"],
        "routing_hint": "Markdown illustrated storybook creator; use `picture-book` for HTML curated albums.",
    },
    "qwen35-mlx-local": {
        "category": "offline-inference",
        "venvs": [".venv-optiq"],
        "checkpoints": ["Qwen3.5-4B-OptiQ-4bit"],
        "envs": [],
        "routing_hint": "Local Apple Silicon Qwen3.5 OptiQ LLM & Qwen3-Embedding deployment.",
    },
    "speech-analyze": {
        "category": "speech-audio",
        "venvs": [".venv-tts"],
        "checkpoints": ["SenseVoiceSmall"],
        "envs": [],
        "routing_hint": "Offline/online speech transcription & audio event analysis (SenseVoiceSmall :8101).",
    },
    "speech-generator": {
        "category": "speech-audio",
        "venvs": [".venv-cosyvoice"],
        "checkpoints": ["CosyVoice3-0.5B-fp16"],
        "envs": [],
        "routing_hint": "Offline CosyVoice2/3 zero-shot voice cloning (:8102) or cloud speech synthesis.",
    },
    "timeseries-forecast": {
        "category": "offline-inference",
        "venvs": [".venv"],
        "checkpoints": ["timesfm-3.0-pytorch"],
        "envs": [],
        "routing_hint": "Local TimesFM 3.0 / Chronos-2 time-series forecasting (:8000).",
    },
    "semantic-retrieval": {
        "category": "knowledge-retrieval",
        "venvs": [".venv"],
        "checkpoints": ["Qwen3-Embedding-0.6B-bf16"],
        "envs": [],
        "routing_hint": "Local semantic similarity & document retrieval.",
    },
    "web-crawler": {
        "category": "knowledge-retrieval",
        "venvs": [".venv"],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Web page scraping & topic collection (requests + BeautifulSoup).",
    },
    "markdown-to-html": {
        "category": "productivity",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Styled standalone HTML rendering from Markdown.",
    },
    "outputs-dashboard": {
        "category": "productivity",
        "venvs": [".venv"],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Offline Asset Hub gallery for outputs/ directory.",
    },
    "skill-creator": {
        "category": "development",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Authoring and evaluating new agent skills.",
    },
    "skill-optimizer": {
        "category": "development",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Trace-driven skill diagnostics, patching, and regression evaluation.",
    },
    "media-cli": {
        "category": "image-video",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Unified agent-first multimedia CLI & MCP workflow (image, video, audio, drama).",
    },
    "cross-verification": {
        "category": "development",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Evidence-first multi-agent cross-verification methodology from deep-mind/multi-agents.",
    },
    "architecture-design-doc": {
        "category": "research-reports",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Software architecture design documents with SVG diagrams.",
    },
    "architecture-diagram": {
        "category": "research-reports",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Dark-themed standalone SVG-in-HTML system/cloud architecture diagrams.",
    },
    "svg-diagram-verification": {
        "category": "research-reports",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "DOM geometry verification fallback for rendered SVG diagrams.",
    },
    "tech-report-writing": {
        "category": "research-reports",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Technical report writing with Zhihu cross-verification and MD/HTML dual output.",
    },
    "tech-research-report": {
        "category": "research-reports",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "End-to-end technical research report workflow (search -> verify -> MD/HTML -> SVG).",
    },
    "zhihu": {
        "category": "research-reports",
        "venvs": [],
        "checkpoints": [],
        "envs": [],
        "routing_hint": "Zhihu Open Platform search, deep research, trends, and creator analytics.",
    },
}


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    return obj


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    raw_yaml = match.group(1)
    body = text[match.end() :]
    try:
        parsed = yaml.safe_load(raw_yaml)
        if isinstance(parsed, dict):
            return _json_safe(parsed), body
    except yaml.YAMLError:
        pass
    return {}, body


def _infer_category(name: str, fm: dict[str, Any], description: str, parent_group: str = "") -> str:
    raw_cat = fm.get("category")
    if isinstance(raw_cat, str) and raw_cat.strip():
        norm = raw_cat.strip().lower()
        if norm in {"writing", "research", "reports"}:
            return "research-reports"
        return norm
    if name in _KNOWN_SKILL_DEPS:
        return str(_KNOWN_SKILL_DEPS[name]["category"])
    if parent_group == "tech-reports-skills":
        return "research-reports"
    haystack = f"{name} {description}".lower()
    if any(k in haystack for k in ("mflux", "mlx", "optiq", "timesfm", "离线", "offline")):
        return "offline-inference"
    if any(k in haystack for k in ("image", "video", "drama", "poster", "picture", "图像", "视频", "绘本")):
        return "image-video"
    if any(k in haystack for k in ("speech", "tts", "stt", "audio", "语音", "播客")):
        return "speech-audio"
    if any(k in haystack for k in ("report", "zhihu", "architecture", "diagram", "svg", "报告", "知乎")):
        return "research-reports"
    if any(k in haystack for k in ("retrieval", "crawler", "search", "knowledge", "检索", "爬虫")):
        return "knowledge-retrieval"
    if any(k in haystack for k in ("skill-", "code", "dev", "test")):
        return "development"
    return "productivity"


def _extract_tags(fm: dict[str, Any], parent_group: str = "") -> list[str]:
    tags: list[str] = []
    raw_tags = fm.get("tags")
    if isinstance(raw_tags, list):
        tags.extend(str(t).strip() for t in raw_tags if str(t).strip())
    elif isinstance(raw_tags, str) and raw_tags.strip():
        tags.extend(t.strip() for t in raw_tags.split(",") if t.strip())

    meta = fm.get("metadata")
    if isinstance(meta, dict):
        hermes = meta.get("hermes")
        if isinstance(hermes, dict) and isinstance(hermes.get("tags"), list):
            for t in hermes["tags"]:
                s = str(t).strip()
                if s and s not in tags:
                    tags.append(s)

    if parent_group and parent_group not in tags:
        tags.append(parent_group)
    return tags


def _extract_when_to_trigger(fm: dict[str, Any], description: str, body: str) -> str:
    explicit = fm.get("when_to_trigger")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    # Check common trigger headings in body
    trigger_heading_re = re.compile(
        r"^##\s+(?:何时使用|何时触发|适用场景|Trigger|When to [Tt]rigger|When to [Uu]se|Scope)\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    m = trigger_heading_re.search(body)
    if m:
        rest = body[m.end() :].lstrip("\n")
        next_h = re.search(r"^#{1,2}\s+", rest, re.MULTILINE)
        section = rest[: next_h.start()] if next_h else rest
        lines = [line.strip() for line in section.splitlines() if line.strip()]
        if lines:
            return " ".join(lines[:4])[:400]

    # Look for trigger sentence inside description
    for pattern in (
        r"(当用户.+)$",
        r"(Use when .+)$",
        r"(适用[：:].+)$",
    ):
        dm = re.search(pattern, description, re.IGNORECASE)
        if dm:
            return dm.group(1).strip()[:400]

    return description.strip()[:300]


def _extract_examples(fm: dict[str, Any], body: str) -> list[str]:
    explicit = fm.get("examples")
    if isinstance(explicit, list):
        cleaned = [str(item).strip() for item in explicit if str(item).strip()]
        if cleaned:
            return cleaned[:4]

    examples: list[str] = []
    # 1. Extract explicit user prompt examples (e.g. **用户输入**：... / 用户请求：...)
    for line in body.splitlines():
        stripped = line.strip()
        m = re.match(
            r"^(?:[-*]\s*)?(?:\*\*)?(?:用户输入|用户请求|Example\s*Prompt|Prompt)(?:\*\*)?[：:]\s*(.+)$",
            stripped,
            re.IGNORECASE,
        )
        if m:
            val = m.group(1).strip().strip('"').strip("'")
            if val and val not in examples:
                examples.append(val)
            if len(examples) >= 3:
                return examples

    # 2. Extract from ## 示例 / ## Examples section code blocks or bullet points
    ex_heading_re = re.compile(
        r"^##\s+(?:示例|使用示例|Examples?|Usage)\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    hm = ex_heading_re.search(body)
    if hm:
        rest = body[hm.end() :]
        next_h = re.search(r"^##\s+", rest, re.MULTILINE)
        section = rest[: next_h.start()] if next_h else rest
        for block in _CODE_BLOCK_RE.findall(section):
            lines = [ln.strip() for ln in block.splitlines() if ln.strip() and not ln.strip().startswith("#")]
            if lines:
                cmd = " ".join(lines[:2])
                if cmd not in examples:
                    examples.append(cmd[:240])
            if len(examples) >= 3:
                return examples

    # 3. Fallback: first 1-2 bash command lines in body
    for block in _CODE_BLOCK_RE.findall(body):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if lines:
            cmd = lines[0][:240]
            if cmd not in examples:
                examples.append(cmd)
        if len(examples) >= 2:
            break
    return examples


def _extract_requirements(
    name: str,
    fm: dict[str, Any],
    content_md: str,
) -> tuple[list[str], list[str], list[str]]:
    """Return (required_venvs, required_env_keys, required_checkpoints)."""
    known = _KNOWN_SKILL_DEPS.get(name, {})

    def _as_str_list(val: Any) -> list[str]:
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
        if isinstance(val, str) and val.strip():
            return [x.strip() for x in val.split(",") if x.strip()]
        return []

    # Venvs
    venvs = _as_str_list(fm.get("required_venv") or fm.get("venv"))
    if not venvs and "venvs" in known:
        venvs = list(known["venvs"])
    if not venvs:
        found_venvs: list[str] = []
        for v in _VENV_RE.findall(content_md):
            if v not in found_venvs:
                found_venvs.append(v)
        # Keep specific sub-venvs first; ignore generic .venv if not explicitly paired with python
        if found_venvs:
            venvs = found_venvs[:2]

    # Env keys
    envs = _as_str_list(fm.get("required_env") or fm.get("env"))
    if not envs and "envs" in known:
        envs = list(known["envs"])
    if not envs and name not in _KNOWN_SKILL_DEPS:
        for key in _ENV_KEY_RE.findall(content_md):
            if key not in _IGNORED_ENV_PLACEHOLDERS and key not in envs:
                envs.append(key)

    # Checkpoints
    checkpoints = _as_str_list(fm.get("required_checkpoints") or fm.get("checkpoints"))
    if not checkpoints and "checkpoints" in known:
        checkpoints = list(known["checkpoints"])
    if not checkpoints:
        for ckpt in _CHECKPOINT_RE.findall(content_md):
            if ckpt not in checkpoints:
                checkpoints.append(ckpt)

    return venvs, envs, checkpoints


class SkillDTO(BaseModel):
    """Skill card DTO aligned with SPEC.md §3.11."""

    name: str
    category: str
    source: SkillSource
    path: str
    description: str = ""
    when_to_trigger: str = ""
    required_venv: str | None = None
    required_env: list[str] = Field(default_factory=list)
    ready: bool = True
    missing_deps: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    content_md: str | None = None
    tags: list[str] = Field(default_factory=list)
    headings: list[str] = Field(default_factory=list)
    required_checkpoints: list[str] = Field(default_factory=list)
    routing_hint: str = ""
    parent_group: str = ""
    in_workspace: bool = False
    active_in_session: bool = False
    mounted_in_workspace: bool = False
    mount_type: SkillMountType | None = None
    workspace_path: str | None = None
    source_dir: str = ""


class SkillInfo(BaseModel):
    """Full parsed skill metadata and markdown body."""

    name: str
    category: str
    source: SkillSource
    path: str
    description: str = ""
    when_to_trigger: str = ""
    required_venv: str | None = None
    required_venvs: list[str] = Field(default_factory=list)
    required_env: list[str] = Field(default_factory=list)
    required_checkpoints: list[str] = Field(default_factory=list)
    ready: bool = True
    missing_deps: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    headings: list[str] = Field(default_factory=list)
    routing_hint: str = ""
    parent_group: str = ""
    in_workspace: bool = False
    active_in_session: bool = False
    mounted_in_workspace: bool = False
    mount_type: SkillMountType | None = None
    workspace_path: str | None = None
    source_dir: str = ""
    frontmatter: dict[str, Any] = Field(default_factory=dict)
    content_md: str = ""

    def to_dto(self, *, include_content: bool = False) -> SkillDTO:
        return SkillDTO(
            name=self.name,
            category=self.category,
            source=self.source,
            path=self.path,
            description=self.description,
            when_to_trigger=self.when_to_trigger,
            required_venv=self.required_venv,
            required_env=list(self.required_env),
            ready=self.ready,
            missing_deps=list(self.missing_deps),
            examples=list(self.examples),
            content_md=self.content_md if include_content else None,
            tags=list(self.tags),
            headings=list(self.headings),
            required_checkpoints=list(self.required_checkpoints),
            routing_hint=self.routing_hint,
            parent_group=self.parent_group,
            in_workspace=self.in_workspace,
            active_in_session=self.active_in_session,
            mounted_in_workspace=self.mounted_in_workspace,
            mount_type=self.mount_type,
            workspace_path=self.workspace_path,
            source_dir=self.source_dir,
        )


class SkillsScanner:
    """Codex-standard Skills scanner, progressive-disclosure builder, and workspace mounter.

    Discovery priority (lowest -> highest, higher overrides lower on name collision):
      1. External libraries: deep-mind -> research-cli/skills
      2. User global: ~/.gemini/config/skills -> ~/.codex/skills -> ~/.agents/skills -> ~/.moonlight/skills
      3. Project workspace (walking Git root -> cwd):
         <dir>/skills -> <dir>/.codex/skills -> <dir>/.agents/skills -> <dir>/.moonlight/skills
    """

    def __init__(
        self,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
        *,
        repo_root: Path | None = None,
        research_cli_root: Path | None = None,
        deep_mind_root: Path | None = None,
        include_host_global_skills: bool | None = None,
    ) -> None:
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self.repo_root = repo_root or get_repo_root()
        self.research_cli_root = (
            research_cli_root
            or self.config.research_cli_root
            or Path(os.environ.get("RESEARCH_CLI_ROOT", str(DEFAULT_RESEARCH_CLI_ROOT))).expanduser()
        )
        is_default_host = (
            self.research_cli_root.expanduser().resolve()
            == DEFAULT_RESEARCH_CLI_ROOT.expanduser().resolve()
        )
        if deep_mind_root is not None:
            self.deep_mind_root: Path | None = deep_mind_root.expanduser()
        else:
            self.deep_mind_root = DEFAULT_DEEP_MIND_ROOT if is_default_host else None
        self.include_host_global_skills = (
            include_host_global_skills if include_host_global_skills is not None else is_default_host
        )

    def _discover_deep_mind_skill_files(self) -> list[tuple[Path, str]]:
        """Discover unique SKILL.md files under deep-mind (media-cli, multi-agents/skills, etc.)."""
        if self.deep_mind_root is None or not self.deep_mind_root.is_dir():
            return []
        found: list[tuple[Path, str]] = []
        seen: set[Path] = set()
        candidates = [
            self.deep_mind_root / "media-cli" / "SKILL.md",
            *(
                p
                for p in sorted((self.deep_mind_root / "multi-agents" / "skills").glob("*/SKILL.md"))
                if (self.deep_mind_root / "multi-agents" / "skills").is_dir()
            ),
        ]
        for skill_md in candidates:
            if skill_md.is_file():
                resolved = skill_md.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    found.append((skill_md, "deep-mind"))
        return found

    @staticmethod
    def _workspace_chain_to_git_root(workspace_cwd: Path) -> list[Path]:
        """Return directories from Git repo root down to `workspace_cwd` (lowest -> highest priority)."""
        resolved = workspace_cwd.expanduser().resolve()
        if not resolved.is_dir():
            return []
        chain: list[Path] = [resolved]
        cur = resolved
        for _ in range(8):
            if (cur / ".git").exists():
                break
            parent = cur.parent
            if parent == cur:
                return [resolved]
            cur = parent
            chain.append(cur)
        chain.reverse()
        return chain

    def _skill_roots(self, *, cwd: Path | None = None) -> list[tuple[SkillSource, Path, str]]:
        """Ordered lowest-to-highest override priority (Codex standard: workspace beats user global)."""
        roots: list[tuple[SkillSource, Path, str]] = [
            ("research-cli", self.research_cli_root / "skills", "research-cli/skills"),
        ]

        if self.include_host_global_skills:
            home = Path.home()
            roots.extend(
                [
                    ("user-global", home / ".gemini" / "config" / "skills", "~/.gemini/config/skills"),
                    ("codex", home / ".codex" / "skills", "~/.codex/skills"),
                    ("agents", home / ".agents" / "skills", "~/.agents/skills"),
                ]
            )
        roots.append(("moonlight", self.paths.skills_dir, "~/.moonlight/skills"))

        target_cwd = cwd or self.repo_root
        for ws_dir in self._workspace_chain_to_git_root(target_cwd):
            roots.extend(
                [
                    ("workspace", ws_dir / "skills", "skills"),
                    ("workspace", ws_dir / ".codex" / "skills", ".codex/skills"),
                    ("workspace", ws_dir / ".agents" / "skills", ".agents/skills"),
                    ("workspace", ws_dir / ".moonlight" / "skills", ".moonlight/skills"),
                ]
            )
        return roots

    @staticmethod
    def _discover_skill_files(skills_root: Path) -> list[tuple[Path, str]]:
        """Return list of (SKILL.md path, parent_group) expanding tech-reports-skills."""
        if not skills_root.is_dir():
            return []

        discovered: list[tuple[Path, str]] = []
        for entry in sorted(skills_root.iterdir(), key=lambda p: p.name):
            if not entry.is_dir() or entry.name.startswith((".", "__")):
                continue
            if entry.name == "tech-reports-skills":
                for sub in sorted(entry.iterdir(), key=lambda p: p.name):
                    if not sub.is_dir() or sub.name.startswith((".", "__")):
                        continue
                    sub_md = sub / "SKILL.md"
                    if sub_md.is_file():
                        discovered.append((sub_md, "tech-reports-skills"))
                continue

            skill_md = entry / "SKILL.md"
            if skill_md.is_file():
                discovered.append((skill_md, ""))
        return discovered

    def _check_dependencies(
        self,
        *,
        venvs: list[str],
        envs: list[str],
        checkpoints: list[str],
        env_map: dict[str, str],
    ) -> list[str]:
        missing: list[str] = []
        for venv in venvs:
            py_bin = self.research_cli_root / venv / "bin" / "python"
            if not py_bin.is_file():
                missing.append(f"venv:{venv}")
        for ckpt in checkpoints:
            ckpt_dir = self.research_cli_root / "checkpoints" / ckpt
            if not ckpt_dir.is_dir():
                missing.append(f"checkpoint:{ckpt}")
        for env_key in envs:
            if not env_map.get(env_key):
                missing.append(f"env:{env_key}")
        return missing

    def _parse_skill_file(
        self,
        skill_md: Path,
        *,
        source: SkillSource,
        parent_group: str,
        env_map: dict[str, str],
        source_dir: str = "",
        active_workspace_cwd: Path | None = None,
    ) -> SkillInfo:
        content_md = skill_md.read_text(encoding="utf-8", errors="replace")
        fm, body = _parse_frontmatter(content_md)

        raw_name = fm.get("name")
        name = str(raw_name).strip() if isinstance(raw_name, str) and raw_name.strip() else skill_md.parent.name
        raw_desc = fm.get("description") or fm.get("description_zh") or ""
        description = str(raw_desc).strip()
        if not description:
            for line in body.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith(("#", ">", "---", "```")):
                    description = stripped[:300]
                    break

        category = _infer_category(name, fm, description, parent_group=parent_group)
        tags = _extract_tags(fm, parent_group=parent_group)
        headings = [m.group(2).strip() for m in _HEADING_RE.finditer(body)]
        when_to_trigger = _extract_when_to_trigger(fm, description, body)
        examples = _extract_examples(fm, body)
        venvs, envs, checkpoints = _extract_requirements(name, fm, content_md)
        missing_deps = self._check_dependencies(
            venvs=venvs,
            envs=envs,
            checkpoints=checkpoints,
            env_map=env_map,
        )
        routing_hint = str(fm.get("routing_hint") or _KNOWN_SKILL_DEPS.get(name, {}).get("routing_hint") or "")

        skill_dir = skill_md.parent
        in_workspace = source == "workspace"
        active_in_session = source in ACTIVE_SKILL_SOURCES
        mounted_in_workspace = False
        mount_type: SkillMountType | None = None
        workspace_path: str | None = None

        if in_workspace:
            workspace_path = str(skill_dir)
            if active_workspace_cwd is not None:
                mount_root = active_workspace_cwd.expanduser().resolve() / CODEX_MOUNT_SUBDIR
                try:
                    if skill_dir.parent.resolve() == mount_root:
                        mounted_in_workspace = True
                        mount_type = "symlink" if skill_dir.is_symlink() else "copy"
                    else:
                        mount_type = "local"
                except OSError:
                    mount_type = "local"
            else:
                mount_type = "symlink" if skill_dir.is_symlink() else "local"

        return SkillInfo(
            name=name,
            category=category,
            source=source,
            path=str(skill_dir),
            description=description,
            when_to_trigger=when_to_trigger,
            required_venv=venvs[0] if venvs else None,
            required_venvs=venvs,
            required_env=envs,
            required_checkpoints=checkpoints,
            ready=len(missing_deps) == 0,
            missing_deps=missing_deps,
            examples=examples,
            tags=tags,
            headings=headings,
            routing_hint=routing_hint,
            parent_group=parent_group,
            in_workspace=in_workspace,
            active_in_session=active_in_session,
            mounted_in_workspace=mounted_in_workspace,
            mount_type=mount_type,
            workspace_path=workspace_path,
            source_dir=source_dir or source,
            frontmatter=fm,
            content_md=content_md,
        )

    def scan_info(self, *, cwd: Path | str | None = None) -> list[SkillInfo]:
        """Scan all skill roots for `cwd` and return deduplicated SkillInfo objects (higher-priority source wins)."""
        active_cwd = Path(cwd).expanduser() if cwd is not None else self.repo_root
        extra_env_keys = [
            key
            for deps in _KNOWN_SKILL_DEPS.values()
            for key in deps.get("envs", ())
        ]
        env_map, _ = resolve_env_map(
            paths=self.paths,
            research_cli_root=self.research_cli_root,
            repo_root=self.repo_root,
            extra_keys=extra_env_keys,
        )

        by_name: dict[str, SkillInfo] = {}
        for skill_md, parent_group in self._discover_deep_mind_skill_files():
            info = self._parse_skill_file(
                skill_md,
                source="deep-mind",
                parent_group=parent_group,
                env_map=env_map,
                source_dir="deep-mind",
                active_workspace_cwd=active_cwd,
            )
            by_name[info.name] = info

        for source, root, src_label in self._skill_roots(cwd=active_cwd):
            for skill_md, parent_group in self._discover_skill_files(root):
                info = self._parse_skill_file(
                    skill_md,
                    source=source,
                    parent_group=parent_group,
                    env_map=env_map,
                    source_dir=src_label,
                    active_workspace_cwd=active_cwd,
                )
                by_name[info.name] = info

        return sorted(
            by_name.values(),
            key=lambda s: (
                0 if s.in_workspace else (1 if s.active_in_session else 2),
                s.category,
                s.name.lower(),
            ),
        )

    def scan(self, *, include_content: bool = False, cwd: Path | str | None = None) -> list[SkillDTO]:
        """Scan all skill roots and return SkillDTO cards."""
        return [info.to_dto(include_content=include_content) for info in self.scan_info(cwd=cwd)]

    def list_skills(
        self,
        *,
        include_content: bool = False,
        query: str = "",
        category: str | None = None,
        source: SkillSource | None = None,
        ready_only: bool = False,
        cwd: Path | str | None = None,
        workspace_only: bool = False,
        active_only: bool = False,
    ) -> list[SkillDTO]:
        """Filter scanned skills by search query, category, source, readiness, workspace, or active scope."""
        skills = self.scan(include_content=include_content, cwd=cwd)
        q = query.strip().lower()
        filtered: list[SkillDTO] = []
        for s in skills:
            if workspace_only and not s.in_workspace:
                continue
            if active_only and not s.active_in_session:
                continue
            if category and s.category != category:
                continue
            if source and s.source != source:
                continue
            if ready_only and not s.ready:
                continue
            if q:
                haystack = " ".join(
                    [s.name, s.category, s.description, s.when_to_trigger, " ".join(s.tags)]
                ).lower()
                if q not in haystack:
                    continue
            filtered.append(s)
        return filtered

    def get_skill(
        self,
        name: str,
        *,
        include_content: bool = True,
        cwd: Path | str | None = None,
    ) -> SkillDTO | None:
        """Look up a single skill by exact or case-insensitive name."""
        target = name.strip().lower()
        for info in self.scan_info(cwd=cwd):
            if info.name.lower() == target:
                return info.to_dto(include_content=include_content)
        return None

    def get_skill_info(self, name: str, *, cwd: Path | str | None = None) -> SkillInfo | None:
        """Look up full SkillInfo by exact or case-insensitive name."""
        target = name.strip().lower()
        for info in self.scan_info(cwd=cwd):
            if info.name.lower() == target:
                return info
        return None

    def mount_skill_to_workspace(
        self,
        skill_name: str,
        workspace_cwd: Path | str,
        *,
        mode: Literal["symlink", "copy"] = "symlink",
    ) -> dict[str, Any]:
        """Mount a skill from the library into Codex-standard `<workspace_cwd>/.agents/skills/<skill_name>`."""
        clean_name = skill_name.strip()
        if (
            not clean_name
            or "/" in clean_name
            or "\\" in clean_name
            or ".." in clean_name
            or "\x00" in clean_name
        ):
            raise ValueError(f"Invalid skill name: {skill_name!r}")

        ws_root = Path(workspace_cwd).expanduser().resolve()
        if not ws_root.is_dir():
            raise FileNotFoundError(f"Workspace directory not found: {workspace_cwd}")

        skill = self.get_skill_info(clean_name, cwd=ws_root)
        if skill is None:
            raise KeyError(f"Skill not found in skill library: {clean_name}")

        src_dir = Path(skill.path).expanduser().resolve()
        if not src_dir.is_dir() or not (src_dir / "SKILL.md").is_file():
            raise FileNotFoundError(f"Source skill directory invalid: {src_dir}")

        mount_root = ws_root / CODEX_MOUNT_SUBDIR
        mount_root.mkdir(parents=True, exist_ok=True)
        dest = mount_root / clean_name

        if dest.is_symlink():
            if dest.resolve() == src_dir and mode == "symlink":
                updated = self.get_skill(clean_name, include_content=False, cwd=ws_root)
                return {
                    "ok": True,
                    "skill_name": clean_name,
                    "mode": mode,
                    "workspace_path": str(dest),
                    "source_path": str(src_dir),
                    "skill": updated.model_dump(mode="json") if updated else None,
                }
            dest.unlink()
        elif dest.exists():
            if dest.resolve() == src_dir:
                updated = self.get_skill(clean_name, include_content=False, cwd=ws_root)
                return {
                    "ok": True,
                    "skill_name": clean_name,
                    "mode": "local",
                    "workspace_path": str(dest),
                    "source_path": str(src_dir),
                    "skill": updated.model_dump(mode="json") if updated else None,
                }
            raise FileExistsError(
                f"Skill '{clean_name}' already exists as a local directory at {dest}"
            )

        if mode == "symlink":
            dest.symlink_to(src_dir, target_is_directory=True)
        else:
            shutil.copytree(src_dir, dest)

        updated = self.get_skill(clean_name, include_content=False, cwd=ws_root)
        return {
            "ok": True,
            "skill_name": clean_name,
            "mode": mode,
            "workspace_path": str(dest),
            "source_path": str(src_dir),
            "skill": updated.model_dump(mode="json") if updated else None,
        }

    def unmount_skill_from_workspace(
        self,
        skill_name: str,
        workspace_cwd: Path | str,
    ) -> dict[str, Any]:
        """Remove a mounted skill from `<workspace_cwd>/.agents/skills/<skill_name>` without touching library sources."""
        clean_name = skill_name.strip()
        if (
            not clean_name
            or "/" in clean_name
            or "\\" in clean_name
            or ".." in clean_name
            or "\x00" in clean_name
        ):
            raise ValueError(f"Invalid skill name: {skill_name!r}")

        ws_root = Path(workspace_cwd).expanduser().resolve()
        mount_root = ws_root / CODEX_MOUNT_SUBDIR
        dest = mount_root / clean_name
        if dest.parent != mount_root:
            raise PermissionError("Target escapes workspace .agents/skills directory")

        if dest.is_symlink():
            dest.unlink()
        elif dest.is_dir():
            shutil.rmtree(dest)
        else:
            raise FileNotFoundError(f"Skill '{clean_name}' is not mounted in {mount_root}")

        updated = self.get_skill(clean_name, include_content=False, cwd=ws_root)
        return {
            "ok": True,
            "skill_name": clean_name,
            "removed_path": str(dest),
            "skill": updated.model_dump(mode="json") if updated else None,
        }

    def build_skills_system_prompt(
        self,
        *,
        cwd: Path | str | None = None,
        max_skills: int = 40,
    ) -> str:
        """Build a strict Codex-standard `<available_skills>` index for System Prompt injection.

        Only active skills (project workspace + explicit user-global directories) are injected.
        External catalog libraries (`research-cli`, `deep-mind`) are NOT auto-loaded unless mounted
        into the workspace's `.agents/skills/` directory.
        """
        infos = [s for s in self.scan_info(cwd=cwd) if s.ready and s.active_in_session][:max_skills]
        if not infos:
            return ""

        workspace_skills = [s for s in infos if s.in_workspace]
        global_skills = [s for s in infos if not s.in_workspace and s.active_in_session]

        lines: list[str] = [
            "<available_skills>",
            (
                "Follow progressive disclosure (Codex / Open Agent Skills standard): if a skill below fits the user's task, "
                "call `load_skill(name=...)` or `read_file` on its SKILL.md before executing. "
                "Workspace skills (`.agents/skills`, `.codex/skills`, `.moonlight/skills`, `skills/`) take highest priority."
            ),
        ]
        if workspace_skills:
            lines.append("\nWorkspace Skills (active in current project):")
            for s in workspace_skills:
                desc = " ".join(s.description.split())[:140]
                lines.append(f"- {s.name} ({s.path}/SKILL.md): {desc}")
        if global_skills:
            lines.append("\nUser Global Skills (explicitly installed):")
            for s in global_skills:
                desc = " ".join(s.description.split())[:120]
                lines.append(f"- {s.name} [{s.source}] ({s.path}/SKILL.md): {desc}")
        lines.append("</available_skills>")
        return "\n".join(lines)


def scan_skills(
    *,
    config: MoonlightConfig | None = None,
    paths: MoonlightPaths | None = None,
    include_content: bool = False,
) -> list[SkillDTO]:
    """Convenience helper to scan skills read-only."""
    return SkillsScanner(config=config, paths=paths).scan(include_content=include_content)
