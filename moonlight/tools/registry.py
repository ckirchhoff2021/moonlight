"""ToolSpec and ToolRegistry adapting Moonlight tools to DeepAgents/LangChain and Native JSON schemas."""

from __future__ import annotations

import importlib
import inspect
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

logger = logging.getLogger(__name__)

# Tools provided natively by deepagents FilesystemMiddleware / SubAgentMiddleware / TodoListMiddleware
DEEPAGENTS_BUILTIN_COLLISIONS: frozenset[str] = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "list_dir",
        "search_files",
        "run_shell",
        "ls",
        "glob",
        "grep",
        "execute",
        "delete",
    }
)

OPTIONAL_TOOL_MODULES: tuple[str, ...] = (
    "moonlight.tools.offline",
    "moonlight.tools.dispatch_tools",
    "moonlight.tools.kb_memory_tools",
    "moonlight.tools.skills_web",
)


@dataclass(slots=True)
class ToolSpec:
    """Unified Moonlight tool definition adaptable to LangChain or native JSON-schema engines."""

    name: str
    description: str
    args_schema: type[BaseModel]
    func: Callable[..., Any]
    category: str = "general"
    compact_safe: bool = True
    deepagents_builtin: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def parameters_json_schema(self) -> dict[str, Any]:
        schema = self.args_schema.model_json_schema()
        schema.pop("title", None)
        return schema

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters_json_schema(),
            },
        }

    def to_anthropic_tool(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.parameters_json_schema(),
        }

    def to_gemini_tool(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters_json_schema(),
        }

    def to_langchain_tool(self, default_cwd: Path | str | None = None) -> Any:
        from langchain_core.tools import StructuredTool

        sig = inspect.signature(self.func)
        accepts_cwd = "cwd" in sig.parameters
        is_coro = inspect.iscoroutinefunction(self.func)

        if is_coro:

            async def _acall(**kwargs: Any) -> str:
                if accepts_cwd and "cwd" not in kwargs and default_cwd is not None:
                    kwargs["cwd"] = str(default_cwd)
                res = await self.func(**kwargs)
                return str(res)

            return StructuredTool.from_function(
                coroutine=_acall,
                name=self.name,
                description=self.description,
                args_schema=self.args_schema,
            )

        def _call(**kwargs: Any) -> str:
            if accepts_cwd and "cwd" not in kwargs and default_cwd is not None:
                kwargs["cwd"] = str(default_cwd)
            res = self.func(**kwargs)
            return str(res)

        return StructuredTool.from_function(
            func=_call,
            name=self.name,
            description=self.description,
            args_schema=self.args_schema,
        )


class ToolRegistry:
    """Registry managing Moonlight ToolSpecs across engines."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec, *, overwrite: bool = True) -> None:
        if not overwrite and spec.name in self._tools:
            return
        self._tools[spec.name] = spec

    def register_many(self, specs: Iterable[ToolSpec], *, overwrite: bool = True) -> None:
        for spec in specs:
            self.register(spec, overwrite=overwrite)

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def list_tools(
        self,
        *,
        names: Iterable[str] | None = None,
        exclude: Iterable[str] | None = None,
        compact_only: bool = False,
        exclude_deepagents_builtins: bool = False,
    ) -> list[ToolSpec]:
        allow = set(names) if names is not None else None
        deny = set(exclude) if exclude is not None else set()
        result: list[ToolSpec] = []
        for spec in self._tools.values():
            if allow is not None and spec.name not in allow:
                continue
            if spec.name in deny:
                continue
            if compact_only and not spec.compact_safe:
                continue
            if exclude_deepagents_builtins and (
                spec.deepagents_builtin or spec.name in DEEPAGENTS_BUILTIN_COLLISIONS
            ):
                continue
            result.append(spec)
        return result

    def to_langchain_tools(
        self,
        *,
        default_cwd: Path | str | None = None,
        exclude: Iterable[str] | None = None,
        exclude_deepagents_builtins: bool = True,
    ) -> list[Any]:
        specs = self.list_tools(
            exclude=exclude,
            exclude_deepagents_builtins=exclude_deepagents_builtins,
        )
        return [spec.to_langchain_tool(default_cwd=default_cwd) for spec in specs]

    def to_json_schemas(
        self,
        *,
        provider_format: Literal["openai", "anthropic", "gemini"] = "openai",
        compact_only: bool = False,
        exclude: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        specs = self.list_tools(exclude=exclude, compact_only=compact_only)
        if provider_format == "anthropic":
            return [s.to_anthropic_tool() for s in specs]
        if provider_format == "gemini":
            return [s.to_gemini_tool() for s in specs]
        return [s.to_openai_tool() for s in specs]

    async def execute(
        self,
        name: str,
        args: dict[str, Any] | None = None,
        *,
        cwd: Path | str | None = None,
    ) -> str:
        spec = self.get(name)
        if spec is None:
            return f"Error: unknown tool '{name}'"
        parsed_args = dict(args or {})
        validated = spec.args_schema(**parsed_args)
        call_kwargs = validated.model_dump()
        sig = inspect.signature(spec.func)
        if "cwd" in sig.parameters and "cwd" not in call_kwargs and cwd is not None:
            call_kwargs["cwd"] = str(cwd)

        if inspect.iscoroutinefunction(spec.func):
            result = await spec.func(**call_kwargs)
        else:
            result = spec.func(**call_kwargs)
        if inspect.isawaitable(result):
            result = await result
        return str(result)


def _invoke_build_tools(fn: Callable[..., Any], deps: dict[str, Any]) -> list[ToolSpec]:
    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_var_kw:
        res = fn(**deps)
    else:
        filtered = {k: v for k, v in deps.items() if k in params}
        res = fn(**filtered)
    return list(res or [])


def build_default_registry(
    *,
    subagent_runner: Any | None = None,
    **deps: Any,
) -> ToolRegistry:
    """Build a ToolRegistry with workspace tools and any available optional sibling tool modules."""
    from moonlight.tools.workspace import build_workspace_tools

    registry = ToolRegistry()
    registry.register_many(build_workspace_tools(subagent_runner=subagent_runner))

    all_deps = dict(deps)
    all_deps["registry"] = registry
    if subagent_runner is not None:
        all_deps["subagent_runner"] = subagent_runner

    for mod_name in OPTIONAL_TOOL_MODULES:
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        except Exception as exc:  # noqa: BLE001 - optional sibling modules must not break core registry
            logger.warning("Failed importing optional tool module %s: %s", mod_name, exc)
            continue

        builder = getattr(mod, "build_tools", None)
        if callable(builder):
            try:
                specs = _invoke_build_tools(builder, all_deps)
                registry.register_many(specs)
            except Exception as exc:  # noqa: BLE001 - optional sibling builder failure is isolated
                logger.warning("Failed building tools from %s: %s", mod_name, exc)
    return registry
