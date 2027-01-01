"""Built-in Moonlight tools for external CLI discovery, task dispatch, status, and cancellation."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field

from moonlight.dispatch.adapters import CLIRegistry
from moonlight.dispatch.runner import TaskRunner
from moonlight.storage.db import Storage
from moonlight.tools.registry import ToolSpec


class ListLocalCLIsArgs(BaseModel):
    probe_version: bool = Field(
        default=False,
        description="Whether to run each CLI's version probe command (slower, reads live version).",
    )


class DispatchCLITaskArgs(BaseModel):
    cli_name: str = Field(
        description="Target CLI name or alias (e.g., media-cli, codex, agy, hermes, mas, obsidian)."
    )
    prompt_or_args: str | list[str] = Field(
        description="Natural language prompt or explicit CLI subcommand arguments."
    )
    cwd: str | None = Field(
        default=None,
        description="Working directory for the CLI task (defaults to current workspace cwd).",
    )
    background: bool = Field(
        default=False,
        description="Run task asynchronously in the background and return task_id immediately.",
    )
    session_id: str | None = Field(
        default=None,
        description="Optional Moonlight session ID to associate events and artifacts with.",
    )
    autonomous: bool = Field(
        default=False,
        description="Enable autonomous mode for CLIs that support it (e.g. mas auto).",
    )


class GetTaskStatusArgs(BaseModel):
    task_id: str = Field(description="ID of the dispatched task to inspect.")


class CancelTaskArgs(BaseModel):
    task_id: str = Field(description="ID of the running task to cancel gracefully.")


def _dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def list_local_clis(
    *,
    probe_version: bool = False,
    adapters: CLIRegistry | None = None,
) -> str:
    """List all registered external local CLIs, aliases, capabilities, and availability."""
    reg = adapters or CLIRegistry()
    probes = reg.probe_all(probe_version=probe_version)
    return _dumps(
        {
            "ok": True,
            "count": len(probes),
            "clis": [
                {
                    **p.to_dto(),
                    "mcp_cmd": p.mcp_cmd,
                    "error": p.error,
                }
                for p in probes
            ],
        }
    )


async def dispatch_cli_task(
    cli_name: str,
    prompt_or_args: str | list[str],
    cwd: str | None = None,
    background: bool = False,
    session_id: str | None = None,
    autonomous: bool = False,
    *,
    runner: TaskRunner | None = None,
) -> str:
    """Dispatch a task to a registered external CLI via TaskRunner."""
    if runner is None:
        return _dumps(
            {
                "ok": False,
                "error": "TaskRunner is not initialized in the current context.",
            }
        )
    try:
        task = await runner.submit(
            cli_name=cli_name,
            prompt_or_args=prompt_or_args,
            cwd=cwd,
            session_id=session_id,
            source="agent",
            background=background,
            autonomous=autonomous,
        )
    except KeyError as exc:
        return _dumps({"ok": False, "error": str(exc)})
    return _dumps(
        {
            "ok": task.status != "failed",
            "task": task.model_dump(mode="json"),
        }
    )


def get_task_status(
    task_id: str,
    *,
    runner: TaskRunner | None = None,
    storage: Storage | None = None,
) -> str:
    """Retrieve status, summary, log path, and artifacts for a dispatched task."""
    store = storage or (runner.storage if runner is not None else None)
    if store is None:
        return _dumps({"ok": False, "error": "Task storage is not available."})
    task = store.get_task(task_id)
    if task is None:
        return _dumps({"ok": False, "error": f"Task not found: {task_id}"})
    return _dumps({"ok": True, "task": task.model_dump(mode="json")})


async def cancel_task(
    task_id: str,
    *,
    runner: TaskRunner | None = None,
) -> str:
    """Gracefully cancel a running external CLI task (SIGINT -> SIGTERM -> SIGKILL)."""
    if runner is None:
        return _dumps(
            {
                "ok": False,
                "error": "TaskRunner is not initialized in the current context.",
            }
        )
    task = await runner.cancel(task_id)
    if task is None:
        return _dumps({"ok": False, "error": f"Task not found: {task_id}"})
    return _dumps({"ok": True, "task": task.model_dump(mode="json")})


def build_dispatch_tools(
    runner: TaskRunner | None = None,
    adapters: CLIRegistry | None = None,
    *,
    storage: Storage | None = None,
) -> list[ToolSpec]:
    """Build ToolSpec entries for CLI discovery, dispatch, status, and cancellation."""
    resolved_adapters = adapters or (runner.adapters if runner is not None else CLIRegistry())
    resolved_storage = storage or (runner.storage if runner is not None else None)

    def _list_local_clis(probe_version: bool = False) -> str:
        return list_local_clis(probe_version=probe_version, adapters=resolved_adapters)

    async def _dispatch_cli_task(
        cli_name: str,
        prompt_or_args: str | list[str],
        cwd: str | None = None,
        background: bool = False,
        session_id: str | None = None,
        autonomous: bool = False,
    ) -> str:
        return await dispatch_cli_task(
            cli_name=cli_name,
            prompt_or_args=prompt_or_args,
            cwd=cwd,
            background=background,
            session_id=session_id,
            autonomous=autonomous,
            runner=runner,
        )

    def _get_task_status(task_id: str) -> str:
        return get_task_status(task_id, runner=runner, storage=resolved_storage)

    async def _cancel_task(task_id: str) -> str:
        return await cancel_task(task_id, runner=runner)

    return [
        ToolSpec(
            name="list_local_clis",
            description=(
                "List registered local external CLIs (media-cli, codex, agy, hermes, mas, obsidian), "
                "their aliases, availability, and usage examples."
            ),
            args_schema=ListLocalCLIsArgs,
            func=_list_local_clis,
            category="dispatch",
            compact_safe=True,
        ),
        ToolSpec(
            name="dispatch_cli_task",
            description=(
                "Dispatch a task to a local external CLI (media-cli, codex, agy, hermes, mas, obsidian). "
                "Supports foreground or background execution with real-time progress and artifact capture."
            ),
            args_schema=DispatchCLITaskArgs,
            func=_dispatch_cli_task,
            category="dispatch",
            compact_safe=True,
        ),
        ToolSpec(
            name="get_task_status",
            description="Get current status, summary, log path, and artifacts of a dispatched CLI task.",
            args_schema=GetTaskStatusArgs,
            func=_get_task_status,
            category="dispatch",
            compact_safe=True,
        ),
        ToolSpec(
            name="cancel_task",
            description="Gracefully cancel a running external CLI task (SIGINT -> SIGTERM -> SIGKILL).",
            args_schema=CancelTaskArgs,
            func=_cancel_task,
            category="dispatch",
            compact_safe=True,
        ),
    ]


def build_tools(
    *,
    task_runner: TaskRunner | None = None,
    runner: TaskRunner | None = None,
    adapters: CLIRegistry | None = None,
    cli_registry: CLIRegistry | None = None,
    storage: Storage | None = None,
    **_: Any,
) -> list[ToolSpec]:
    """Entry point used by moonlight.tools.registry.build_default_registry."""
    return build_dispatch_tools(
        runner=runner or task_runner,
        adapters=adapters or cli_registry,
        storage=storage,
    )


__all__ = [
    "CancelTaskArgs",
    "DispatchCLITaskArgs",
    "GetTaskStatusArgs",
    "ListLocalCLIsArgs",
    "build_dispatch_tools",
    "build_tools",
    "cancel_task",
    "dispatch_cli_task",
    "get_task_status",
    "list_local_clis",
]
