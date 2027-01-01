"""Incremental chunk indexer for Markdown knowledge bases with FAISS + numpy cosine fallback."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

import httpx
import numpy as np
from pydantic import BaseModel

from moonlight.config import KBMountConfig, MoonlightPaths

logger = logging.getLogger(__name__)

try:
    import faiss  # type: ignore[import-untyped]

    _HAS_FAISS = True
except ImportError:  # pragma: no cover
    faiss = None
    _HAS_FAISS = False

SKIP_DIRS: frozenset[str] = frozenset({".git", ".obsidian", ".trash", "skills", "templates"})
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


class EmbeddingClient(Protocol):
    """Protocol for embedding clients (must NOT auto-start offline services)."""

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]] | None:
        """Return L2-normalized or raw embeddings, or None if embedding service is unavailable."""
        ...


class HTTPEmbeddingClient:
    """Non-blocking client for local Qwen3-Embedding (:8104) or OpenAI-compatible /v1/embeddings.

    Strictly passive: never launches or lazy-starts :8104 when offline.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8104/v1",
        model: str = "Qwen3-Embedding-0.6B-bf16",
        timeout_sec: float = 2.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_sec = timeout_sec
        self._transport = transport

    def is_available(self) -> bool:
        health_url = (
            self.base_url[:-3] + "/health"
            if self.base_url.endswith("/v1")
            else f"{self.base_url}/health"
        )
        try:
            with httpx.Client(timeout=min(self.timeout_sec, 1.0), transport=self._transport) as client:
                resp = client.get(health_url)
                return resp.status_code == 200
        except httpx.HTTPError:
            return False

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]] | None:
        items = [str(t) for t in texts if str(t).strip()]
        if not items:
            return []
        url = (
            f"{self.base_url}/embeddings"
            if self.base_url.endswith("/v1")
            else f"{self.base_url}/v1/embeddings"
        )
        payload: dict[str, Any] = {
            "model": self.model,
            "input": items,
            "is_query": is_query,
        }
        try:
            with httpx.Client(timeout=self.timeout_sec, transport=self._transport) as client:
                resp = client.post(url, json=payload)
                if resp.status_code != 200:
                    return None
                data = resp.json()
        except (httpx.HTTPError, ValueError):
            return None

        if not isinstance(data, dict):
            return None
        rows = data.get("data")
        if not isinstance(rows, list) or len(rows) != len(items):
            return None
        validated_rows: list[tuple[int, list[float]]] = []
        for row in rows:
            if not isinstance(row, dict):
                return None
            idx = row.get("index", 0)
            if isinstance(idx, bool) or not isinstance(idx, int):
                return None
            vec = row.get("embedding")
            if not isinstance(vec, list) or not vec:
                return None
            floats: list[float] = []
            for x in vec:
                if isinstance(x, bool) or not isinstance(x, (int, float)):
                    return None
                fx = float(x)
                if not math.isfinite(fx):
                    return None
                floats.append(fx)
            validated_rows.append((idx, floats))
        validated_rows.sort(key=lambda pair: pair[0])
        return [vec for _, vec in validated_rows]


class CallableEmbeddingClient:
    """Adapter wrapping a Python callable `(texts, is_query=...) -> list[list[float]] | None`."""

    def __init__(self, fn: Callable[..., list[list[float]] | None]) -> None:
        self._fn = fn

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]] | None:
        try:
            return self._fn(list(texts), is_query=is_query)
        except TypeError:
            return self._fn(list(texts))


class KBChunk(BaseModel):
    chunk_id: str
    path: str
    title: str
    heading: str = ""
    start_line: int
    end_line: int
    text: str


def _iter_vault_markdown(mount_root: Path) -> list[Path]:
    if not mount_root.is_dir():
        return []
    files: list[Path] = []
    for path in sorted(mount_root.rglob("*.md")):
        rel_parts = path.relative_to(mount_root).parts
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel_parts[:-1]):
            continue
        if path.name.startswith("."):
            continue
        files.append(path)
    return files


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _extract_title(text: str, rel_path: str) -> str:
    m = _FRONTMATTER_RE.match(text)
    if m:
        for line in m.group(1).splitlines():
            if line.strip().startswith("title:"):
                raw = line.split(":", 1)[1].strip().strip('"').strip("'")
                if raw:
                    return raw
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return Path(rel_path).stem


def chunk_markdown(
    text: str,
    rel_path: str,
    *,
    max_chunk_chars: int = 1200,
) -> list[KBChunk]:
    """Split a Markdown file into heading-aligned chunks with 1-indexed line ranges."""
    lines = text.splitlines()
    if not lines:
        return []

    title = _extract_title(text, rel_path)
    sections: list[tuple[str, int, int, list[str]]] = []
    current_heading = title
    start_line = 1
    buf: list[str] = []

    for idx, line in enumerate(lines, start=1):
        m = _HEADING_RE.match(line)
        if m and buf:
            sections.append((current_heading, start_line, idx - 1, buf))
            current_heading = m.group(2).strip()
            start_line = idx
            buf = [line]
        else:
            if m and not buf:
                current_heading = m.group(2).strip()
            buf.append(line)

    if buf:
        sections.append((current_heading, start_line, len(lines), buf))

    chunks: list[KBChunk] = []
    for sec_idx, (heading, s_line, e_line, sec_lines) in enumerate(sections):
        sec_text = "\n".join(sec_lines).strip()
        if not sec_text:
            continue
        if len(sec_text) <= max_chunk_chars:
            cid = f"{rel_path}#{sec_idx}:{s_line}-{e_line}"
            chunks.append(
                KBChunk(
                    chunk_id=cid,
                    path=rel_path,
                    title=title,
                    heading=heading,
                    start_line=s_line,
                    end_line=e_line,
                    text=sec_text,
                )
            )
            continue

        # Sub-split oversized section by line groups
        sub_start = s_line
        sub_buf: list[str] = []
        sub_chars = 0
        part = 0
        for offset, line in enumerate(sec_lines):
            line_no = s_line + offset
            sub_buf.append(line)
            sub_chars += len(line) + 1
            if sub_chars >= max_chunk_chars:
                part_text = "\n".join(sub_buf).strip()
                if part_text:
                    chunks.append(
                        KBChunk(
                            chunk_id=f"{rel_path}#{sec_idx}.{part}:{sub_start}-{line_no}",
                            path=rel_path,
                            title=title,
                            heading=heading,
                            start_line=sub_start,
                            end_line=line_no,
                            text=part_text,
                        )
                    )
                sub_buf = []
                sub_chars = 0
                sub_start = line_no + 1
                part += 1
        if sub_buf:
            part_text = "\n".join(sub_buf).strip()
            if part_text:
                chunks.append(
                    KBChunk(
                        chunk_id=f"{rel_path}#{sec_idx}.{part}:{sub_start}-{e_line}",
                        path=rel_path,
                        title=title,
                        heading=heading,
                        start_line=sub_start,
                        end_line=e_line,
                        text=part_text,
                    )
                )

    return chunks


def _normalize_rows(matrix: np.ndarray) -> np.ndarray:
    if matrix.size == 0:
        return matrix
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms = np.where(norms < 1e-12, 1.0, norms)
    return (matrix / norms).astype(np.float32)


class KBIndexer:
    """Incremental FAISS + numpy cosine index persisted under MOONLIGHT_HOME/kb_index/<mount_name>/."""

    def __init__(
        self,
        paths: MoonlightPaths | None = None,
        embed_client: EmbeddingClient | None = None,
        *,
        use_faiss: bool = True,
    ) -> None:
        self.paths = paths or MoonlightPaths.from_env()
        self.embed_client: EmbeddingClient = embed_client or HTTPEmbeddingClient()
        self.use_faiss = bool(use_faiss and _HAS_FAISS)

    def index_dir(self, mount_name: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", mount_name).strip("_") or "default"
        return self.paths.kb_index_dir / safe

    def _manifest_path(self, mount_name: str) -> Path:
        return self.index_dir(mount_name) / "manifest.json"

    def _chunks_path(self, mount_name: str) -> Path:
        return self.index_dir(mount_name) / "chunks.json"

    def _vectors_path(self, mount_name: str) -> Path:
        return self.index_dir(mount_name) / "vectors.npy"

    def _faiss_path(self, mount_name: str) -> Path:
        return self.index_dir(mount_name) / "index.faiss"

    def load_manifest(self, mount_name: str) -> dict[str, Any]:
        mp = self._manifest_path(mount_name)
        if not mp.is_file():
            return {"files": {}, "embed_dim": 0, "mode": "empty"}
        try:
            data = json.loads(mp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("files"), dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
        return {"files": {}, "embed_dim": 0, "mode": "empty"}

    def load_chunks(self, mount_name: str) -> list[KBChunk]:
        cp = self._chunks_path(mount_name)
        if not cp.is_file():
            return []
        try:
            raw = json.loads(cp.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [KBChunk(**item) for item in raw]
        except (OSError, json.JSONDecodeError, ValueError):
            pass
        return []

    def reindex(self, mount: KBMountConfig, *, force: bool = False) -> dict[str, Any]:
        """Incrementally index changed/new Markdown files under `mount.path`.

        Never auto-starts :8104. If :8104 is unreachable, persists chunk metadata for
        keyword retrieval and returns `mode="keyword_fallback"`.
        """
        mount_root = Path(mount.path).expanduser().resolve()
        idx_dir = self.index_dir(mount.name)
        idx_dir.mkdir(parents=True, exist_ok=True)

        old_manifest = {} if force else self.load_manifest(mount.name)
        old_files: dict[str, dict[str, Any]] = old_manifest.get("files", {})
        old_chunks = [] if force else self.load_chunks(mount.name)

        old_vectors: np.ndarray | None = None
        vp = self._vectors_path(mount.name)
        if not force and vp.is_file():
            try:
                loaded = np.load(vp)
                if loaded.ndim == 2 and loaded.shape[0] == len(old_chunks):
                    old_vectors = loaded.astype(np.float32)
            except (OSError, ValueError) as exc:
                logger.debug("Ignoring stale vectors.npy for %s: %s", mount.name, exc)
                old_vectors = None

        # Map existing chunks & vectors by file path
        old_by_file: dict[str, list[tuple[KBChunk, np.ndarray | None]]] = {}
        for i, ch in enumerate(old_chunks):
            vec = old_vectors[i] if old_vectors is not None else None
            old_by_file.setdefault(ch.path, []).append((ch, vec))

        md_files = _iter_vault_markdown(mount_root)
        new_files_meta: dict[str, dict[str, Any]] = {}
        reused_chunks: list[tuple[KBChunk, np.ndarray | None]] = []
        pending_chunks: list[KBChunk] = []
        changed_files = 0
        unchanged_files = 0

        for file_path in md_files:
            rel_path = file_path.relative_to(mount_root).as_posix()
            stat = file_path.stat()
            mtime_ns = int(stat.st_mtime_ns)
            prev = old_files.get(rel_path)
            if (
                prev
                and prev.get("mtime_ns") == mtime_ns
                and rel_path in old_by_file
                and all(vec is not None for _, vec in old_by_file[rel_path])
            ):
                new_files_meta[rel_path] = prev
                reused_chunks.extend(old_by_file[rel_path])
                unchanged_files += 1
                continue

            sha = _file_sha256(file_path)
            if (
                prev
                and prev.get("sha256") == sha
                and rel_path in old_by_file
                and all(vec is not None for _, vec in old_by_file[rel_path])
            ):
                new_files_meta[rel_path] = {"sha256": sha, "mtime_ns": mtime_ns}
                reused_chunks.extend(old_by_file[rel_path])
                unchanged_files += 1
                continue

            changed_files += 1
            text = file_path.read_text(encoding="utf-8", errors="replace")
            file_chunks = chunk_markdown(text, rel_path)
            new_files_meta[rel_path] = {"sha256": sha, "mtime_ns": mtime_ns}
            pending_chunks.extend(file_chunks)

        # Embed only pending chunks
        embedded_pairs: list[tuple[KBChunk, np.ndarray | None]] = []
        embed_mode = "hybrid"
        if pending_chunks:
            texts = [f"{c.title} | {c.heading}\n{c.text}" for c in pending_chunks]
            vecs: list[list[float]] = []
            batch_size = 16
            failed = False
            for start in range(0, len(texts), batch_size):
                batch = texts[start : start + batch_size]
                res = self.embed_client.embed(batch, is_query=False)
                if res is None or len(res) != len(batch):
                    failed = True
                    break
                vecs.extend(res)
            if failed:
                embed_mode = "keyword_fallback"
                embedded_pairs = [(c, None) for c in pending_chunks]
            else:
                for chunk, vec in zip(pending_chunks, vecs, strict=True):
                    embedded_pairs.append((chunk, np.asarray(vec, dtype=np.float32)))
        elif reused_chunks and any(vec is None for _, vec in reused_chunks):
            embed_mode = "keyword_fallback"

        all_pairs = reused_chunks + embedded_pairs
        all_chunks = [c for c, _ in all_pairs]

        # Persist chunk metadata
        self._chunks_path(mount.name).write_text(
            json.dumps([c.model_dump() for c in all_chunks], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # Persist vector matrix + FAISS index if all vectors are available and matching dim
        dims = {int(v.shape[0]) for _, v in all_pairs if v is not None and v.ndim == 1}
        valid_vectors = (
            bool(all_pairs)
            and all(v is not None for _, v in all_pairs)
            and len(dims) == 1
        )
        embed_dim = next(iter(dims)) if valid_vectors else 0

        if valid_vectors:
            mat = _normalize_rows(
                np.vstack([v for _, v in all_pairs if v is not None]).astype(np.float32)
            )
            np.save(vp, mat)
            if self.use_faiss and faiss is not None:
                index = faiss.IndexFlatIP(embed_dim)
                index.add(mat)
                faiss.write_index(index, str(self._faiss_path(mount.name)))
            elif self._faiss_path(mount.name).exists():
                self._faiss_path(mount.name).unlink()
        else:
            embed_mode = "keyword_fallback"
            if vp.exists():
                vp.unlink()
            if self._faiss_path(mount.name).exists():
                self._faiss_path(mount.name).unlink()

        manifest_out = {
            "mount": mount.name,
            "embed_dim": embed_dim,
            "mode": embed_mode,
            "backend": "faiss" if (valid_vectors and self.use_faiss) else "numpy" if valid_vectors else "keyword",
            "files": new_files_meta,
        }
        self._manifest_path(mount.name).write_text(
            json.dumps(manifest_out, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        return {
            "ok": True,
            "mount": mount.name,
            "indexed_files": len(md_files),
            "changed_files": changed_files,
            "unchanged_files": unchanged_files,
            "chunks": len(all_chunks),
            "embed_dim": embed_dim,
            "mode": embed_mode,
            "backend": manifest_out["backend"],
        }

    def semantic_search(
        self,
        mount: KBMountConfig,
        query: str,
        *,
        top_k: int = 10,
    ) -> list[tuple[KBChunk, float]] | None:
        """Search vector index using `embed_client`. Returns None if offline or index missing."""
        if not query.strip():
            return []
        vp = self._vectors_path(mount.name)
        chunks = self.load_chunks(mount.name)
        if not chunks or not vp.is_file():
            return None

        q_vecs = self.embed_client.embed([query], is_query=True)
        if not q_vecs:
            return None

        q_mat = _normalize_rows(np.asarray([q_vecs[0]], dtype=np.float32))
        k = min(max(1, top_k), len(chunks))

        fp = self._faiss_path(mount.name)
        if self.use_faiss and faiss is not None and fp.is_file():
            try:
                index = faiss.read_index(str(fp))
                if index.d == q_mat.shape[1] and index.ntotal == len(chunks):
                    scores, indices = index.search(q_mat, k)
                    hits: list[tuple[KBChunk, float]] = []
                    for score, idx in zip(scores[0], indices[0], strict=True):
                        if 0 <= idx < len(chunks):
                            hits.append((chunks[int(idx)], float(score)))
                    return hits
            except (OSError, RuntimeError, ValueError) as exc:
                logger.debug("FAISS search fallback to numpy for %s: %s", mount.name, exc)

        # Pure numpy cosine fallback
        try:
            mat = np.load(vp).astype(np.float32)
        except (OSError, ValueError):
            return None
        if mat.ndim != 2 or mat.shape[0] != len(chunks) or mat.shape[1] != q_mat.shape[1]:
            return None
        sims = (mat @ q_mat[0]).astype(float)
        top_indices = np.argsort(-sims)[:k]
        return [(chunks[int(i)], float(sims[int(i)])) for i in top_indices]
