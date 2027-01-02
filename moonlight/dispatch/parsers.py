"""Output, NDJSON stream, and artifact parsers for external CLI tasks."""

from __future__ import annotations

import json
import mimetypes
import os
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from moonlight.config import MoonlightPaths

ArtifactKind = Literal["image", "video", "audio", "html", "document", "data", "file"]

_EXT_MAP: dict[str, tuple[ArtifactKind, str]] = {
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".webp": ("image", "image/webp"),
    ".gif": ("image", "image/gif"),
    ".svg": ("image", "image/svg+xml"),
    ".mp4": ("video", "video/mp4"),
    ".mov": ("video", "video/quicktime"),
    ".webm": ("video", "video/webm"),
    ".mkv": ("video", "video/x-matroska"),
    ".mp3": ("audio", "audio/mpeg"),
    ".wav": ("audio", "audio/wav"),
    ".m4a": ("audio", "audio/mp4"),
    ".flac": ("audio", "audio/flac"),
    ".ogg": ("audio", "audio/ogg"),
    ".opus": ("audio", "audio/opus"),
    ".html": ("html", "text/html"),
    ".htm": ("html", "text/html"),
    ".md": ("document", "text/markdown"),
    ".pdf": ("document", "application/pdf"),
    ".docx": ("document", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".txt": ("document", "text/plain"),
    ".json": ("data", "application/json"),
    ".csv": ("data", "text/csv"),
}

_ARTIFACT_EXTENSIONS_PATTERN = (
    r"(?:png|jpe?g|webp|gif|svg|mp4|mov|webm|mkv|mp3|wav|m4a|flac|ogg|opus|html?|pdf|md|csv|json|docx)"
)
_ARTIFACT_EXTENSIONS_SET: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".svg",
        ".mp4",
        ".mov",
        ".webm",
        ".mkv",
        ".mp3",
        ".wav",
        ".m4a",
        ".flac",
        ".ogg",
        ".opus",
        ".html",
        ".htm",
        ".pdf",
        ".md",
        ".csv",
        ".json",
        ".docx",
    }
)
# Linear-time tokenizer (single character class, zero nested quantifiers / ReDoS-safe)
_PATH_TOKEN_RE = re.compile(r"[^\s\"'<>|()\[\]{};,`*:!?。，、；：！？（）【】《》]+")
_REL_PATH_SHAPE_RE = re.compile(r"^(?:\./|\.\./)?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$")
_MAX_CANDIDATE_PATH_LEN = 512
_MAX_ARTIFACT_SCAN_BYTES = 262_144

_OBSIDIAN_CLOSED_MARKERS: tuple[str, ...] = (
    "obsidian is not running",
    "app is not running",
    "not open",
    "connection refused",
    "could not connect",
    "failed to connect",
    "ipc",
    "socket",
    "econnrefused",
    "no such file or directory",
)


class ExtractedArtifact(BaseModel):
    """Normalized artifact discovered from CLI JSON or text output."""

    path: str
    kind: ArtifactKind = "file"
    mime_type: str = "application/octet-stream"
    title: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class StreamChunk(BaseModel):
    """Normalized streaming progress chunk from an external CLI."""

    stream_type: Literal["text", "thinking", "tool", "status", "error", "result"] = "text"
    text: str = ""
    thinking: str = ""
    tool_name: str = ""
    tool_status: str = ""
    progress: float | None = None
    is_final: bool = False
    artifacts: list[ExtractedArtifact] = Field(default_factory=list)
    raw: dict[str, Any] | None = None


class ParsedOutput(BaseModel):
    """Final parsed output envelope from a CLI task."""

    ok: bool = True
    summary: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[ExtractedArtifact] = Field(default_factory=list)
    error: str | None = None


def infer_mime_and_kind(
    path: str | Path,
    *,
    explicit_mime: str | None = None,
    explicit_kind: str | None = None,
) -> tuple[ArtifactKind, str]:
    """Infer `(kind, mime_type)` from file suffix and optional overrides."""
    suffix = Path(str(path)).suffix.lower()
    inferred_kind: ArtifactKind = "file"
    inferred_mime = "application/octet-stream"

    if suffix in _EXT_MAP:
        inferred_kind, inferred_mime = _EXT_MAP[suffix]
    else:
        guessed, _ = mimetypes.guess_type(str(path))
        if guessed:
            inferred_mime = guessed
            if guessed.startswith("image/"):
                inferred_kind = "image"
            elif guessed.startswith("video/"):
                inferred_kind = "video"
            elif guessed.startswith("audio/"):
                inferred_kind = "audio"
            elif guessed == "text/html":
                inferred_kind = "html"
            elif guessed.startswith("text/"):
                inferred_kind = "document"

    if explicit_mime:
        inferred_mime = explicit_mime
        if not explicit_kind:
            if explicit_mime.startswith("image/"):
                inferred_kind = "image"
            elif explicit_mime.startswith("video/"):
                inferred_kind = "video"
            elif explicit_mime.startswith("audio/"):
                inferred_kind = "audio"
            elif explicit_mime == "text/html":
                inferred_kind = "html"

    if explicit_kind in {"image", "video", "audio", "html", "document", "data", "file"}:
        inferred_kind = explicit_kind  # type: ignore[assignment]

    return inferred_kind, inferred_mime


_SYSTEM_SENSITIVE_PREFIXES: tuple[str, ...] = (
    "/etc",
    "/private/etc",
    "/system",
    "/usr",
    "/bin",
    "/sbin",
    "/dev",
    "/proc",
    "/sys",
)


def _realpath(path: str | Path) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def _is_under_realpath(target_real: str, root_real: str) -> bool:
    try:
        return os.path.commonpath([target_real, root_real]) == root_real
    except ValueError:
        return False


def _is_sensitive_path(target_real: str) -> bool:
    name = Path(target_real).name.lower()
    if name == ".env" or name.startswith(".env."):
        return True

    lowered = target_real.lower()
    for prefix in _SYSTEM_SENSITIVE_PREFIXES:
        if lowered == prefix or lowered.startswith(prefix + "/"):
            return True

    try:
        paths = MoonlightPaths.from_env()
        sensitive_targets = (
            _realpath(paths.env_file),
            _realpath(paths.config_toml),
            _realpath(paths.db_path),
            _realpath(paths.checkpoints_db),
        )
        for sensitive in sensitive_targets:
            if target_real == sensitive or target_real.startswith(sensitive + "-"):
                return True
    except OSError:
        pass
    return False


def _normalize_candidate_path(
    raw_path: str,
    *,
    base_cwd: Path | None = None,
) -> Path:
    expanded = os.path.expanduser(raw_path)
    if not os.path.isabs(expanded) and base_cwd is not None:
        expanded = os.path.join(str(base_cwd), expanded)
    return Path(_realpath(expanded))


def discover_extra_output_roots() -> list[Path]:
    """Discover safe local media CLI output directories (e.g. media-cli/outputs)."""
    roots: list[Path] = []
    candidates = [
        Path.home() / ".local" / "bin" / "media-cli",
        Path("/Users/chenxiang/Downloads/Git/deep-mind/media-cli/outputs"),
    ]
    for cand in candidates:
        try:
            if cand.name == "media-cli" and cand.exists():
                real_bin = Path(os.path.realpath(str(cand)))
                # .../media-cli/bin/media-cli -> .../media-cli/outputs
                out_dir = real_bin.parent.parent / "outputs"
                if out_dir.is_dir():
                    roots.append(Path(os.path.realpath(str(out_dir))))
            elif cand.is_dir():
                roots.append(Path(os.path.realpath(str(cand))))
        except OSError:
            continue
    dedup: list[Path] = []
    seen: set[str] = set()
    for r in roots:
        s = str(r)
        if s not in seen:
            seen.add(s)
            dedup.append(r)
    return dedup


def is_artifact_path_allowed(
    path: str | Path,
    *,
    base_cwd: Path | None = None,
    outputs_root: Path | None = None,
    extra_roots: list[Path] | None = None,
) -> bool:
    """Return True iff `os.path.realpath(path)` is non-sensitive and inside allowed roots."""
    real = _realpath(path)
    if _is_sensitive_path(real):
        return False

    if base_cwd is None and outputs_root is None and not extra_roots:
        return True

    roots: list[str] = []
    if base_cwd is not None:
        roots.append(_realpath(base_cwd))
    if outputs_root is not None:
        roots.append(_realpath(outputs_root))
    if extra_roots:
        for r in extra_roots:
            roots.append(_realpath(r))

    return any(_is_under_realpath(real, root) for root in roots)


def _is_within_roots(
    path: Path,
    *,
    base_cwd: Path | None = None,
    outputs_root: Path | None = None,
    extra_roots: list[Path] | None = None,
) -> bool:
    return is_artifact_path_allowed(
        path, base_cwd=base_cwd, outputs_root=outputs_root, extra_roots=extra_roots
    )


def _dedupe_artifacts(items: list[ExtractedArtifact]) -> list[ExtractedArtifact]:
    seen: set[str] = set()
    out: list[ExtractedArtifact] = []
    for item in items:
        key = item.path
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def extract_artifacts_from_json(
    payload: Any,
    *,
    base_cwd: Path | None = None,
    outputs_root: Path | None = None,
    extra_roots: list[Path] | None = None,
) -> list[ExtractedArtifact]:
    """Extract normalized artifacts from JSON payload (`artifacts[]` and common path keys)."""
    found: list[ExtractedArtifact] = []
    if not isinstance(payload, dict):
        return found

    def _add_entry(entry: Any, source_key: str) -> None:
        if isinstance(entry, str) and entry.strip():
            norm = _normalize_candidate_path(entry.strip(), base_cwd=base_cwd)
            if not is_artifact_path_allowed(
                norm, base_cwd=base_cwd, outputs_root=outputs_root, extra_roots=extra_roots
            ):
                return
            kind, mime = infer_mime_and_kind(norm)
            found.append(
                ExtractedArtifact(
                    path=str(norm),
                    kind=kind,
                    mime_type=mime,
                    title=norm.name,
                    metadata={"source": source_key},
                )
            )
        elif isinstance(entry, dict):
            raw = entry.get("path") or entry.get("file") or entry.get("output_path")
            if isinstance(raw, str) and raw.strip():
                norm = _normalize_candidate_path(raw.strip(), base_cwd=base_cwd)
                if not is_artifact_path_allowed(
                    norm, base_cwd=base_cwd, outputs_root=outputs_root, extra_roots=extra_roots
                ):
                    return
                kind, mime = infer_mime_and_kind(
                    norm,
                    explicit_mime=entry.get("mime_type"),
                    explicit_kind=entry.get("kind") or entry.get("type"),
                )
                meta = {
                    k: v
                    for k, v in entry.items()
                    if k not in {"path", "file", "mime_type", "kind", "title"}
                }
                meta.setdefault("source", source_key)
                found.append(
                    ExtractedArtifact(
                        path=str(norm),
                        kind=kind,
                        mime_type=mime,
                        title=str(entry.get("title") or norm.name),
                        metadata=meta,
                    )
                )

    artifacts_field = payload.get("artifacts")
    if isinstance(artifacts_field, list):
        for item in artifacts_field:
            _add_entry(item, "json.artifacts")

    data_field = payload.get("data")
    if isinstance(data_field, dict):
        if isinstance(data_field.get("artifacts"), list):
            for item in data_field["artifacts"]:
                _add_entry(item, "json.data.artifacts")
        for key in ("output_path", "image_path", "video_path", "audio_path", "report_path"):
            if key in data_field:
                _add_entry(data_field[key], f"json.data.{key}")
        for list_key in ("files", "output_files", "paths"):
            if isinstance(data_field.get(list_key), list):
                for item in data_field[list_key]:
                    _add_entry(item, f"json.data.{list_key}")

    for key in ("output_path", "image_path", "video_path", "audio_path", "report_path"):
        if key in payload:
            _add_entry(payload[key], f"json.{key}")

    for list_key in ("files", "output_files"):
        if isinstance(payload.get(list_key), list):
            for item in payload[list_key]:
                _add_entry(item, f"json.{list_key}")

    return _dedupe_artifacts(found)


def _extract_candidate_path_token(raw_token: str) -> str | None:
    """Validate a single non-whitespace token as a local artifact path in O(len(token)) time."""
    if not raw_token or len(raw_token) > _MAX_CANDIDATE_PATH_LEN:
        return None
    if "://" in raw_token or ";base64," in raw_token:
        return None
    token = raw_token.rstrip(".")
    if not token or "/" not in token:
        return None

    # Check extension before doing any path shape validation (fast O(1) suffix check)
    dot_idx = token.rfind(".")
    if dot_idx <= 0:
        return None
    ext = token[dot_idx:].lower()
    if ext not in _ARTIFACT_EXTENSIONS_SET:
        return None

    if token.startswith(("/", "~/")):
        return token
    if _REL_PATH_SHAPE_RE.match(token):
        return token
    return None


def extract_artifacts_from_text(
    text: str,
    *,
    base_cwd: Path | None = None,
    outputs_root: Path | None = None,
    extra_roots: list[Path] | None = None,
    existing_only: bool = False,
) -> list[ExtractedArtifact]:
    """Extract file paths in stdout/stderr inside allowed output/workspace roots (ReDoS-safe)."""
    if not text:
        return []

    scan_text = text if len(text) <= _MAX_ARTIFACT_SCAN_BYTES else text[:_MAX_ARTIFACT_SCAN_BYTES]
    found: list[ExtractedArtifact] = []
    for match in _PATH_TOKEN_RE.finditer(scan_text):
        raw_path = _extract_candidate_path_token(match.group(0))
        if not raw_path:
            continue
        norm = _normalize_candidate_path(raw_path, base_cwd=base_cwd)
        if not _is_within_roots(
            norm, base_cwd=base_cwd, outputs_root=outputs_root, extra_roots=extra_roots
        ):
            continue
        if existing_only and not norm.is_file():
            continue
        kind, mime = infer_mime_and_kind(norm)
        found.append(
            ExtractedArtifact(
                path=str(norm),
                kind=kind,
                mime_type=mime,
                title=norm.name,
                metadata={"source": "text_regex"},
            )
        )
    return _dedupe_artifacts(found)


def _extract_last_json_object(raw_text: str) -> dict[str, Any] | None:
    text = raw_text.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Fallback: scan lines from the bottom or find final JSON object
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidate = text[first_brace : last_brace + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return None


def parse_media_cli_json(
    raw_text: str,
    *,
    base_cwd: Path | None = None,
    outputs_root: Path | None = None,
    extra_roots: list[Path] | None = None,
) -> ParsedOutput:
    """Parse `media-cli --json` envelope `{ok, command, artifacts, data, error}`."""
    payload = _extract_last_json_object(raw_text)
    if payload is None:
        text_artifacts = extract_artifacts_from_text(
            raw_text, base_cwd=base_cwd, outputs_root=outputs_root, extra_roots=extra_roots
        )
        return ParsedOutput(
            ok=False,
            summary=raw_text.strip()[:500],
            artifacts=text_artifacts,
            error="Invalid or missing JSON output from media-cli",
        )

    ok = bool(payload.get("ok", True))
    error = payload.get("error")
    if isinstance(error, dict):
        error = error.get("message") or json.dumps(error, ensure_ascii=False)
    elif error is not None:
        error = str(error)

    data = payload.get("data")
    if not isinstance(data, dict):
        data = {
            k: v
            for k, v in payload.items()
            if k not in {"ok", "command", "artifacts", "error"}
        }

    summary = ""
    for candidate_key in ("summary", "message", "text", "result"):
        val = payload.get(candidate_key) or (data.get(candidate_key) if isinstance(data, dict) else None)
        if isinstance(val, str) and val.strip():
            summary = val.strip()
            break
    if not summary:
        cmd_name = payload.get("command", "media-cli")
        summary = f"{cmd_name}: {'ok' if ok else (error or 'failed')}"

    json_artifacts = extract_artifacts_from_json(
        payload, base_cwd=base_cwd, outputs_root=outputs_root, extra_roots=extra_roots
    )
    text_artifacts = extract_artifacts_from_text(
        raw_text, base_cwd=base_cwd, outputs_root=outputs_root, extra_roots=extra_roots
    )
    all_artifacts = _dedupe_artifacts([*json_artifacts, *text_artifacts])

    return ParsedOutput(
        ok=ok,
        summary=summary,
        data=data,
        artifacts=all_artifacts,
        error=error,
    )


def parse_ndjson_line(
    line: str,
    cli_name: str = "",
    *,
    base_cwd: Path | None = None,
    outputs_root: Path | None = None,
) -> StreamChunk | None:
    """Parse a single NDJSON line from `agy --output-format stream-json` or `hermes --format stream-json`."""
    stripped = line.strip()
    if not stripped:
        return None

    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError:
        return StreamChunk(stream_type="text", text=stripped)

    if not isinstance(obj, dict):
        return StreamChunk(stream_type="text", text=stripped)

    ev_type = str(obj.get("type") or obj.get("event") or "").lower()
    artifacts = extract_artifacts_from_json(obj, base_cwd=base_cwd, outputs_root=outputs_root)

    # Thinking / reasoning deltas
    if any(tok in ev_type for tok in ("thinking", "reasoning")):
        thinking_text = _extract_str(obj, "delta", "thinking", "text", "content")
        return StreamChunk(
            stream_type="thinking",
            thinking=thinking_text,
            text=thinking_text,
            artifacts=artifacts,
            raw=obj,
        )

    # Error events
    if ev_type in {"error", "turn.failed", "failed"} or "error" in obj and obj.get("ok") is False:
        err_msg = _extract_str(obj, "error", "message", "text")
        return StreamChunk(
            stream_type="error",
            text=err_msg,
            is_final=True,
            artifacts=artifacts,
            raw=obj,
        )

    # Tool events (agy / hermes / stream-json variants)
    if any(tok in ev_type for tok in ("tool", "function_call")):
        tool_name = str(
            obj.get("tool_name")
            or obj.get("name")
            or (obj.get("tool") or {}).get("name", "")
            or ""
        )
        tool_status = str(obj.get("status") or ev_type)
        text = _extract_str(obj, "summary", "output", "text", "delta") or f"[{tool_name}] {tool_status}".strip()
        return StreamChunk(
            stream_type="tool",
            text=text,
            tool_name=tool_name,
            tool_status=tool_status,
            artifacts=artifacts,
            raw=obj,
        )

    # Final / result events
    if ev_type in {"result", "done", "completed", "turn.completed", "final"} or obj.get("done") is True:
        final_text = _extract_str(obj, "result", "response", "text", "content", "summary", "message")
        return StreamChunk(
            stream_type="result",
            text=final_text,
            is_final=True,
            artifacts=artifacts,
            raw=obj,
        )

    # Assistant text delta / message
    if any(tok in ev_type for tok in ("text", "delta", "message", "assistant", "content", "chunk")) or not ev_type:
        text_val = _extract_str(obj, "delta", "text", "content", "message", "response")
        if not text_val and isinstance(obj.get("data"), dict):
            text_val = _extract_str(obj["data"], "delta", "text", "content", "message")
        return StreamChunk(
            stream_type="text",
            text=text_val or stripped,
            artifacts=artifacts,
            raw=obj,
        )

    status_text = _extract_str(obj, "message", "status", "text") or ev_type
    return StreamChunk(
        stream_type="status",
        text=status_text,
        progress=obj.get("progress") if isinstance(obj.get("progress"), (int, float)) else None,
        artifacts=artifacts,
        raw=obj,
    )


def _extract_str(obj: dict[str, Any], *keys: str) -> str:
    for key in keys:
        val = obj.get(key)
        if isinstance(val, str) and val:
            return val
        if isinstance(val, dict):
            nested = val.get("text") or val.get("content") or val.get("message")
            if isinstance(nested, str) and nested:
                return nested
    return ""


def parse_text_progress_line(line: str) -> StreamChunk:
    """Normalize a plain text stdout/stderr line into a StreamChunk."""
    stripped = line.rstrip("\r\n")
    return StreamChunk(stream_type="text", text=stripped)


def detect_obsidian_closed_error(text: str) -> bool:
    """Return True if Obsidian CLI output indicates the Obsidian desktop app is closed/unreachable."""
    lowered = text.lower()
    return any(marker in lowered for marker in _OBSIDIAN_CLOSED_MARKERS)
