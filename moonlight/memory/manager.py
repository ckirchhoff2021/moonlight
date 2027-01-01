"""Transparent 5-layer MemoryManager (working, episodic, user_profile, project, kb_archive)."""

from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Any, Literal

import numpy as np

from moonlight.config import (
    MoonlightConfig,
    MoonlightPaths,
    load_config,
    redact_secrets,
)
from moonlight.knowledge.indexer import EmbeddingClient, HTTPEmbeddingClient
from moonlight.knowledge.journal import write_note
from moonlight.knowledge.vault import KnowledgeEngine
from moonlight.storage.db import MemoryRecord, Storage

MemoryLayer = Literal["working", "episodic", "user_profile", "project", "kb_archive"]
MEMORY_LAYERS: tuple[MemoryLayer, ...] = (
    "working",
    "episodic",
    "user_profile",
    "project",
    "kb_archive",
)

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+")


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for chunk in _TOKEN_RE.findall(text.lower()):
        if re.match(r"^[\u4e00-\u9fff]+$", chunk):
            tokens.append(chunk)
            if len(chunk) > 1:
                tokens.extend(chunk[i : i + 2] for i in range(len(chunk) - 1))
            tokens.extend(list(chunk))
        else:
            tokens.append(chunk)
    return tokens


def _pack_embedding(vec: list[float] | np.ndarray) -> bytes:
    arr = np.asarray(vec, dtype=np.float32)
    return arr.tobytes()


def _unpack_embedding(blob: bytes | None) -> np.ndarray | None:
    if not blob:
        return None
    try:
        arr = np.frombuffer(blob, dtype=np.float32)
        return arr if arr.size > 0 else None
    except (TypeError, ValueError):
        return None


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape or a.size == 0:
        return 0.0
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


class MemoryManager:
    """Manages all 5 transparent memory layers with optional :8104 vector recall + TF-IDF fallback."""

    def __init__(
        self,
        storage: Storage,
        *,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
        embed_client: EmbeddingClient | None = None,
        kb_engine: KnowledgeEngine | None = None,
    ) -> None:
        self.storage = storage
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self.embed_client: EmbeddingClient = embed_client or HTTPEmbeddingClient()
        self.kb_engine = kb_engine or KnowledgeEngine(
            config=self.config,
            paths=self.paths,
            embed_client=self.embed_client,
        )

    def _redact(self, text: str) -> str:
        secrets = self.config.get_secret_values(paths=self.paths)
        return redact_secrets(text, secrets)

    # ------------------------------------------------------------------
    # Layer 1: Working Memory
    # ------------------------------------------------------------------

    def get_working_memory(self, session_id: str, *, limit: int = 30) -> dict[str, Any]:
        session = self.storage.get_session(session_id)
        if session is None:
            return {"session_id": session_id, "messages": [], "token_usage": {}}
        msgs = self.storage.list_messages(session_id, limit=limit)
        return {
            "session_id": session_id,
            "title": session.title,
            "cwd": session.cwd,
            "token_usage": session.token_usage,
            "messages": [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "created_at": m.created_at,
                }
                for m in msgs
            ],
        }

    # ------------------------------------------------------------------
    # Layer 3: User Profile (MOONLIGHT_HOME/memory/USER_PROFILE.md)
    # ------------------------------------------------------------------

    @property
    def user_profile_path(self) -> Path:
        return self.paths.memory_dir / "USER_PROFILE.md"

    def get_user_profile(self) -> str:
        if not self.user_profile_path.is_file():
            return ""
        return self.user_profile_path.read_text(encoding="utf-8", errors="replace")

    def update_user_profile(self, content: str, *, append: bool = False) -> Path:
        self.paths.memory_dir.mkdir(parents=True, exist_ok=True)
        clean = self._redact(content).strip()
        if append and self.user_profile_path.is_file():
            existing = self.user_profile_path.read_text(encoding="utf-8", errors="replace").rstrip()
            new_text = f"{existing}\n\n{clean}\n" if existing else f"{clean}\n"
        else:
            new_text = f"{clean}\n" if clean else ""
        self.user_profile_path.write_text(new_text, encoding="utf-8")
        return self.user_profile_path

    # ------------------------------------------------------------------
    # Layer 4: Project Memory (<cwd>/AGENTS.md + <cwd>/.moonlight/memory.md)
    # ------------------------------------------------------------------

    @staticmethod
    def project_memory_paths(cwd: Path | str) -> dict[str, Path]:
        root = Path(cwd).expanduser().resolve()
        return {
            "agents_md": root / "AGENTS.md",
            "moonlight_memory_md": root / ".moonlight" / "memory.md",
        }

    def get_project_memory(self, cwd: Path | str) -> dict[str, Any]:
        paths = self.project_memory_paths(cwd)
        agents_text = (
            paths["agents_md"].read_text(encoding="utf-8", errors="replace")
            if paths["agents_md"].is_file()
            else ""
        )
        local_text = (
            paths["moonlight_memory_md"].read_text(encoding="utf-8", errors="replace")
            if paths["moonlight_memory_md"].is_file()
            else ""
        )
        return {
            "cwd": str(Path(cwd).expanduser().resolve()),
            "agents_md_path": str(paths["agents_md"]),
            "agents_md": agents_text,
            "memory_md_path": str(paths["moonlight_memory_md"]),
            "memory_md": local_text,
        }

    def update_project_memory(
        self,
        cwd: Path | str,
        content: str,
        *,
        append: bool = True,
    ) -> Path:
        mem_path = self.project_memory_paths(cwd)["moonlight_memory_md"]
        mem_path.parent.mkdir(parents=True, exist_ok=True)
        clean = self._redact(content).strip()
        if append and mem_path.is_file():
            existing = mem_path.read_text(encoding="utf-8", errors="replace").rstrip()
            new_text = f"{existing}\n\n{clean}\n" if existing else f"{clean}\n"
        else:
            new_text = f"{clean}\n" if clean else ""
        mem_path.write_text(new_text, encoding="utf-8")
        return mem_path

    # ------------------------------------------------------------------
    # Layer 2 (and structured CRUD across DB-backed layers)
    # ------------------------------------------------------------------

    def _maybe_embed(self, text: str, *, is_query: bool = False) -> list[float] | None:
        vecs = self.embed_client.embed([text], is_query=is_query)
        if vecs and len(vecs) == 1 and vecs[0]:
            return vecs[0]
        return None

    def _format_managed_block(self, memory_id: str, title: str, content: str) -> str:
        clean_title = self._redact(title).strip()
        clean_content = self._redact(content).strip()
        return (
            f"<!-- moonlight:memory:{memory_id} -->\n"
            f"## {clean_title}\n"
            f"{clean_content}\n"
            f"<!-- /moonlight:memory:{memory_id} -->"
        )

    @staticmethod
    def _upsert_managed_block(
        file_path: Path,
        memory_id: str,
        block: str,
        *,
        fallback_heading: str | None = None,
    ) -> None:
        file_path.parent.mkdir(parents=True, exist_ok=True)
        existing = (
            file_path.read_text(encoding="utf-8", errors="replace")
            if file_path.is_file()
            else ""
        )
        start_tag = f"<!-- moonlight:memory:{memory_id} -->"
        end_tag = f"<!-- /moonlight:memory:{memory_id} -->"
        pattern = re.compile(
            re.escape(start_tag) + r".*?" + re.escape(end_tag),
            re.DOTALL,
        )
        if pattern.search(existing):
            updated = pattern.sub(lambda _m: block, existing, count=1)
        elif fallback_heading and f"## {fallback_heading}\n" in existing:
            sec_pat = re.compile(
                rf"(?m)^## {re.escape(fallback_heading)}\n.*?(?=\n## |\n<!-- moonlight:memory:|\Z)",
                re.DOTALL,
            )
            if sec_pat.search(existing):
                updated = sec_pat.sub(lambda _m: block, existing, count=1)
            else:
                trimmed = existing.rstrip()
                updated = f"{trimmed}\n\n{block}\n" if trimmed else f"{block}\n"
        else:
            trimmed = existing.rstrip()
            updated = f"{trimmed}\n\n{block}\n" if trimmed else f"{block}\n"
        file_path.write_text(updated.rstrip() + "\n", encoding="utf-8")

    @staticmethod
    def _remove_managed_block(
        file_path: Path,
        memory_id: str,
        *,
        fallback_heading: str | None = None,
    ) -> None:
        if not file_path.is_file():
            return
        existing = file_path.read_text(encoding="utf-8", errors="replace")
        start_tag = f"<!-- moonlight:memory:{memory_id} -->"
        end_tag = f"<!-- /moonlight:memory:{memory_id} -->"
        pattern = re.compile(
            r"\n*" + re.escape(start_tag) + r".*?" + re.escape(end_tag) + r"\n*",
            re.DOTALL,
        )
        if pattern.search(existing):
            updated = pattern.sub("\n\n", existing, count=1).strip()
        elif fallback_heading:
            sec_pat = re.compile(
                rf"\n*## {re.escape(fallback_heading)}\n.*?(?=\n## |\n<!-- moonlight:memory:|\Z)",
                re.DOTALL,
            )
            updated = sec_pat.sub("\n\n", existing, count=1).strip()
        else:
            return
        file_path.write_text((updated + "\n") if updated else "", encoding="utf-8")

    def _sync_memory_file_add(self, rec: MemoryRecord) -> None:
        block = self._format_managed_block(rec.id, rec.title, rec.content)
        if rec.layer == "user_profile":
            self._upsert_managed_block(self.user_profile_path, rec.id, block)
        elif rec.layer == "project" and rec.scope_cwd:
            mem_path = self.project_memory_paths(rec.scope_cwd)["moonlight_memory_md"]
            self._upsert_managed_block(mem_path, rec.id, block)

    def _file_path_for_layer(self, layer: str, scope_cwd: str) -> Path | None:
        if layer == "user_profile":
            return self.user_profile_path
        if layer == "project" and scope_cwd:
            return self.project_memory_paths(scope_cwd)["moonlight_memory_md"]
        return None

    def add(
        self,
        *,
        title: str,
        content: str,
        layer: str = "episodic",
        scope_cwd: str = "",
        source_session_id: str | None = None,
        confidence: float = 0.85,
        pinned: bool = False,
        memory_id: str | None = None,
    ) -> MemoryRecord:
        clean_title = self._redact(title).strip()
        clean_content = self._redact(content).strip()

        blob: bytes | None = None
        vec = self._maybe_embed(f"{clean_title}\n{clean_content}", is_query=False)
        if vec is not None:
            blob = _pack_embedding(vec)

        rec = self.storage.create_memory(
            title=clean_title,
            content=clean_content,
            layer=layer,
            scope_cwd=scope_cwd,
            source_session_id=source_session_id,
            confidence=confidence,
            pinned=pinned,
            embedding_blob=blob,
            memory_id=memory_id,
        )

        # Keep file-backed layers synced when explicitly saved into user_profile or project
        self._sync_memory_file_add(rec)

        return rec

    def get(self, memory_id: str) -> MemoryRecord | None:
        return self.storage.get_memory(memory_id)

    def list(
        self,
        *,
        layer: str | None = None,
        scope_cwd: str | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> list[MemoryRecord]:
        return self.storage.list_memories(
            layer=layer,
            scope_cwd=scope_cwd,
            query=query,
            limit=limit,
        )

    def update(
        self,
        memory_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        layer: str | None = None,
        confidence: float | None = None,
        pinned: bool | None = None,
    ) -> MemoryRecord | None:
        existing = self.storage.get_memory(memory_id)
        if existing is None:
            return None
        new_title = self._redact(title) if title is not None else existing.title
        new_content = self._redact(content) if content is not None else existing.content
        blob: Any = ...
        if title is not None or content is not None:
            vec = self._maybe_embed(f"{new_title}\n{new_content}", is_query=False)
            blob = _pack_embedding(vec) if vec is not None else None
        updated = self.storage.update_memory(
            memory_id,
            title=self._redact(title) if title is not None else None,
            content=self._redact(content) if content is not None else None,
            layer=layer,
            confidence=confidence,
            pinned=pinned,
            embedding_blob=blob,
        )
        if updated is not None:
            old_file = self._file_path_for_layer(existing.layer, existing.scope_cwd)
            new_file = self._file_path_for_layer(updated.layer, updated.scope_cwd)
            if old_file is not None and old_file != new_file:
                self._remove_managed_block(
                    old_file, memory_id, fallback_heading=existing.title
                )
            if new_file is not None:
                block = self._format_managed_block(updated.id, updated.title, updated.content)
                self._upsert_managed_block(
                    new_file,
                    updated.id,
                    block,
                    fallback_heading=existing.title,
                )
        return updated

    def pin(self, memory_id: str, *, pinned: bool = True) -> MemoryRecord | None:
        return self.storage.update_memory(memory_id, pinned=pinned)

    def delete(self, memory_id: str) -> bool:
        existing = self.storage.get_memory(memory_id)
        deleted = self.storage.delete_memory(memory_id)
        if deleted and existing is not None:
            target_file = self._file_path_for_layer(existing.layer, existing.scope_cwd)
            if target_file is not None:
                self._remove_managed_block(
                    target_file, memory_id, fallback_heading=existing.title
                )
        return deleted

    def search(
        self,
        query: str,
        *,
        layer: str | None = None,
        scope_cwd: str | None = None,
        top_k: int = 10,
        record_hits: bool = True,
    ) -> dict[str, Any]:
        """Hybrid search across memories using optional :8104 embeddings + TF-IDF/keyword fallback."""
        candidates = self.storage.list_memories(layer=layer, scope_cwd=scope_cwd, limit=500)
        if not query.strip():
            items = candidates[:top_k]
            return {
                "mode": "list",
                "items": [self._memory_to_dict(m, score=1.0 if m.pinned else 0.5) for m in items],
            }

        q_vec_list = self._maybe_embed(query, is_query=True)
        q_vec = np.asarray(q_vec_list, dtype=np.float32) if q_vec_list else None
        use_vector = q_vec is not None

        # Build TF-IDF statistics over candidate memories
        q_tokens = _tokenize(query)
        q_counts = Counter(q_tokens)
        doc_tokens: list[list[str]] = [_tokenize(f"{m.title} {m.content}") for m in candidates]
        n_docs = max(1, len(candidates))
        df: dict[str, int] = {}
        for toks in doc_tokens:
            for t in set(toks):
                df[t] = df.get(t, 0) + 1

        q_weights: dict[str, float] = {}
        for tok, cnt in q_counts.items():
            idf = math.log(1.0 + n_docs / (1.0 + df.get(tok, 0)))
            q_weights[tok] = (1.0 + math.log(cnt)) * idf
        q_norm = math.sqrt(sum(w * w for w in q_weights.values())) or 1.0

        q_lower = query.strip().lower()
        scored: list[tuple[float, MemoryRecord]] = []
        mode = "keyword_fallback"

        for mem, toks in zip(candidates, doc_tokens, strict=True):
            # TF-IDF cosine
            d_counts = Counter(toks)
            dot = 0.0
            d_sq = 0.0
            for tok, cnt in d_counts.items():
                idf = math.log(1.0 + n_docs / (1.0 + df.get(tok, 0)))
                w = (1.0 + math.log(cnt)) * idf
                d_sq += w * w
                if tok in q_weights:
                    dot += w * q_weights[tok]
            tfidf_sim = dot / (q_norm * (math.sqrt(d_sq) or 1.0)) if dot > 0 else 0.0

            sub_bonus = 0.0
            if q_lower in mem.title.lower():
                sub_bonus += 0.35
            if q_lower in mem.content.lower():
                sub_bonus += 0.2

            vec_sim = 0.0
            if q_vec is not None and mem.embedding_blob:
                m_vec = _unpack_embedding(mem.embedding_blob)
                if m_vec is not None and m_vec.shape == q_vec.shape:
                    vec_sim = max(0.0, _cosine(q_vec, m_vec))
                    mode = "hybrid"

            score = (
                0.55 * vec_sim + 0.35 * tfidf_sim + sub_bonus
                if use_vector and vec_sim > 0
                else tfidf_sim + sub_bonus
            )
            if mem.pinned and score > 0:
                score += 0.1
            if score > 0:
                scored.append((score, mem))

        scored.sort(key=lambda pair: (-pair[0], -int(pair[1].pinned), pair[1].updated_at))
        top_items = scored[: max(1, top_k)]
        if record_hits:
            for _, mem in top_items:
                self.storage.increment_memory_hit(mem.id)

        return {
            "mode": mode,
            "items": [self._memory_to_dict(m, score=round(s, 4)) for s, m in top_items],
        }

    # ------------------------------------------------------------------
    # Layer 5: Archive to KB (Obsidian Vault)
    # ------------------------------------------------------------------

    def export_to_kb(
        self,
        memory_id: str,
        *,
        rel_path: str | None = None,
        category: str = "memory-archive",
        mount_name: str | None = None,
    ) -> dict[str, Any]:
        """Promote a stored memory entry into a permanent Obsidian KB note and record kb_archive link."""
        mem = self.storage.get_memory(memory_id)
        if mem is None:
            raise KeyError(f"Memory not found: {memory_id}")

        slug = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "-", mem.title.lower()).strip("-")[:48]
        target_rel = rel_path or f"research/memory_{slug or mem.id}.md"
        res = write_note(
            self.kb_engine,
            target_rel,
            title=mem.title,
            category=category,
            body=mem.content,
            tags=["moonlight-memory", mem.layer],
            mount_name=mount_name,
        )
        # Optionally mark or duplicate record in kb_archive layer
        self.storage.update_memory(memory_id, layer="kb_archive")
        return {
            "ok": True,
            "memory_id": memory_id,
            "kb_path": res["path"],
            "abs_path": res["abs_path"],
            "index_updated": res["index_updated"],
        }

    def get_context_bundle(
        self,
        *,
        session_id: str | None = None,
        cwd: str | None = None,
        query: str | None = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        """Collect relevant context across working, episodic, user_profile, and project layers."""
        bundle: dict[str, Any] = {
            "user_profile": self.get_user_profile(),
            "project": self.get_project_memory(cwd) if cwd else None,
            "working": self.get_working_memory(session_id) if session_id else None,
            "episodic": self.search(query or "", scope_cwd=cwd, top_k=top_k, record_hits=False),
        }
        return bundle

    @staticmethod
    def _memory_to_dict(mem: MemoryRecord, *, score: float | None = None) -> dict[str, Any]:
        data = mem.model_dump(exclude={"embedding_blob"})
        if score is not None:
            data["score"] = score
        return data
