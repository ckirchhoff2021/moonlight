"""Workspace folder picker, directory browser, file tree explorer, and safe file preview APIs."""

from __future__ import annotations

import asyncio
import mimetypes
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from moonlight.config import MoonlightPaths

router = APIRouter()

_DEFAULT_IGNORED_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    ".tox",
    ".nox",
    ".venv",
    ".venv-optiq",
    ".venv-tts",
    ".venv-cosyvoice",
    ".venv-mflux",
    "venv",
    "dist",
    "build",
    ".next",
    ".nuxt",
    ".cache",
    ".parcel-cache",
    "coverage",
    ".DS_Store",
}

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp", ".ico"}
_AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".ogg", ".flac", ".opus"}
_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv"}
_RAW_PREVIEW_EXTS = _IMAGE_EXTS | _AUDIO_EXTS | _VIDEO_EXTS | {".pdf"}

_BINARY_HINT_EXTS = {
    ".pyc",
    ".pyo",
    ".so",
    ".dylib",
    ".dll",
    ".exe",
    ".o",
    ".a",
    ".zip",
    ".tar",
    ".gz",
    ".bz2",
    ".xz",
    ".7z",
    ".rar",
    ".whl",
    ".egg",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".icns",
    ".ttf",
    ".otf",
    ".woff",
    ".woff2",
    ".safetensors",
    ".bin",
    ".pt",
    ".pth",
    ".onnx",
    ".gguf",
    ".npz",
    ".npy",
    ".parquet",
}

_LANG_BY_EXT: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".json": "json",
    ".jsonl": "json",
    ".md": "markdown",
    ".markdown": "markdown",
    ".mdx": "markdown",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".sh": "bash",
    ".zsh": "bash",
    ".bash": "bash",
    ".swift": "swift",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cc": "cpp",
    ".css": "css",
    ".scss": "scss",
    ".html": "html",
    ".htm": "html",
    ".xml": "xml",
    ".svg": "xml",
    ".sql": "sql",
    ".dockerfile": "dockerfile",
    ".ini": "ini",
    ".cfg": "ini",
    ".conf": "ini",
    ".txt": "text",
    ".csv": "csv",
    ".tsv": "csv",
    ".log": "log",
}

_MAX_PREVIEW_BYTES = 512 * 1024  # 512 KB
_MAX_TREE_ENTRIES = 500
_MAX_SEARCH_MATCHES = 100
_MAX_SEARCH_VISITED = 4000


class PickFolderReq(BaseModel):
    initial_path: str | None = None


def _resolve_workspace_root(cwd: str) -> Path:
    if not cwd or not cwd.strip():
        raise HTTPException(status_code=400, detail="Workspace path (cwd) is required")
    root = Path(os.path.realpath(os.path.expanduser(cwd.strip())))
    if not root.exists() or not root.is_dir():
        raise HTTPException(status_code=404, detail=f"Workspace directory not found: {cwd}")
    return root


def _is_sensitive_workspace_file(target: Path) -> bool:
    name = target.name.lower()
    if name == ".env" or name.startswith(".env."):
        return True
    try:
        paths = MoonlightPaths.from_env()
        home_root = Path(os.path.realpath(paths.home))
        if (target == home_root or target.is_relative_to(home_root)) and (
            name in {".env", "config.toml", "daemon.pid"}
            or name.startswith(("moonlight.db", "checkpoints.db"))
        ):
            return True
    except OSError:
        pass
    return False


def _resolve_safe_child(root: Path, rel_path: str) -> Path:
    cleaned = (rel_path or "").strip().lstrip("/")
    if not cleaned:
        return root
    candidate = Path(os.path.realpath(root / cleaned))
    if candidate != root and not candidate.is_relative_to(root):
        raise HTTPException(status_code=403, detail="Forbidden: path escapes workspace root")
    return candidate


def _git_status_map(root: Path) -> tuple[bool, dict[str, str]]:
    """Return `(is_git_repo, {rel_path: short_status})` quickly with a tight timeout."""
    is_repo = (root / ".git").exists()
    if not is_repo:
        # Handle worktrees or nested subdirectories inside a git repo
        probe = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        is_repo = probe.returncode == 0 and probe.stdout.strip() == "true"
    if not is_repo:
        return False, {}

    proc = subprocess.run(
        ["git", "status", "--porcelain=v1", "-uall"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=3,
        check=False,
    )
    if proc.returncode != 0:
        return True, {}

    status_map: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        code = line[:2]
        raw_path = line[3:].strip()
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1].strip()
        raw_path = raw_path.strip('"')
        if "?" in code:
            short = "?"
        elif "A" in code:
            short = "A"
        elif "D" in code:
            short = "D"
        else:
            short = "M"
        status_map[raw_path] = short
    return True, status_map


def _should_skip_name(name: str, is_dir: bool, *, show_hidden: bool) -> bool:
    if name in {".", ".."}:
        return True
    if not show_hidden:
        if name in _DEFAULT_IGNORED_DIRS:
            return True
        if is_dir and (name.startswith(".venv") or name.endswith(".egg-info")):
            return True
        if name.startswith(".") and name not in {".gitignore", ".editorconfig", ".env.example"}:
            return True
    return False


def _dir_has_status(rel_dir: str, git_map: dict[str, str]) -> str | None:
    prefix = f"{rel_dir}/"
    for p, st in git_map.items():
        if p.startswith(prefix):
            return st
    return None


def _build_entry(
    root: Path,
    entry_path: Path,
    *,
    is_dir: bool,
    git_map: dict[str, str],
) -> dict[str, Any]:
    rel = entry_path.relative_to(root).as_posix()
    ext = entry_path.suffix.lower() if not is_dir else ""
    size = 0
    if not is_dir:
        try:
            size = entry_path.stat().st_size
        except OSError:
            size = 0
    git_status = _dir_has_status(rel, git_map) if is_dir else git_map.get(rel)
    return {
        "name": entry_path.name,
        "rel_path": rel,
        "is_dir": is_dir,
        "size": size,
        "ext": ext,
        "is_binary_hint": (not is_dir) and (ext in _BINARY_HINT_EXTS),
        "git_status": git_status,
    }


def _discover_bookmarks() -> list[dict[str, str]]:
    home = Path.home()
    candidates = [
        ("Home", home),
        ("Desktop", home / "Desktop"),
        ("Downloads", home / "Downloads"),
        ("Documents", home / "Documents"),
        ("Git Projects", home / "Downloads" / "Git"),
        ("Obsidian Vault", home / "Downloads" / "knowledge" / "knowledge"),
    ]
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for label, p in candidates:
        try:
            resolved = Path(os.path.realpath(p))
            if resolved.is_dir() and str(resolved) not in seen:
                seen.add(str(resolved))
                out.append({"label": label, "path": str(resolved)})
        except OSError:
            continue
    return out


@router.post("/api/v1/workspace/pick")
async def pick_workspace_folder(req: PickFolderReq | None = None) -> dict[str, Any]:
    """Open the native macOS folder chooser dialog (fallback for browser sessions)."""
    if sys.platform != "darwin":
        return {
            "ok": False,
            "cancelled": False,
            "error": "Native folder picker is only supported on macOS; use the folder browser instead.",
        }

    default_clause = ""
    if req and req.initial_path:
        cand = Path(os.path.expanduser(req.initial_path))
        if cand.is_dir():
            escaped = str(cand).replace("\\", "\\\\").replace('"', '\\"')
            default_clause = f' default location (POSIX file "{escaped}")'

    script = (
        'try\n'
        f'  set chosenFolder to choose folder with prompt "Select Project Workspace"{default_clause}\n'
        '  return POSIX path of chosenFolder\n'
        'on error number -128\n'
        '  return "__CANCELLED__"\n'
        'end try\n'
    )

    try:
        proc = await asyncio.create_subprocess_exec(
            "osascript",
            "-e",
            script,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=180)
    except TimeoutError:
        return {"ok": False, "cancelled": True, "error": "Folder selection timed out"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "cancelled": False, "error": str(exc)}

    out = stdout_b.decode("utf-8", errors="replace").strip()
    err = stderr_b.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        return {"ok": False, "cancelled": False, "error": err or "Folder picker failed"}
    if not out or out == "__CANCELLED__":
        return {"ok": False, "cancelled": True}

    resolved = str(Path(os.path.realpath(out)))
    return {"ok": True, "cancelled": False, "path": resolved}


@router.get("/api/v1/workspace/browse")
async def browse_directories(
    path: str | None = Query(default=None),
    show_hidden: bool = Query(default=False),
) -> dict[str, Any]:
    """List subdirectories at `path` for the in-app Folder Browser modal."""
    target = Path(os.path.realpath(os.path.expanduser(path.strip()))) if path and path.strip() else Path(
        os.path.realpath(Path.home())
    )
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"Directory not found: {target}")
    if not target.is_dir():
        target = target.parent

    parent = str(target.parent) if target.parent != target else None
    directories: list[dict[str, Any]] = []
    try:
        with os.scandir(target) as it:
            items = list(it)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=f"Permission denied: {target}") from exc

    items.sort(key=lambda e: e.name.lower())
    for entry in items:
        try:
            if not entry.is_dir(follow_symlinks=True):
                continue
        except OSError:
            continue
        if not show_hidden and entry.name.startswith("."):
            continue
        entry_path = Path(entry.path)
        is_git = (entry_path / ".git").exists()
        directories.append(
            {
                "name": entry.name,
                "path": str(entry_path),
                "is_git_repo": is_git,
            }
        )
        if len(directories) >= 300:
            break

    return {
        "path": str(target),
        "name": target.name or "/",
        "parent": parent,
        "is_git_repo": (target / ".git").exists(),
        "bookmarks": _discover_bookmarks(),
        "directories": directories,
    }


@router.get("/api/v1/workspace/tree")
async def get_workspace_tree(
    cwd: str = Query(...),
    rel_path: str = Query(default=""),
    show_hidden: bool = Query(default=False),
    query: str = Query(default=""),
) -> dict[str, Any]:
    """Return a lazy directory listing (or filtered recursive search) inside a project workspace."""
    root = _resolve_workspace_root(cwd)
    is_git_repo, git_map = await asyncio.to_thread(_git_status_map, root)

    q = query.strip().lower()
    if q:
        matches: list[dict[str, Any]] = []
        visited = 0

        def _search() -> list[dict[str, Any]]:
            nonlocal visited
            stack: list[Path] = [root]
            found: list[dict[str, Any]] = []
            while stack and len(found) < _MAX_SEARCH_MATCHES and visited < _MAX_SEARCH_VISITED:
                cur = stack.pop()
                try:
                    with os.scandir(cur) as it:
                        children = sorted(it, key=lambda e: e.name.lower())
                except OSError:
                    continue
                for child in children:
                    visited += 1
                    if visited >= _MAX_SEARCH_VISITED:
                        break
                    try:
                        is_dir = child.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    if _should_skip_name(child.name, is_dir, show_hidden=show_hidden):
                        continue
                    child_path = Path(child.path)
                    try:
                        rel = child_path.relative_to(root).as_posix()
                    except ValueError:
                        continue
                    if q in child.name.lower() or q in rel.lower():
                        found.append(
                            _build_entry(root, child_path, is_dir=is_dir, git_map=git_map)
                        )
                        if len(found) >= _MAX_SEARCH_MATCHES:
                            break
                    if is_dir:
                        stack.append(child_path)
            found.sort(key=lambda item: (0 if item["is_dir"] else 1, item["rel_path"].lower()))
            return found

        matches = await asyncio.to_thread(_search)
        return {
            "cwd": str(root),
            "rel_path": "",
            "is_git_repo": is_git_repo,
            "query": query.strip(),
            "entries": matches,
            "truncated": len(matches) >= _MAX_SEARCH_MATCHES or visited >= _MAX_SEARCH_VISITED,
        }

    target = _resolve_safe_child(root, rel_path)
    if not target.exists() or not target.is_dir():
        raise HTTPException(status_code=404, detail=f"Directory not found: {rel_path}")

    entries: list[dict[str, Any]] = []
    truncated = False
    try:
        with os.scandir(target) as it:
            raw_children = list(it)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=f"Permission denied: {target}") from exc

    # Sort directories first, then case-insensitive name
    def _sort_key(e: os.DirEntry[str]) -> tuple[int, str]:
        try:
            is_d = e.is_dir(follow_symlinks=False)
        except OSError:
            is_d = False
        return (0 if is_d else 1, e.name.lower())

    raw_children.sort(key=_sort_key)

    for child in raw_children:
        try:
            is_dir = child.is_dir(follow_symlinks=False)
        except OSError:
            continue
        if _should_skip_name(child.name, is_dir, show_hidden=show_hidden):
            continue
        entries.append(_build_entry(root, Path(child.path), is_dir=is_dir, git_map=git_map))
        if len(entries) >= _MAX_TREE_ENTRIES:
            truncated = True
            break

    return {
        "cwd": str(root),
        "rel_path": target.relative_to(root).as_posix() if target != root else "",
        "is_git_repo": is_git_repo,
        "query": "",
        "entries": entries,
        "truncated": truncated,
    }


@router.get("/api/v1/workspace/file")
async def preview_workspace_file(
    cwd: str = Query(...),
    rel_path: str = Query(...),
    max_bytes: int = Query(default=_MAX_PREVIEW_BYTES, ge=1024, le=2 * 1024 * 1024),
) -> dict[str, Any]:
    """Return safe structured preview content for a file inside a project workspace."""
    root = _resolve_workspace_root(cwd)
    target = _resolve_safe_child(root, rel_path)
    if _is_sensitive_workspace_file(target):
        raise HTTPException(
            status_code=403,
            detail="Sensitive files (.env or internal database files) are hidden for security.",
        )
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"File not found: {rel_path}")
    if not target.is_file():
        raise HTTPException(status_code=400, detail=f"Not a regular file: {rel_path}")

    rel = target.relative_to(root).as_posix()
    ext = target.suffix.lower()
    mime_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    size_bytes = target.stat().st_size
    raw_url = f"/api/v1/workspace/raw?cwd={quote(str(root), safe='')}&rel_path={quote(rel, safe='')}"

    if ext in _IMAGE_EXTS:
        svg_text: str | None = None
        if ext == ".svg" and size_bytes <= max_bytes:
            svg_text = target.read_text(encoding="utf-8", errors="replace")
        return {
            "cwd": str(root),
            "rel_path": rel,
            "name": target.name,
            "kind": "image",
            "language": "xml" if ext == ".svg" else "",
            "mime_type": mime_type,
            "size_bytes": size_bytes,
            "line_count": len(svg_text.splitlines()) if svg_text is not None else 0,
            "truncated": False,
            "content": svg_text,
            "preview_url": raw_url,
        }

    if ext in _AUDIO_EXTS:
        return {
            "cwd": str(root),
            "rel_path": rel,
            "name": target.name,
            "kind": "audio",
            "language": "",
            "mime_type": mime_type,
            "size_bytes": size_bytes,
            "line_count": 0,
            "truncated": False,
            "content": None,
            "preview_url": raw_url,
        }

    if ext in _VIDEO_EXTS:
        return {
            "cwd": str(root),
            "rel_path": rel,
            "name": target.name,
            "kind": "video",
            "language": "",
            "mime_type": mime_type,
            "size_bytes": size_bytes,
            "line_count": 0,
            "truncated": False,
            "content": None,
            "preview_url": raw_url,
        }

    if ext == ".pdf":
        return {
            "cwd": str(root),
            "rel_path": rel,
            "name": target.name,
            "kind": "pdf",
            "language": "",
            "mime_type": "application/pdf",
            "size_bytes": size_bytes,
            "line_count": 0,
            "truncated": False,
            "content": None,
            "preview_url": raw_url,
        }

    # Read up to max_bytes + 1 to detect truncation and binary data
    with target.open("rb") as fh:
        raw = fh.read(max_bytes + 1)

    truncated = len(raw) > max_bytes
    sample = raw[:max_bytes]
    if b"\x00" in sample[:8192] or ext in _BINARY_HINT_EXTS:
        return {
            "cwd": str(root),
            "rel_path": rel,
            "name": target.name,
            "kind": "binary",
            "language": "",
            "mime_type": mime_type,
            "size_bytes": size_bytes,
            "line_count": 0,
            "truncated": False,
            "content": None,
            "preview_url": None,
        }

    text = sample.decode("utf-8", errors="replace")
    lang = _LANG_BY_EXT.get(ext, "")
    if not lang and target.name.lower() == "dockerfile":
        lang = "dockerfile"
    elif not lang and target.name.lower() == "makefile":
        lang = "makefile"

    kind = "markdown" if ext in {".md", ".markdown", ".mdx"} else ("code" if lang else "text")
    return {
        "cwd": str(root),
        "rel_path": rel,
        "name": target.name,
        "kind": kind,
        "language": lang,
        "mime_type": mime_type,
        "size_bytes": size_bytes,
        "line_count": len(text.splitlines()),
        "truncated": truncated,
        "content": text,
        "preview_url": None,
    }


@router.get("/api/v1/workspace/raw")
async def get_workspace_raw_file(
    cwd: str = Query(...),
    rel_path: str = Query(...),
) -> FileResponse:
    """Serve safe previewable binary media/PDF files inside a workspace."""
    root = _resolve_workspace_root(cwd)
    target = _resolve_safe_child(root, rel_path)
    if _is_sensitive_workspace_file(target):
        raise HTTPException(status_code=403, detail="Forbidden: sensitive file access denied")
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"File not found: {rel_path}")
    if target.suffix.lower() not in _RAW_PREVIEW_EXTS:
        raise HTTPException(
            status_code=403,
            detail="Forbidden: only image, audio, video, or PDF files can be served raw",
        )
    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(path=str(target), media_type=media_type, filename=target.name)
