"""Workspace, shell, planning, and subagent tools for Moonlight."""

from __future__ import annotations

import asyncio
import difflib
import fnmatch
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from moonlight.tools.registry import ToolSpec

MAX_OUTPUT_CHARS = 24_000
_IGNORED_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache"})

SubagentRunner = Callable[[str, str, str], Awaitable[str]]
_BACKGROUND_PROCESSES: dict[str, asyncio.subprocess.Process] = {}


async def cleanup_background_processes() -> int:
    """Terminate any lingering background shell processes started via run_shell(background=True)."""
    terminated = 0
    for bg_id, proc in list(_BACKGROUND_PROCESSES.items()):
        _BACKGROUND_PROCESSES.pop(bg_id, None)
        if proc.returncode is None:
            try:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                terminated += 1
            except ProcessLookupError:
                pass
    return terminated


def _resolve_path(path: str, cwd: str | Path = ".") -> Path:
    base = Path(cwd).expanduser().resolve()
    raw = Path(path).expanduser()
    return (raw if raw.is_absolute() else base / raw).resolve()


def _truncate_output(text: str, max_chars: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    head = text[: max_chars // 2]
    tail = text[-(max_chars // 2) :]
    omitted = len(text) - len(head) - len(tail)
    return f"{head}\n... [{omitted} chars truncated] ...\n{tail}"


def _unified_diff(old_text: str, new_text: str, display_path: str) -> str:
    old_lines = old_text.splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    diff = "".join(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{display_path}",
            tofile=f"b/{display_path}",
        )
    )
    return diff or "(no changes)"


class ReadFileArgs(BaseModel):
    path: str = Field(description="Path to the file to read (relative to cwd or absolute)")
    offset: int = Field(default=1, ge=1, description="1-indexed starting line number")
    limit: int = Field(default=300, ge=1, le=2000, description="Maximum number of lines to read")


def read_file(path: str, offset: int = 1, limit: int = 300, cwd: str = ".") -> str:
    """Read a text file with 1-indexed line numbers."""
    target = _resolve_path(path, cwd)
    if not target.exists():
        return f"Error: file not found: {target}"
    if target.is_dir():
        return f"Error: path is a directory: {target}"
    try:
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return f"Error reading {target}: {exc}"

    start_idx = max(0, offset - 1)
    end_idx = start_idx + limit
    sliced = lines[start_idx:end_idx]
    numbered = [f"{idx}: {line}" for idx, line in enumerate(sliced, start=start_idx + 1)]
    header = f"# {target} (lines {start_idx + 1}-{start_idx + len(sliced)} of {len(lines)})"
    return _truncate_output("\n".join([header, *numbered]))


class WriteFileArgs(BaseModel):
    path: str = Field(description="Target file path")
    content: str = Field(description="Full file content to write")


def write_file(path: str, content: str, cwd: str = ".") -> str:
    """Write content to a file (creating parent directories) and return a unified diff."""
    target = _resolve_path(path, cwd)
    old_content = ""
    if target.is_file():
        old_content = target.read_text(encoding="utf-8", errors="replace")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    diff = _unified_diff(old_content, content, path)
    return f"Wrote {target} ({len(content)} bytes)\n{diff}"


class EditFileArgs(BaseModel):
    path: str = Field(description="File path to edit")
    old_string: str = Field(description="Exact text to replace")
    new_string: str = Field(description="Replacement text")
    replace_all: bool = Field(default=False, description="Replace all occurrences instead of requiring unique match")


def edit_file(
    path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
    cwd: str = ".",
) -> str:
    """Perform exact search-and-replace edit and return a unified diff."""
    target = _resolve_path(path, cwd)
    if not target.is_file():
        return f"Error: file not found: {target}"
    original = target.read_text(encoding="utf-8", errors="replace")
    count = original.count(old_string)
    if count == 0:
        return f"Error: old_string not found in {target}"
    if count > 1 and not replace_all:
        return (
            f"Error: old_string matched {count} times in {target}; "
            "provide more context or set replace_all=True."
        )
    updated = (
        original.replace(old_string, new_string)
        if replace_all
        else original.replace(old_string, new_string, 1)
    )
    target.write_text(updated, encoding="utf-8")
    diff = _unified_diff(original, updated, path)
    return f"Edited {target}\n{diff}"


class ListDirArgs(BaseModel):
    path: str = Field(default=".", description="Directory path to list")
    depth: int = Field(default=2, ge=1, le=5, description="Traversal depth")


def list_dir(path: str = ".", depth: int = 2, cwd: str = ".") -> str:
    """List directory contents up to `depth` levels."""
    target = _resolve_path(path, cwd)
    if not target.exists():
        return f"Error: path not found: {target}"
    if not target.is_dir():
        return f"Error: not a directory: {target}"

    entries: list[str] = [f"{target}/"]

    def _walk(current: Path, current_depth: int, prefix: str) -> None:
        if current_depth > depth:
            return
        try:
            children = sorted(
                current.iterdir(),
                key=lambda p: (not p.is_dir(), p.name.lower()),
            )
        except OSError as exc:
            entries.append(f"{prefix}[error: {exc}]")
            return
        for child in children:
            if child.name in _IGNORED_DIRS:
                continue
            if child.is_dir():
                entries.append(f"{prefix}{child.name}/")
                if current_depth < depth:
                    _walk(child, current_depth + 1, prefix + "  ")
            else:
                try:
                    size = child.stat().st_size
                except OSError:
                    size = 0
                entries.append(f"{prefix}{child.name} ({size} B)")

    _walk(target, 1, "  ")
    return _truncate_output("\n".join(entries))


class SearchFilesArgs(BaseModel):
    pattern: str = Field(description="Regex or literal search pattern")
    path: str = Field(default=".", description="Directory or file to search")
    glob: str | None = Field(default=None, description="Optional filename glob filter, e.g. '*.py'")
    max_results: int = Field(default=100, ge=1, le=500)


def _search_files_python(
    pattern: str,
    target: Path,
    glob: str | None,
    max_results: int,
) -> list[str]:
    try:
        regex = re.compile(pattern)
    except re.error:
        regex = re.compile(re.escape(pattern))

    matches: list[str] = []
    if target.is_file():
        files_iter: list[Path] = [target]
    else:
        files_iter = []
        for root, dirs, files in os.walk(target):
            dirs[:] = [d for d in sorted(dirs) if d not in _IGNORED_DIRS]
            for fname in sorted(files):
                if glob and not fnmatch.fnmatch(fname, glob):
                    continue
                files_iter.append(Path(root) / fname)

    for fpath in files_iter:
        if len(matches) >= max_results:
            break
        try:
            text = fpath.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = str(fpath.relative_to(target)) if target.is_dir() else fpath.name
        for lineno, line in enumerate(text.splitlines(), start=1):
            if regex.search(line):
                matches.append(f"{rel}:{lineno}: {line.rstrip()}")
                if len(matches) >= max_results:
                    break
    return matches


def search_files(
    pattern: str,
    path: str = ".",
    glob: str | None = None,
    max_results: int = 100,
    cwd: str = ".",
) -> str:
    """Search file contents using ripgrep if installed, falling back to pure Python."""
    target = _resolve_path(path, cwd)
    if not target.exists():
        return f"Error: path not found: {target}"

    rg_bin = shutil.which("rg")
    if rg_bin:
        cmd = [rg_bin, "--line-number", "--no-heading", "--color", "never", "-m", str(max_results)]
        if glob:
            cmd.extend(["--glob", glob])
        cmd.extend([pattern, str(target)])
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode in (0, 1):
                lines = [ln for ln in proc.stdout.splitlines() if ln][:max_results]
                return _truncate_output("\n".join(lines)) if lines else "No matches found."
        except (OSError, subprocess.SubprocessError):
            pass

    matches = _search_files_python(pattern, target, glob, max_results)
    return _truncate_output("\n".join(matches)) if matches else "No matches found."


class RunShellArgs(BaseModel):
    command: str = Field(description="Shell command to execute in workspace cwd")
    timeout: int = Field(default=120, ge=1, le=600, description="Timeout in seconds")
    background: bool = Field(default=False, description="Run command in background and return handle")


async def run_shell(
    command: str,
    timeout: int = 120,
    background: bool = False,
    cwd: str = ".",
) -> str:
    """Execute a shell command in `cwd` with timeout, truncation, and optional background mode."""
    workdir = Path(cwd).expanduser().resolve()
    if background:
        bg_id = f"bg_{uuid.uuid4().hex[:8]}"
        proc = await asyncio.create_subprocess_exec(
            "/bin/zsh",
            "-lc",
            command,
            cwd=str(workdir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        _BACKGROUND_PROCESSES[bg_id] = proc
        return f"Started background shell job {bg_id} (pid={proc.pid})"

    proc = await asyncio.create_subprocess_exec(
        "/bin/zsh",
        "-lc",
        command,
        cwd=str(workdir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return f"Error: command timed out after {timeout}s: {command}"

    stdout = stdout_b.decode("utf-8", errors="replace")
    stderr = stderr_b.decode("utf-8", errors="replace")
    parts = [f"exit_code={proc.returncode}"]
    if stdout:
        parts.append(f"stdout:\n{stdout.rstrip()}")
    if stderr:
        parts.append(f"stderr:\n{stderr.rstrip()}")
    return _truncate_output("\n".join(parts))


class PlanStep(BaseModel):
    step: str
    status: str = Field(default="pending", description="pending | in_progress | completed")


class UpdatePlanArgs(BaseModel):
    steps: list[PlanStep] = Field(description="Ordered list of structured plan steps")
    explanation: str = Field(default="", description="Optional progress summary")


def update_plan(steps: list[dict[str, Any] | PlanStep], explanation: str = "") -> str:
    """Update structured multi-step execution plan."""
    lines: list[str] = []
    if explanation:
        lines.append(explanation)
    for idx, item in enumerate(steps, start=1):
        if isinstance(item, PlanStep):
            step_text, status = item.step, item.status
        else:
            step_text = str(item.get("step", ""))
            status = str(item.get("status", "pending"))
        marker = {"completed": "[x]", "in_progress": "[~]", "pending": "[ ]"}.get(status, "[ ]")
        lines.append(f"{idx}. {marker} {step_text} ({status})")
    return "\n".join(lines) if lines else "Plan updated (0 steps)."


class SpawnSubagentArgs(BaseModel):
    role: str = Field(description="Subagent role or specialization")
    prompt: str = Field(description="Task prompt for the subagent")


def build_workspace_tools(
    subagent_runner: SubagentRunner | None = None,
) -> list[ToolSpec]:
    """Build workspace, shell, planning, and subagent ToolSpecs."""

    async def spawn_subagent(role: str, prompt: str, cwd: str = ".") -> str:
        if subagent_runner is None:
            return f"[subagent:{role}] Subagent runner unavailable in current context for task: {prompt}"
        return await subagent_runner(role, prompt, cwd)

    return [
        ToolSpec(
            name="read_file",
            description="Read a text file with 1-indexed line numbers.",
            args_schema=ReadFileArgs,
            func=read_file,
            category="workspace",
            deepagents_builtin=True,
        ),
        ToolSpec(
            name="write_file",
            description="Create or overwrite a file and return a unified diff.",
            args_schema=WriteFileArgs,
            func=write_file,
            category="workspace",
            deepagents_builtin=True,
        ),
        ToolSpec(
            name="edit_file",
            description="Apply an exact string replacement edit to a file and return a unified diff.",
            args_schema=EditFileArgs,
            func=edit_file,
            category="workspace",
            deepagents_builtin=True,
        ),
        ToolSpec(
            name="list_dir",
            description="List files and subdirectories in a directory.",
            args_schema=ListDirArgs,
            func=list_dir,
            category="workspace",
            deepagents_builtin=True,
        ),
        ToolSpec(
            name="search_files",
            description="Search files by regex or text pattern using ripgrep or Python fallback.",
            args_schema=SearchFilesArgs,
            func=search_files,
            category="workspace",
            deepagents_builtin=True,
        ),
        ToolSpec(
            name="run_shell",
            description="Run a shell command in the workspace directory.",
            args_schema=RunShellArgs,
            func=run_shell,
            category="workspace",
            deepagents_builtin=True,
        ),
        ToolSpec(
            name="update_plan",
            description="Record and update structured step-by-step execution progress.",
            args_schema=UpdatePlanArgs,
            func=update_plan,
            category="planning",
            compact_safe=True,
            deepagents_builtin=False,
        ),
        ToolSpec(
            name="spawn_subagent",
            description="Delegate a focused sub-task to an isolated Moonlight subagent.",
            args_schema=SpawnSubagentArgs,
            func=spawn_subagent,
            category="subagent",
            compact_safe=False,
            deepagents_builtin=False,
        ),
    ]
