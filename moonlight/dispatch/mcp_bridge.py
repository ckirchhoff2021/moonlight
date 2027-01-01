"""MCP client & server bridge for external CLI MCP servers and Moonlight tools."""

from __future__ import annotations

import inspect
import os
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from moonlight.config import MoonlightConfig, MoonlightPaths, load_config
from moonlight.dispatch.adapters import CLIRegistry


class MCPServerConfig(BaseModel):
    """Configuration for connecting to an external MCP stdio server."""

    name: str
    command: list[str]
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None


class MCPToolInfo(BaseModel):
    """Normalized MCP tool descriptor."""

    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)


TransportFactory = Callable[
    [StdioServerParameters], AbstractAsyncContextManager[tuple[Any, Any]]
]
SessionFactory = Callable[[Any, Any], AbstractAsyncContextManager[Any]]


@asynccontextmanager
async def _default_session_factory(read_stream: Any, write_stream: Any):
    async with ClientSession(read_stream, write_stream) as session:
        await session.initialize()
        yield session


def _extract_tool_info(tool_obj: Any) -> dict[str, Any]:
    if isinstance(tool_obj, dict):
        return {
            "name": tool_obj.get("name", ""),
            "description": tool_obj.get("description", "") or "",
            "input_schema": tool_obj.get("input_schema")
            or tool_obj.get("inputSchema")
            or {},
        }
    return {
        "name": getattr(tool_obj, "name", ""),
        "description": getattr(tool_obj, "description", "") or "",
        "input_schema": getattr(tool_obj, "input_schema", None)
        or getattr(tool_obj, "inputSchema", None)
        or {},
    }


def _normalize_call_result(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        return result

    is_error = bool(getattr(result, "is_error", getattr(result, "isError", False)))
    structured = getattr(
        result, "structured_content", getattr(result, "structuredContent", None)
    )
    raw_content = getattr(result, "content", []) or []

    text_parts: list[str] = []
    serialized_content: list[dict[str, Any]] = []
    for item in raw_content:
        if isinstance(item, dict):
            serialized_content.append(item)
            if isinstance(item.get("text"), str):
                text_parts.append(item["text"])
        else:
            item_type = getattr(item, "type", "text")
            item_text = getattr(item, "text", None)
            if isinstance(item_text, str):
                text_parts.append(item_text)
                serialized_content.append({"type": item_type, "text": item_text})
            elif hasattr(item, "model_dump"):
                serialized_content.append(item.model_dump(mode="json"))
            else:
                serialized_content.append({"type": str(item_type), "value": str(item)})

    return {
        "ok": not is_error,
        "is_error": is_error,
        "text": "\n".join(text_parts),
        "content": serialized_content,
        "structured_content": structured,
    }


class MCPBridge:
    """Bridges Moonlight to external CLI MCP stdio servers and exposes Moonlight via MCP."""

    def __init__(
        self,
        *,
        adapters: CLIRegistry | None = None,
        paths: MoonlightPaths | None = None,
        config: MoonlightConfig | None = None,
        transport_factory: TransportFactory | None = None,
        session_factory: SessionFactory | None = None,
    ) -> None:
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self.adapters = adapters or CLIRegistry(paths=self.paths)
        self._transport_factory = transport_factory or stdio_client
        self._session_factory = session_factory or _default_session_factory

    def _build_server_params(
        self,
        server_cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ) -> StdioServerParameters:
        if not server_cmd:
            raise ValueError("server_cmd must not be empty")
        merged_env = os.environ.copy()
        resolved_env, _ = self.config.resolve_env_all(paths=self.paths)
        merged_env.update(resolved_env)
        if env:
            merged_env.update(env)
        return StdioServerParameters(
            command=server_cmd[0],
            args=server_cmd[1:],
            env=merged_env,
            cwd=cwd,
        )

    @asynccontextmanager
    async def connect(
        self,
        server_cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ):
        params = self._build_server_params(server_cmd, env=env, cwd=cwd)
        async with (
            self._transport_factory(params) as (read_stream, write_stream),
            self._session_factory(read_stream, write_stream) as session,
        ):
            yield session

    async def list_tools(
        self,
        server_cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ) -> list[dict[str, Any]]:
        async with self.connect(server_cmd, env=env, cwd=cwd) as session:
            result = await session.list_tools()
        tools = getattr(result, "tools", result) or []
        return [_extract_tool_info(t) for t in tools]

    async def call_tool(
        self,
        server_cmd: list[str],
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ) -> dict[str, Any]:
        async with self.connect(server_cmd, env=env, cwd=cwd) as session:
            result = await session.call_tool(tool_name, arguments=arguments or {})
        return _normalize_call_result(result)

    def _resolve_cli_mcp_cmd(self, cli_name: str) -> list[str]:
        spec = self.adapters.get(cli_name)
        if spec is None:
            raise KeyError(f"Unknown CLI adapter: {cli_name!r}")
        if not spec.mcp_cmd:
            raise ValueError(f"CLI {spec.name!r} does not define an mcp_cmd")
        binary = self.adapters.discover_binary(spec)
        cmd = list(spec.mcp_cmd)
        if binary is not None:
            cmd[0] = str(binary)
        return cmd

    async def list_cli_tools(self, cli_name: str) -> list[dict[str, Any]]:
        cmd = self._resolve_cli_mcp_cmd(cli_name)
        return await self.list_tools(cmd)

    async def call_cli_tool(
        self,
        cli_name: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cmd = self._resolve_cli_mcp_cmd(cli_name)
        return await self.call_tool(cmd, tool_name, arguments=arguments)


def build_mcp_server(
    name: str = "moonlight",
    *,
    adapters: CLIRegistry | None = None,
    runner: Any | None = None,
    tool_registry: Any | None = None,
    capabilities_provider: Callable[[], dict[str, Any]] | None = None,
) -> MCPServer:
    """Create a FastMCP/MCPServer instance exposing Moonlight CLI dispatch and tools."""
    server = MCPServer(name)
    reg = adapters or CLIRegistry()

    @server.tool(
        name="list_local_clis",
        description="List registered local external CLIs, aliases, and availability status.",
    )
    def mcp_list_local_clis() -> dict[str, Any]:
        probes = reg.probe_all(probe_version=False)
        return {"ok": True, "clis": [p.to_dto() for p in probes]}

    @server.tool(
        name="get_capabilities_summary",
        description="Return summary of Moonlight local capabilities and registered CLI adapters.",
    )
    def mcp_get_capabilities_summary() -> dict[str, Any]:
        if capabilities_provider is not None:
            return capabilities_provider()
        return {
            "ok": True,
            "clis": [spec.name for spec in reg.list_adapters()],
        }

    registered_names: set[str] = {"list_local_clis", "get_capabilities_summary"}

    if runner is not None:
        registered_names.update({"dispatch_cli_task", "get_task_status", "cancel_task"})

        @server.tool(
            name="dispatch_cli_task",
            description="Dispatch a task to a registered local external CLI (media-cli, codex, agy, hermes, mas, obsidian).",
        )
        async def mcp_dispatch_cli_task(
            cli_name: str,
            prompt_or_args: str,
            cwd: str | None = None,
            background: bool = False,
        ) -> dict[str, Any]:
            rec = await runner.submit(
                cli_name=cli_name,
                prompt_or_args=prompt_or_args,
                cwd=cwd,
                source="mcp",
                background=background,
            )
            return {"ok": True, "task": rec.model_dump(mode="json")}

        @server.tool(
            name="get_task_status",
            description="Get status, summary, and artifacts for a dispatched CLI task.",
        )
        def mcp_get_task_status(task_id: str) -> dict[str, Any]:
            task = runner.storage.get_task(task_id)
            if task is None:
                return {"ok": False, "error": f"Task not found: {task_id}"}
            return {"ok": True, "task": task.model_dump(mode="json")}

        @server.tool(
            name="cancel_task",
            description="Cancel a running CLI dispatch task gracefully.",
        )
        async def mcp_cancel_task(task_id: str) -> dict[str, Any]:
            task = await runner.cancel(task_id)
            if task is None:
                return {"ok": False, "error": f"Task not found: {task_id}"}
            return {"ok": True, "task": task.model_dump(mode="json")}

    if tool_registry is not None:
        tools = (
            tool_registry.list_tools()
            if hasattr(tool_registry, "list_tools")
            else list(tool_registry)
        )
        for tool_item in tools:
            tool_name = getattr(tool_item, "name", None) or getattr(
                tool_item, "__name__", None
            )
            fn = getattr(tool_item, "func", None) or getattr(
                tool_item, "coroutine", None
            ) or tool_item
            if not tool_name or tool_name in registered_names or not callable(fn):
                continue
            if inspect.isfunction(fn) or inspect.ismethod(fn):
                desc = getattr(tool_item, "description", None) or (fn.__doc__ or "")
                server.add_tool(fn, name=tool_name, description=desc)
                registered_names.add(tool_name)

    return server


def run_mcp_stdio_server(
    *,
    name: str = "moonlight",
    adapters: CLIRegistry | None = None,
    runner: Any | None = None,
    tool_registry: Any | None = None,
    capabilities_provider: Callable[[], dict[str, Any]] | None = None,
) -> None:
    """Build and run the Moonlight MCP server over stdio."""
    server = build_mcp_server(
        name=name,
        adapters=adapters,
        runner=runner,
        tool_registry=tool_registry,
        capabilities_provider=capabilities_provider,
    )
    server.run(transport="stdio")
