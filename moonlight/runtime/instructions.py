"""Workspace instruction discovery (AGENTS.md / CLAUDE.md), pinned memory injection, and multimodal user content."""

from __future__ import annotations

import base64
import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from moonlight.config import MoonlightPaths
from moonlight.storage.db import Storage

MAX_INSTRUCTION_FILE_CHARS = 6_000
MAX_TOTAL_INSTRUCTION_CHARS = 14_000
MAX_MULTIMODAL_IMAGE_BYTES = 8 * 1024 * 1024
MAX_MULTIMODAL_IMAGES = 4

_IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})


@dataclass(slots=True)
class InstructionSource:
    path: Path
    scope: str  # "global" | "repo" | "workspace"
    content: str
    chars: int
    truncated: bool = False

    def to_metadata(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "name": self.path.name,
            "scope": self.scope,
            "chars": self.chars,
            "truncated": self.truncated,
        }


def _find_git_root(start: Path) -> Path | None:
    cur = start.expanduser().resolve()
    home = Path.home().resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return candidate
        if candidate == home:
            break
    return None


def discover_instruction_files(
    cwd: Path | str,
    paths: MoonlightPaths | None = None,
) -> list[InstructionSource]:
    """Discover hierarchical instruction files (`~/.moonlight/AGENTS.md` -> git root -> `cwd`)."""
    resolved_paths = paths or MoonlightPaths.from_env()
    resolved_cwd = Path(cwd).expanduser().resolve() if cwd else Path.cwd().resolve()

    candidates: list[tuple[str, Path]] = [
        ("global", resolved_paths.home / "AGENTS.md"),
    ]

    git_root = _find_git_root(resolved_cwd)
    if git_root is not None and git_root != resolved_cwd:
        candidates.append(("repo", git_root / "AGENTS.md"))
        candidates.append(("repo", git_root / "CLAUDE.md"))

    candidates.append(("workspace", resolved_cwd / "AGENTS.md"))
    candidates.append(("workspace", resolved_cwd / "AGENTS.override.md"))
    candidates.append(("workspace", resolved_cwd / "CLAUDE.md"))

    sources: list[InstructionSource] = []
    seen_real: set[str] = set()
    total_chars = 0

    for scope, path in candidates:
        if not path.is_file():
            continue
        try:
            real_key = str(path.resolve())
        except OSError:
            continue
        if real_key in seen_real:
            continue
        seen_real.add(real_key)

        try:
            raw = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not raw:
            continue

        remaining = MAX_TOTAL_INSTRUCTION_CHARS - total_chars
        if remaining <= 128:
            break

        limit = min(MAX_INSTRUCTION_FILE_CHARS, remaining)
        truncated = len(raw) > limit
        text = raw[:limit].rstrip() + ("\n...[truncated]" if truncated else "")
        total_chars += len(text)
        sources.append(
            InstructionSource(
                path=path,
                scope=scope,
                content=text,
                chars=len(text),
                truncated=truncated,
            )
        )

    return sources


def build_workspace_instructions_prompt(
    cwd: Path | str,
    paths: MoonlightPaths | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Build formatted instruction block and metadata list for session system prompts."""
    sources = discover_instruction_files(cwd, paths=paths)
    if not sources:
        return "", []

    sections = ["## Workspace & User Instructions"]
    for src in sources:
        sections.append(f"### [{src.scope}] {src.path}\n{src.content}")
    return "\n\n".join(sections), [s.to_metadata() for s in sources]


def build_pinned_memories_prompt(
    storage: Storage | None,
    cwd: Path | str,
    *,
    limit: int = 12,
) -> tuple[str, int]:
    """Build system-prompt block for pinned user/project memories scoped to `cwd` or global."""
    if storage is None:
        return "", 0
    try:
        all_memories = storage.list_memories(limit=100)
    except Exception:  # noqa: BLE001
        return "", 0

    resolved_cwd = str(Path(cwd).expanduser().resolve()) if cwd else ""
    selected = []
    for mem in all_memories:
        if not getattr(mem, "pinned", False):
            continue
        mem_cwd = str(getattr(mem, "scope_cwd", "") or getattr(mem, "cwd", "") or "").strip()
        if mem_cwd and resolved_cwd:
            try:
                norm_mem_cwd = str(Path(mem_cwd).expanduser().resolve())
            except OSError:
                norm_mem_cwd = mem_cwd
            if norm_mem_cwd != resolved_cwd and not resolved_cwd.startswith(norm_mem_cwd + "/"):
                continue
        selected.append(mem)
        if len(selected) >= limit:
            break

    if not selected:
        return "", 0

    lines = ["## Pinned Memories & User Preferences"]
    for mem in selected:
        title = str(getattr(mem, "title", "") or "Memory").strip()
        content = str(getattr(mem, "content", "") or "").strip()
        if len(content) > 400:
            content = content[:400].rstrip() + "..."
        lines.append(f"- **{title}**: {content}")
    return "\n".join(lines), len(selected)


def _is_image_attachment(att: dict[str, Any]) -> bool:
    mime = str(att.get("mime_type") or "").lower()
    if mime.startswith("image/") and mime != "image/svg+xml":
        return True
    path_str = str(att.get("path") or att.get("filename") or "").lower()
    return Path(path_str).suffix in _IMAGE_EXTENSIONS


def build_multimodal_user_content(
    text: str,
    attachments: list[dict[str, Any]] | None,
    *,
    max_image_bytes: int = MAX_MULTIMODAL_IMAGE_BYTES,
    max_images: int = MAX_MULTIMODAL_IMAGES,
) -> str | list[dict[str, Any]]:
    """Return multimodal OpenAI/LangChain content blocks when image attachments exist, else plain text."""
    if not attachments:
        return text

    image_blocks: list[dict[str, Any]] = []
    for att in attachments:
        if len(image_blocks) >= max_images:
            break
        if not isinstance(att, dict) or not _is_image_attachment(att):
            continue
        raw_path = str(att.get("path") or "").strip()
        if not raw_path:
            continue
        p = Path(raw_path).expanduser()
        if not p.is_file():
            continue
        try:
            size = p.stat().st_size
            if size <= 0 or size > max_image_bytes:
                continue
            raw_bytes = p.read_bytes()
        except OSError:
            continue
        mime = str(att.get("mime_type") or "").strip()
        if not mime.startswith("image/"):
            guessed, _ = mimetypes.guess_type(str(p))
            mime = guessed or "image/jpeg"
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        image_blocks.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
            }
        )

    if not image_blocks:
        return text

    blocks: list[dict[str, Any]] = []
    if text:
        blocks.append({"type": "text", "text": text})
    blocks.extend(image_blocks)
    return blocks
