"""Built-in Moonlight tools for Skills loading, Web Studio launching, and Tavily web search."""

from __future__ import annotations

import json
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from moonlight.capabilities.skills import SkillsScanner
from moonlight.capabilities.studios import StudiosManager
from moonlight.config import (
    MoonlightConfig,
    MoonlightPaths,
    load_config,
    redact_secrets,
    resolve_env_map,
)
from moonlight.tools.registry import ToolSpec

TAVILY_SEARCH_URL = "https://api.tavily.com/search"


class LoadSkillArgs(BaseModel):
    skill_name: str = Field(
        description="Name of the skill to load (e.g. 'local-image-generator', 'zhihu', 'architecture-diagram')."
    )
    include_metadata: bool = Field(
        default=True,
        description="Include category, source, dependency readiness, and examples alongside SKILL.md.",
    )
    cwd: str | None = Field(
        default=None,
        description="Optional active workspace directory to prioritize workspace & mounted skills.",
    )


class OpenStudioArgs(BaseModel):
    studio_name: str = Field(
        description="Studio ID or display name (e.g. 'media_lab', 'image_studio', 'local_ai_hub', 'knowledge_studio')."
    )
    start_if_stopped: bool = Field(
        default=True,
        description="Automatically start the studio server if it is currently stopped.",
    )


class WebSearchArgs(BaseModel):
    query: str = Field(description="Web search query.")
    max_results: int = Field(default=5, ge=1, le=20, description="Maximum number of search results.")
    search_depth: Literal["basic", "advanced"] = Field(
        default="basic",
        description="Tavily search depth ('basic' or 'advanced').",
    )
    include_answer: bool = Field(
        default=True,
        description="Include synthesized answer summary from Tavily when available.",
    )


def _dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def load_skill(
    skill_name: str,
    include_metadata: bool = True,
    *,
    cwd: str | None = None,
    scanner: SkillsScanner | None = None,
) -> str:
    """Load full SKILL.md content and readiness metadata for a skill by name."""
    sc = scanner or SkillsScanner()
    info = sc.get_skill_info(skill_name, cwd=cwd)
    if info is None:
        available = [s.name for s in sc.scan(include_content=False, cwd=cwd)]
        return _dumps(
            {
                "ok": False,
                "error": f"Skill not found: {skill_name!r}",
                "available_skills": available,
            }
        )

    payload: dict[str, Any] = {
        "ok": True,
        "name": info.name,
        "path": info.path,
        "content_md": info.content_md,
    }
    if include_metadata:
        payload.update(
            {
                "category": info.category,
                "source": info.source,
                "description": info.description,
                "when_to_trigger": info.when_to_trigger,
                "required_venv": info.required_venv,
                "required_env": list(info.required_env),
                "required_checkpoints": list(info.required_checkpoints),
                "ready": info.ready,
                "missing_deps": list(info.missing_deps),
                "examples": list(info.examples),
                "routing_hint": info.routing_hint,
            }
        )
    return _dumps(payload)


def _resolve_studio_id(studios_manager: StudiosManager, name_or_id: str) -> str | None:
    target = name_or_id.strip().lower()
    studios = studios_manager.list_studios()
    for s in studios:
        if s.id.lower() == target:
            return s.id
    for s in studios:
        if target in s.name.lower() or target == s.id.replace("_", "-").lower():
            return s.id
    return None


async def open_studio(
    studio_name: str,
    start_if_stopped: bool = True,
    *,
    studios_manager: StudiosManager | None = None,
) -> str:
    """Check or start a local Web Studio and return its reachable URL and status."""
    mgr = studios_manager or StudiosManager()
    studio_id = _resolve_studio_id(mgr, studio_name)
    if studio_id is None:
        available = [s.id for s in mgr.list_studios()]
        return _dumps(
            {
                "ok": False,
                "error": f"Unknown Web Studio: {studio_name!r}",
                "available_studios": available,
            }
        )

    dto = mgr.get_studio(studio_id)
    if dto.status != "running" and start_if_stopped:
        try:
            dto = await mgr.start_studio(studio_id)
        except Exception as exc:  # noqa: BLE001
            return _dumps(
                {
                    "ok": False,
                    "studio": dto.model_dump(mode="json"),
                    "url": dto.url,
                    "error": f"Failed to start studio {studio_id}: {exc}",
                }
            )

    return _dumps(
        {
            "ok": True,
            "url": dto.url,
            "status": dto.status,
            "studio": dto.model_dump(mode="json"),
        }
    )


async def web_search(
    query: str,
    max_results: int = 5,
    search_depth: Literal["basic", "advanced"] = "basic",
    include_answer: bool = True,
    *,
    config: MoonlightConfig | None = None,
    paths: MoonlightPaths | None = None,
    transport: httpx.AsyncBaseTransport | httpx.BaseTransport | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    """Run web search via Tavily API when TAVILY_API_KEY is configured."""
    resolved_paths = paths or MoonlightPaths.from_env()
    resolved_config = config or load_config(paths=resolved_paths, readonly=True)
    env_map, _ = resolve_env_map(
        paths=resolved_paths,
        research_cli_root=resolved_config.research_cli_root,
        extra_keys=["TAVILY_API_KEY"],
    )
    api_key = env_map.get("TAVILY_API_KEY", "").strip()
    if not api_key:
        return _dumps(
            {
                "ok": False,
                "disabled": True,
                "error": (
                    "web_search is disabled because TAVILY_API_KEY is not configured. "
                    "Set TAVILY_API_KEY in ~/.moonlight/.env or process environment to enable web search."
                ),
            }
        )

    cleaned_query = query.strip()
    if not cleaned_query:
        return _dumps({"ok": False, "error": "query must not be empty."})

    body = {
        "api_key": api_key,
        "query": cleaned_query,
        "max_results": int(max_results),
        "search_depth": search_depth,
        "include_answer": bool(include_answer),
    }

    secrets = resolved_config.get_secret_values(paths=resolved_paths)
    secrets.append(api_key)

    try:
        if http_client is not None:
            resp = await http_client.post(TAVILY_SEARCH_URL, json=body)
        else:
            client_kwargs: dict[str, Any] = {"timeout": 20.0}
            if transport is not None:
                client_kwargs["transport"] = transport
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.post(TAVILY_SEARCH_URL, json=body)

        if resp.status_code >= 400:
            err_text = redact_secrets(resp.text, secrets)
            return _dumps(
                {
                    "ok": False,
                    "status_code": resp.status_code,
                    "error": f"Tavily search returned HTTP {resp.status_code}: {err_text}",
                }
            )
        data = resp.json()
        results = [
            {
                "title": str(item.get("title", "")),
                "url": str(item.get("url", "")),
                "content": str(item.get("content", "")),
                "score": item.get("score"),
            }
            for item in data.get("results", [])
            if isinstance(item, dict)
        ]
        return _dumps(
            {
                "ok": True,
                "query": cleaned_query,
                "answer": data.get("answer") or "",
                "results": results,
            }
        )
    except Exception as exc:  # noqa: BLE001
        return _dumps(
            {
                "ok": False,
                "error": redact_secrets(f"web_search failed: {exc}", secrets),
            }
        )


def build_skills_web_tools(
    *,
    skills_scanner: SkillsScanner | None = None,
    studios_manager: StudiosManager | None = None,
    config: MoonlightConfig | None = None,
    paths: MoonlightPaths | None = None,
    transport: httpx.AsyncBaseTransport | httpx.BaseTransport | None = None,
    http_client: httpx.AsyncClient | None = None,
    **_: Any,
) -> list[ToolSpec]:
    """Build ToolSpec entries for load_skill, open_studio, and web_search."""
    resolved_paths = paths or MoonlightPaths.from_env()
    resolved_config = config or load_config(paths=resolved_paths, readonly=True)
    resolved_scanner = skills_scanner or SkillsScanner(config=resolved_config, paths=resolved_paths)
    resolved_studios = studios_manager or StudiosManager(config=resolved_config, paths=resolved_paths)

    def _tool_load_skill(
        skill_name: str,
        include_metadata: bool = True,
        cwd: str | None = None,
    ) -> str:
        return load_skill(
            skill_name=skill_name,
            include_metadata=include_metadata,
            cwd=cwd,
            scanner=resolved_scanner,
        )

    async def _tool_open_studio(studio_name: str, start_if_stopped: bool = True) -> str:
        return await open_studio(
            studio_name=studio_name,
            start_if_stopped=start_if_stopped,
            studios_manager=resolved_studios,
        )

    async def _tool_web_search(
        query: str,
        max_results: int = 5,
        search_depth: Literal["basic", "advanced"] = "basic",
        include_answer: bool = True,
    ) -> str:
        return await web_search(
            query=query,
            max_results=max_results,
            search_depth=search_depth,
            include_answer=include_answer,
            config=resolved_config,
            paths=resolved_paths,
            transport=transport,
            http_client=http_client,
        )

    return [
        ToolSpec(
            name="load_skill",
            description=(
                "Load the full SKILL.md instructions, triggers, examples, and dependency status "
                "for a local or research-cli skill by name."
            ),
            args_schema=LoadSkillArgs,
            func=_tool_load_skill,
            category="skills",
            compact_safe=True,
        ),
        ToolSpec(
            name="open_studio",
            description=(
                "Open or start a local research-cli Web Studio (e.g. media_lab, image_studio, "
                "knowledge_studio, local_ai_hub) and return its localhost URL."
            ),
            args_schema=OpenStudioArgs,
            func=_tool_open_studio,
            category="studios",
            compact_safe=True,
        ),
        ToolSpec(
            name="web_search",
            description=(
                "Search the live web via Tavily API (enabled when TAVILY_API_KEY is configured)."
            ),
            args_schema=WebSearchArgs,
            func=_tool_web_search,
            category="web",
            compact_safe=True,
        ),
    ]


build_tools = build_skills_web_tools

__all__ = [
    "LoadSkillArgs",
    "OpenStudioArgs",
    "WebSearchArgs",
    "build_skills_web_tools",
    "build_tools",
    "load_skill",
    "open_studio",
    "web_search",
]
