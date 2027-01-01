"""Built-in Agent tools for Knowledge Base (Obsidian 4-layer), Memory (5-layer), and Self-Evolution."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field

from moonlight.config import MoonlightConfig, MoonlightPaths, load_config
from moonlight.evolution.manager import EvolutionManager
from moonlight.knowledge.journal import append_daily, write_note
from moonlight.knowledge.vault import KnowledgeEngine
from moonlight.memory.manager import MemoryManager
from moonlight.storage.db import Storage
from moonlight.tools.registry import ToolSpec


def _dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)


# ----------------------------------------------------------------------
# Pydantic Argument Schemas
# ----------------------------------------------------------------------


class MemorySearchArgs(BaseModel):
    query: str = Field(description="Query text to search across memories.")
    layer: str | None = Field(
        default=None,
        description="Optional layer filter: working | episodic | user_profile | project | kb_archive.",
    )
    scope_cwd: str | None = Field(default=None, description="Optional workspace cwd filter.")
    top_k: int = Field(default=10, ge=1, le=50, description="Maximum number of results.")


class MemorySaveArgs(BaseModel):
    title: str = Field(description="Short title for the memory entry.")
    content: str = Field(description="Detailed memory content or rule.")
    layer: str = Field(
        default="episodic",
        description="Target layer: episodic | user_profile | project.",
    )
    scope_cwd: str = Field(default="", description="Optional workspace path scope.")
    source_session_id: str | None = Field(default=None, description="Source session ID if any.")
    pinned: bool = Field(default=False, description="Whether to pin as high-priority rule.")


class MemoryUpdateArgs(BaseModel):
    memory_id: str = Field(description="ID of the memory record to update.")
    title: str | None = Field(default=None, description="Updated title.")
    content: str | None = Field(default=None, description="Updated content.")
    layer: str | None = Field(default=None, description="Updated layer.")
    pinned: bool | None = Field(default=None, description="Updated pin status.")


class MemoryDeleteArgs(BaseModel):
    memory_id: str = Field(description="ID of the memory record to delete.")


class KBLocateArgs(BaseModel):
    query: str = Field(
        default="",
        description="Topic or keywords to locate candidate notes via index & frontmatter (L1).",
    )
    mount_name: str | None = Field(default=None, description="Optional KB mount name.")
    top_k: int = Field(default=5, ge=1, le=30, description="Max candidate notes.")


class KBSearchArgs(BaseModel):
    query: str = Field(description="Search query for L2 hybrid keyword/FAISS search.")
    mount_name: str | None = Field(default=None, description="Optional KB mount name.")
    top_k: int = Field(default=10, ge=1, le=30, description="Max search hits.")


class KBReadSectionArgs(BaseModel):
    rel_path: str = Field(description="Vault-relative note path (e.g. research/03_.../note.md).")
    start_line: int | None = Field(default=None, ge=1, description="1-indexed start line.")
    end_line: int | None = Field(default=None, ge=1, description="1-indexed inclusive end line.")
    heading: str | None = Field(default=None, description="Target heading to slice.")
    mount_name: str | None = Field(default=None, description="Optional KB mount name.")


class KBWriteNoteArgs(BaseModel):
    rel_path: str = Field(description="Vault-relative destination path (e.g. research/topic/note.md).")
    title: str = Field(description="Note title.")
    category: str = Field(description="Frontmatter category (e.g. AI 技术调研 | 项目笔记).")
    body: str = Field(description="Markdown body content.")
    tags: list[str] | None = Field(default=None, description="Optional frontmatter tags.")
    mount_name: str | None = Field(default=None, description="Optional KB mount name.")


class KBAppendDailyArgs(BaseModel):
    entry: str = Field(description="Journal bullet text to append incrementally.")
    section: str = Field(
        default="done",
        description="Target daily section: done | insights | next | log.",
    )
    date: str | None = Field(default=None, description="Optional ISO date YYYY-MM-DD (default today).")
    mount_name: str | None = Field(default=None, description="Optional KB mount name.")


class EvolutionReflectArgs(BaseModel):
    session_id: str = Field(description="Session ID to analyze for L1 experience reflection.")


class EvolutionProposeSkillPatchArgs(BaseModel):
    skill_name: str = Field(description="Target skill name to analyze traces and propose SKILL.md patch.")


# ----------------------------------------------------------------------
# Standalone & Bound Tool Implementations
# ----------------------------------------------------------------------


def memory_search(
    query: str,
    layer: str | None = None,
    scope_cwd: str | None = None,
    top_k: int = 10,
    *,
    memory_manager: MemoryManager,
) -> str:
    """Search across Moonlight's multi-layer memory."""
    return _dumps(memory_manager.search(query, layer=layer, scope_cwd=scope_cwd, top_k=top_k))


def memory_save(
    title: str,
    content: str,
    layer: str = "episodic",
    scope_cwd: str = "",
    source_session_id: str | None = None,
    pinned: bool = False,
    *,
    memory_manager: MemoryManager,
) -> str:
    """Save a new transparent memory entry."""
    rec = memory_manager.add(
        title=title,
        content=content,
        layer=layer,
        scope_cwd=scope_cwd,
        source_session_id=source_session_id,
        pinned=pinned,
    )
    return _dumps({"ok": True, "memory": rec.model_dump(exclude={"embedding_blob"})})


def memory_update(
    memory_id: str,
    title: str | None = None,
    content: str | None = None,
    layer: str | None = None,
    pinned: bool | None = None,
    *,
    memory_manager: MemoryManager,
) -> str:
    """Update an existing memory entry by ID."""
    rec = memory_manager.update(
        memory_id,
        title=title,
        content=content,
        layer=layer,
        pinned=pinned,
    )
    if rec is None:
        return _dumps({"ok": False, "error": f"Memory not found: {memory_id}"})
    return _dumps({"ok": True, "memory": rec.model_dump(exclude={"embedding_blob"})})


def memory_delete(memory_id: str, *, memory_manager: MemoryManager) -> str:
    """Delete a memory entry by ID."""
    deleted = memory_manager.delete(memory_id)
    return _dumps({"ok": deleted, "memory_id": memory_id})


def kb_locate(
    query: str = "",
    mount_name: str | None = None,
    top_k: int = 5,
    *,
    kb_engine: KnowledgeEngine,
) -> str:
    """L1 Knowledge Base lookup from index and YAML frontmatter only."""
    return _dumps(kb_engine.locate(query, mount_name=mount_name, top_k=top_k))


def kb_search(
    query: str,
    mount_name: str | None = None,
    top_k: int = 10,
    *,
    kb_engine: KnowledgeEngine,
) -> str:
    """L2 Knowledge Base hybrid search (keyword/BM25 + optional :8104 FAISS)."""
    return _dumps(kb_engine.search(query, mount_name=mount_name, top_k=top_k))


def kb_read_section(
    rel_path: str,
    start_line: int | None = None,
    end_line: int | None = None,
    heading: str | None = None,
    mount_name: str | None = None,
    *,
    kb_engine: KnowledgeEngine,
) -> str:
    """L3 Knowledge Base partial read by line range or heading."""
    return _dumps(
        kb_engine.read_section(
            rel_path,
            start_line=start_line,
            end_line=end_line,
            heading=heading,
            mount_name=mount_name,
        )
    )


def kb_write_note(
    rel_path: str,
    title: str,
    category: str,
    body: str,
    tags: list[str] | None = None,
    mount_name: str | None = None,
    *,
    kb_engine: KnowledgeEngine,
) -> str:
    """Create a compliant Obsidian note with YAML frontmatter and update index."""
    return _dumps(
        write_note(
            kb_engine,
            rel_path,
            title=title,
            category=category,
            body=body,
            tags=tags,
            mount_name=mount_name,
        )
    )


def kb_append_daily(
    entry: str,
    section: str = "done",
    date: str | None = None,
    mount_name: str | None = None,
    *,
    kb_engine: KnowledgeEngine,
) -> str:
    """Incrementally append an entry to an Obsidian daily journal without overwriting."""
    return _dumps(
        append_daily(
            kb_engine,
            entry,
            section=section,
            date=date,
            mount_name=mount_name,
        )
    )


def evolution_reflect(session_id: str, *, evolution_manager: EvolutionManager) -> str:
    """Trigger L1 reflection on a session and create pending proposals."""
    props = evolution_manager.reflect_session(session_id)
    return _dumps(
        {
            "ok": True,
            "count": len(props),
            "proposals": [p.model_dump() for p in props],
        }
    )


def evolution_propose_skill_patch(
    skill_name: str,
    *,
    evolution_manager: EvolutionManager,
) -> str:
    """Analyze L2 traces for a skill and create a pending SKILL.md patch proposal."""
    prop = evolution_manager.propose_skill_optimization(skill_name)
    return _dumps({"ok": True, "proposal": prop.model_dump()})


def build_kb_memory_tools(
    *,
    storage: Storage | None = None,
    config: MoonlightConfig | None = None,
    paths: MoonlightPaths | None = None,
    kb_engine: KnowledgeEngine | None = None,
    memory_manager: MemoryManager | None = None,
    evolution_manager: EvolutionManager | None = None,
    **_: Any,
) -> list[ToolSpec]:
    """Build ToolSpec definitions for KB, Memory, and Self-Evolution tools."""
    resolved_paths = paths or MoonlightPaths.from_env()
    resolved_cfg = config or load_config(paths=resolved_paths, readonly=True)
    lazy_storage: list[Storage] = []

    def _get_storage() -> Storage:
        if storage is not None:
            return storage
        if memory_manager is not None:
            return memory_manager.storage
        if evolution_manager is not None:
            return evolution_manager.storage
        if not lazy_storage:
            lazy_storage.append(Storage(resolved_paths.db_path))
        return lazy_storage[0]

    def _get_kb() -> KnowledgeEngine:
        return kb_engine or KnowledgeEngine(config=resolved_cfg, paths=resolved_paths)

    def _get_mem() -> MemoryManager:
        return memory_manager or MemoryManager(
            _get_storage(),
            config=resolved_cfg,
            paths=resolved_paths,
            kb_engine=_get_kb(),
        )

    def _get_evo() -> EvolutionManager:
        return evolution_manager or EvolutionManager(
            _get_storage(),
            config=resolved_cfg,
            paths=resolved_paths,
            memory_manager=_get_mem(),
        )

    return [
        ToolSpec(
            name="memory_search",
            description="Search across Moonlight's multi-layer memory (episodic, user_profile, project, kb_archive).",
            args_schema=MemorySearchArgs,
            func=lambda query, layer=None, scope_cwd=None, top_k=10: memory_search(
                query, layer=layer, scope_cwd=scope_cwd, top_k=top_k, memory_manager=_get_mem()
            ),
            category="memory",
            compact_safe=True,
            metadata={"read_only": True},
        ),
        ToolSpec(
            name="memory_save",
            description="Save a new transparent memory entry (episodic, user_profile, or project).",
            args_schema=MemorySaveArgs,
            func=lambda title, content, layer="episodic", scope_cwd="", source_session_id=None, pinned=False: memory_save(
                title,
                content,
                layer=layer,
                scope_cwd=scope_cwd,
                source_session_id=source_session_id,
                pinned=pinned,
                memory_manager=_get_mem(),
            ),
            category="memory",
            compact_safe=True,
            metadata={"read_only": False},
        ),
        ToolSpec(
            name="memory_update",
            description="Update an existing memory entry by ID.",
            args_schema=MemoryUpdateArgs,
            func=lambda memory_id, title=None, content=None, layer=None, pinned=None: memory_update(
                memory_id,
                title=title,
                content=content,
                layer=layer,
                pinned=pinned,
                memory_manager=_get_mem(),
            ),
            category="memory",
            compact_safe=True,
            metadata={"read_only": False},
        ),
        ToolSpec(
            name="memory_delete",
            description="Delete a memory entry by ID.",
            args_schema=MemoryDeleteArgs,
            func=lambda memory_id: memory_delete(memory_id, memory_manager=_get_mem()),
            category="memory",
            compact_safe=True,
            metadata={"read_only": False},
        ),
        ToolSpec(
            name="kb_locate",
            description="L1 Knowledge Base lookup: locate candidate notes from index & YAML frontmatter only.",
            args_schema=KBLocateArgs,
            func=lambda query="", mount_name=None, top_k=5: kb_locate(
                query, mount_name=mount_name, top_k=top_k, kb_engine=_get_kb()
            ),
            category="knowledge",
            compact_safe=True,
            metadata={"read_only": True},
        ),
        ToolSpec(
            name="kb_search",
            description="L2 Knowledge Base hybrid search (keyword/BM25 + optional :8104 FAISS without auto-starting :8104).",
            args_schema=KBSearchArgs,
            func=lambda query, mount_name=None, top_k=10: kb_search(
                query, mount_name=mount_name, top_k=top_k, kb_engine=_get_kb()
            ),
            category="knowledge",
            compact_safe=True,
            metadata={"read_only": True},
        ),
        ToolSpec(
            name="kb_read_section",
            description="L3 Knowledge Base partial read: read only requested line range or heading slice.",
            args_schema=KBReadSectionArgs,
            func=lambda rel_path, start_line=None, end_line=None, heading=None, mount_name=None: kb_read_section(
                rel_path,
                start_line=start_line,
                end_line=end_line,
                heading=heading,
                mount_name=mount_name,
                kb_engine=_get_kb(),
            ),
            category="knowledge",
            compact_safe=True,
            metadata={"read_only": True},
        ),
        ToolSpec(
            name="kb_write_note",
            description="Create a compliant Obsidian note with YAML frontmatter, callout, and index entry.",
            args_schema=KBWriteNoteArgs,
            func=lambda rel_path, title, category, body, tags=None, mount_name=None: kb_write_note(
                rel_path,
                title,
                category,
                body,
                tags=tags,
                mount_name=mount_name,
                kb_engine=_get_kb(),
            ),
            category="knowledge",
            compact_safe=False,
            metadata={"read_only": False},
        ),
        ToolSpec(
            name="kb_append_daily",
            description="Incrementally append an entry to an Obsidian daily journal without overwriting.",
            args_schema=KBAppendDailyArgs,
            func=lambda entry, section="done", date=None, mount_name=None: kb_append_daily(
                entry,
                section=section,
                date=date,
                mount_name=mount_name,
                kb_engine=_get_kb(),
            ),
            category="knowledge",
            compact_safe=False,
            metadata={"read_only": False},
        ),
        ToolSpec(
            name="evolution_reflect",
            description="Trigger L1 reflection on a session to propose structured memory/profile improvements.",
            args_schema=EvolutionReflectArgs,
            func=lambda session_id: evolution_reflect(session_id, evolution_manager=_get_evo()),
            category="evolution",
            compact_safe=False,
            metadata={"read_only": False},
        ),
        ToolSpec(
            name="evolution_propose_skill_patch",
            description="Analyze L2 traces for a skill and create a pending SKILL.md optimization proposal with diff & metrics.",
            args_schema=EvolutionProposeSkillPatchArgs,
            func=lambda skill_name: evolution_propose_skill_patch(
                skill_name, evolution_manager=_get_evo()
            ),
            category="evolution",
            compact_safe=False,
            metadata={"read_only": False},
        ),
    ]


def build_tools(**deps: Any) -> list[ToolSpec]:
    """Entry point used by moonlight.tools.registry.build_default_registry."""
    return build_kb_memory_tools(**deps)


__all__ = [
    "EvolutionProposeSkillPatchArgs",
    "EvolutionReflectArgs",
    "KBAppendDailyArgs",
    "KBLocateArgs",
    "KBReadSectionArgs",
    "KBSearchArgs",
    "KBWriteNoteArgs",
    "MemoryDeleteArgs",
    "MemorySaveArgs",
    "MemorySearchArgs",
    "MemoryUpdateArgs",
    "build_kb_memory_tools",
    "build_tools",
    "evolution_propose_skill_patch",
    "evolution_reflect",
    "kb_append_daily",
    "kb_locate",
    "kb_read_section",
    "kb_search",
    "kb_write_note",
    "memory_delete",
    "memory_save",
    "memory_search",
    "memory_update",
]
