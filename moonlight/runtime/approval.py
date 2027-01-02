"""Deterministic 3-mode Approval FSM for Moonlight runtime engines."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

ModeName = Literal["plan", "accept-edits", "auto"]
DecisionAction = Literal["allow", "require_approval", "deny"]
ActionCategory = Literal[
    "read",
    "write_workspace",
    "write_outside_cwd",
    "local_service",
    "shell_readonly",
    "shell",
    "dispatch",
    "network",
]

READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "list_dir",
        "ls",
        "glob",
        "grep",
        "search_files",
        "memory_search",
        "kb_locate",
        "kb_search",
        "kb_read_section",
        "list_local_clis",
        "get_task_status",
        "load_skill",
        "update_plan",
        "write_todos",
        "web_search",
    }
)

WORKSPACE_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "write_file",
        "edit_file",
        "delete",
    }
)

LOCAL_SERVICE_TOOLS: frozenset[str] = frozenset(
    {
        "local_stt",
        "local_tts",
        "local_image_gen",
        "local_embed",
        "local_forecast",
        "service_start",
        "service_stop",
        "service_preload",
        "service_unload",
        "open_studio",
    }
)

KB_MEMORY_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "memory_save",
        "memory_update",
        "memory_delete",
        "kb_write_note",
        "kb_append_daily",
        "evolution_reflect",
        "evolution_propose_skill_patch",
    }
)

SHELL_TOOLS: frozenset[str] = frozenset({"run_shell", "execute"})

DISPATCH_TOOLS: frozenset[str] = frozenset({"dispatch_cli_task", "cancel_task"})

SUBAGENT_TOOLS: frozenset[str] = frozenset({"spawn_subagent", "task"})

READONLY_SHELL_SINGLE_PREFIXES: frozenset[str] = frozenset(
    {
        "ls",
        "pwd",
        "cat",
        "head",
        "tail",
        "pytest",
        "which",
        "echo",
    }
)

READONLY_GIT_SUBCOMMANDS: frozenset[str] = frozenset({"status", "diff", "log"})

_GIT_WRITE_FLAGS: frozenset[str] = frozenset({"--output", "-o", "--ext-diff"})

_FORK_BOMB_PATTERN = re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")

_SUBSHELL_DOLLAR_RE = re.compile(r"\$\(([^()]*)\)")
_BACKTICK_RE = re.compile(r"`([^`]*)`")


def _extract_subshell_snippets(command: str) -> list[str]:
    """Collect the top-level command plus any nested $(...) or `...` subshell bodies."""
    snippets = [command]
    queue = [command]
    while queue:
        cur = queue.pop(0)
        for match in _SUBSHELL_DOLLAR_RE.finditer(cur):
            inner = match.group(1).strip()
            if inner:
                snippets.append(inner)
                queue.append(inner)
        for match in _BACKTICK_RE.finditer(cur):
            inner = match.group(1).strip()
            if inner:
                snippets.append(inner)
                queue.append(inner)
    return snippets


def _split_unquoted_segments(command: str) -> list[str]:
    """Split a shell string on &&, ||, ;, |, & outside quotes (best-effort)."""
    segments: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if ch == "\\" and not in_single and i + 1 < n:
            current.append(ch)
            current.append(command[i + 1])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            current.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            current.append(ch)
            i += 1
            continue
        if not in_single and not in_double:
            if command[i : i + 2] in ("&&", "||"):
                seg = "".join(current).strip()
                if seg:
                    segments.append(seg)
                current = []
                i += 2
                continue
            if ch in (";", "|", "&"):
                seg = "".join(current).strip()
                if seg:
                    segments.append(seg)
                current = []
                i += 1
                continue
        current.append(ch)
        i += 1
    tail = "".join(current).strip()
    if tail:
        segments.append(tail)
    return segments


def _has_unquoted_shell_metacharacters(command: str) -> bool:
    """Return True if command contains unquoted chaining/redirection or subshell syntax."""
    if "\n" in command or "\r" in command:
        return True
    in_single = False
    in_double = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if ch == "\\" and not in_single and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if not in_single and (ch == "`" or command[i : i + 2] == "$("):
            return True
        if not in_single and not in_double and ch in (";", "|", "&", ">", "<"):
            return True
        i += 1
    return in_single or in_double


def _tokenize_lenient(segment: str) -> list[str]:
    try:
        tokens = shlex.split(segment)
    except ValueError:
        tokens = segment.split()
    return [tok.strip("\"'") for tok in tokens if tok.strip("\"'")]


def _check_segment_dangerous(tokens: list[str]) -> tuple[bool, str]:
    if not tokens:
        return False, ""
    idx = 0
    while idx < len(tokens) and os.path.basename(tokens[idx]) in ("sudo", "env", "command"):
        idx += 1
    if idx >= len(tokens):
        return False, ""

    head = os.path.basename(tokens[idx])
    rest = tokens[idx + 1 :]

    if head == "rm":
        has_rf = False
        has_root = False
        for arg in rest:
            if arg == "--":
                continue
            if arg.startswith("--"):
                if arg in ("--recursive", "--force", "--no-preserve-root"):
                    has_rf = True
                continue
            if arg.startswith("-") and len(arg) > 1:
                flags = arg[1:].lower()
                if "r" in flags or "f" in flags:
                    has_rf = True
                continue
            norm_target = re.sub(r"/+", "/", arg)
            if norm_target in ("/", "/*"):
                has_root = True
        if has_rf and has_root:
            return True, "Blocked dangerous shell command (destructive root deletion)"

    if head == "mkfs" or head.startswith("mkfs."):
        return True, "Blocked dangerous shell command (filesystem format mkfs)"

    if head == "dd" and any(arg.startswith("if=") for arg in rest):
        return True, "Blocked dangerous shell command (raw block device write dd if=)"

    if head in ("shutdown", "reboot"):
        return True, f"Blocked dangerous shell command (system {head})"

    if head == "git" and rest and rest[0] == "push":
        for arg in rest[1:]:
            if arg in ("--force", "-f") or (
                arg.startswith("-") and not arg.startswith("--") and "f" in arg[1:]
            ):
                return True, "Blocked dangerous shell command (force git push)"

    if head == "git" and rest and rest[0] == "reset" and "--hard" in rest[1:]:
        return True, "Blocked dangerous shell command (destructive git reset --hard)"

    return False, ""


def extract_shell_command_prefix(command: str) -> str:
    """Return normalized executable prefix (e.g. 'touch', 'npm', 'python') for scoped allowlisting."""
    stripped = command.strip()
    if not stripped:
        return ""
    tokens = _tokenize_lenient(stripped)
    idx = 0
    while idx < len(tokens) and os.path.basename(tokens[idx]) in ("sudo", "env", "command"):
        idx += 1
    if idx >= len(tokens):
        return ""
    return os.path.basename(tokens[idx]).lower()


_PIPE_TO_SHELL_RE = re.compile(
    r"\b(?:curl|wget)\b[^|]*\|\s*(?:sudo\s+)?(?:ba|z|da|k|c)?sh\b",
    re.IGNORECASE,
)


def is_dangerous_shell_command(command: str) -> tuple[bool, str]:
    """Return (True, reason) if command matches the hard dangerous blacklist."""
    normalized = " ".join(command.strip().split())
    if not normalized:
        return False, ""
    if _FORK_BOMB_PATTERN.search(normalized):
        return True, "Blocked dangerous shell command (fork bomb)"
    if _PIPE_TO_SHELL_RE.search(normalized):
        return True, "Blocked dangerous shell command (piping remote script to shell)"

    for snippet in _extract_subshell_snippets(normalized):
        for seg in _split_unquoted_segments(snippet):
            tokens = _tokenize_lenient(seg)
            dangerous, reason = _check_segment_dangerous(tokens)
            if dangerous:
                return True, reason

    return False, ""


def is_readonly_shell_command(command: str) -> bool:
    """Return True iff `command` is a single read-only allowlisted command without chaining/redirects."""
    stripped = command.strip()
    if not stripped:
        return False
    dangerous, _ = is_dangerous_shell_command(stripped)
    if dangerous:
        return False
    if _has_unquoted_shell_metacharacters(stripped):
        return False

    try:
        tokens = shlex.split(stripped)
    except ValueError:
        return False
    if not tokens:
        return False

    head = os.path.basename(tokens[0])
    if head == "git":
        if len(tokens) < 2 or tokens[1] not in READONLY_GIT_SUBCOMMANDS:
            return False
        for flag in tokens[2:]:
            if flag in _GIT_WRITE_FLAGS or flag.startswith("--output=") or (
                flag.startswith("-o") and not flag.startswith("--")
            ):
                return False
        return True

    return head in READONLY_SHELL_SINGLE_PREFIXES


def _is_path_within_cwd(path_arg: str, cwd: Path | str) -> bool:
    try:
        base = Path(cwd).expanduser().resolve()
        raw = Path(path_arg).expanduser()
        target = (raw if raw.is_absolute() else base / raw).resolve()
        return target == base or target.is_relative_to(base)
    except OSError:
        return False


def _extract_shell_command(args: dict[str, Any]) -> str:
    for key in ("command", "cmd", "script"):
        val = args.get(key)
        if isinstance(val, str):
            return val
    return ""


def _extract_target_path(args: dict[str, Any]) -> str:
    for key in ("path", "file_path", "target_path"):
        val = args.get(key)
        if isinstance(val, str):
            return val
    return ""


def _is_readonly_dispatch_call(args: dict[str, Any]) -> bool:
    """Return True only when dispatch_cli_task targets a known read-only CLI query."""
    cli_name = str(args.get("cli_name") or "").strip().lower()
    if cli_name == "obsidian-cli":
        cli_name = "obsidian"

    prompt_raw = args.get("prompt_or_args")
    if prompt_raw is None:
        prompt_raw = args.get("prompt", "")
    if isinstance(prompt_raw, list):
        tokens = [str(item).strip().lower() for item in prompt_raw if str(item).strip()]
    else:
        try:
            tokens = [t.lower() for t in shlex.split(str(prompt_raw))]
        except ValueError:
            tokens = [t.lower() for t in str(prompt_raw).split()]

    if not tokens:
        return False

    first = tokens[0]
    if cli_name == "obsidian":
        return first in {
            "search",
            "read",
            "list",
            "files",
            "folders",
            "tags",
            "backlinks",
            "links",
            "outline",
            "vaults",
            "version",
            "--version",
            "help",
        }
    if cli_name == "media-cli":
        return first in {"capabilities", "doctor", "list", "models", "status", "--version", "--help"}
    return False


class ApprovalFSM:
    """Stateless deterministic classifier + helper utilities for tool approvals."""

    @staticmethod
    def action_category_for_tool(
        tool_name: str,
        args: dict[str, Any] | None = None,
        cwd: Path | str = ".",
    ) -> ActionCategory:
        parsed_args = args or {}
        if tool_name in READ_ONLY_TOOLS or tool_name in SUBAGENT_TOOLS:
            return "read"
        if tool_name in WORKSPACE_WRITE_TOOLS:
            target = _extract_target_path(parsed_args)
            if target and not _is_path_within_cwd(target, cwd):
                return "write_outside_cwd"
            return "write_workspace"
        if tool_name in LOCAL_SERVICE_TOOLS or tool_name in KB_MEMORY_WRITE_TOOLS:
            return "local_service"
        if tool_name in SHELL_TOOLS:
            cmd = _extract_shell_command(parsed_args)
            return "shell_readonly" if is_readonly_shell_command(cmd) else "shell"
        if tool_name in DISPATCH_TOOLS:
            return "dispatch"
        return "shell"

    @staticmethod
    def format_command_preview(tool_name: str, args: dict[str, Any] | None = None) -> str:
        parsed = args or {}
        if tool_name in SHELL_TOOLS:
            return _extract_shell_command(parsed) or f"{tool_name}()"
        if tool_name == "dispatch_cli_task":
            cli_name = parsed.get("cli_name", "")
            prompt = parsed.get("prompt_or_args") or parsed.get("prompt") or ""
            return f"dispatch {cli_name}: {prompt}".strip()
        if tool_name in WORKSPACE_WRITE_TOOLS:
            target = _extract_target_path(parsed)
            return f"{tool_name}({target})"
        preview_args = ", ".join(f"{k}={v!r}" for k, v in list(parsed.items())[:4])
        return f"{tool_name}({preview_args})"

    @classmethod
    def classify_tool_call(
        cls,
        mode: ModeName | str,
        tool_name: str,
        args: dict[str, Any] | None = None,
        cwd: Path | str = ".",
        session_allowlist: Iterable[str] = (),
        explicit_cli_readonly: bool = False,
    ) -> DecisionAction:
        """Classify a proposed tool call into 'allow', 'require_approval', or 'deny'."""
        parsed_args = args or {}
        allowset = set(session_allowlist)

        # 1. Read-only tools & subagent delegation are allowed in all modes
        if tool_name in READ_ONLY_TOOLS or tool_name in SUBAGENT_TOOLS:
            return "allow"

        # 2. Shell commands (run_shell / execute): blacklist applies in ALL modes
        if tool_name in SHELL_TOOLS:
            cmd = _extract_shell_command(parsed_args)
            dangerous, _ = is_dangerous_shell_command(cmd)
            if dangerous:
                return "deny"
            if mode == "auto":
                return "allow"
            if is_readonly_shell_command(cmd):
                return "allow"
            if mode == "plan":
                return "deny"
            # mode == "accept-edits": support scoped command-prefix allowlist (and legacy "shell")
            prefix = extract_shell_command_prefix(cmd)
            if (
                (prefix and f"shell_prefix:{prefix}" in allowset)
                or "shell" in allowset
                or tool_name in allowset
            ):
                return "allow"
            return "require_approval"

        # 3. Plan mode blocks all non-readonly mutations/services/dispatch
        if mode == "plan":
            return "deny"

        # 4. Workspace file writes/edits
        if tool_name in WORKSPACE_WRITE_TOOLS:
            target = _extract_target_path(parsed_args)
            if target and not _is_path_within_cwd(target, cwd):
                if mode == "auto":
                    return "allow"
                if "write_outside_cwd" in allowset or tool_name in allowset:
                    return "allow"
                return "require_approval"
            return "allow"

        # 5. Local offline inference & service lifecycle + KB/Memory tools
        if tool_name in LOCAL_SERVICE_TOOLS or tool_name in KB_MEMORY_WRITE_TOOLS:
            return "allow"

        # 6. External CLI dispatch (strictly per-CLI scoped allowlist; never blanket bypass)
        if tool_name in DISPATCH_TOOLS:
            if mode == "auto":
                return "allow"
            if tool_name == "cancel_task":
                return "allow" if "cancel_task" in allowset else "require_approval"
            if explicit_cli_readonly and _is_readonly_dispatch_call(parsed_args):
                return "allow"
            cli_name = str(parsed_args.get("cli_name", "")).strip()
            if cli_name and f"dispatch:{cli_name}" in allowset:
                return "allow"
            return "require_approval"

        # 7. Unknown/custom mutating tool defaults to accept-edits approval
        if mode == "auto":
            return "allow"
        if tool_name in allowset:
            return "allow"
        return "require_approval"
