"""4-layer progressive retrieval engine for Obsidian & local Markdown knowledge bases."""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import yaml

from moonlight.config import (
    KBMountConfig,
    MoonlightConfig,
    MoonlightPaths,
    load_config,
    save_config,
)
from moonlight.knowledge.indexer import (
    SKIP_DIRS,
    EmbeddingClient,
    KBChunk,
    KBIndexer,
    _iter_vault_markdown,
)

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\]]+)\]\]")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+")


def _json_safe_yaml(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _json_safe_yaml(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe_yaml(item) for item in obj]
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    return obj


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Extract YAML frontmatter dict and remaining body text safely."""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    raw_yaml = match.group(1)
    body = text[match.end() :]
    try:
        parsed = yaml.safe_load(raw_yaml)
        if isinstance(parsed, dict):
            return _json_safe_yaml(parsed), body
    except yaml.YAMLError:
        pass
    return {}, body


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for chunk in _TOKEN_RE.findall(text.lower()):
        if re.match(r"^[\u4e00-\u9fff]+$", chunk):
            # Include both full CJK run and 2-char bigrams/unigrams for robust matching
            tokens.append(chunk)
            if len(chunk) > 1:
                tokens.extend(chunk[i : i + 2] for i in range(len(chunk) - 1))
            tokens.extend(list(chunk))
        else:
            tokens.append(chunk)
    return tokens


def _extract_title(frontmatter: dict[str, Any], text: str, rel_path: str) -> str:
    title = frontmatter.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return Path(rel_path).stem


def _safe_resolve_inside(root: Path, rel_path: str) -> Path:
    cleaned = rel_path.strip().lstrip("/")
    candidate = (root / cleaned).resolve()
    resolved_root = root.resolve()
    if candidate != resolved_root and not candidate.is_relative_to(resolved_root):
        raise PermissionError(f"Path escapes KB mount root: {rel_path}")
    return candidate


_ALLOWED_KB_ASSET_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".svg",
    ".bmp",
    ".ico",
    ".avif",
    ".mp4",
    ".webm",
    ".mov",
    ".mp3",
    ".wav",
    ".m4a",
    ".ogg",
    ".flac",
    ".pdf",
}


class KnowledgeEngine:
    """Obsidian-compatible 4-layer progressive knowledge retrieval & multi-vault manager."""

    def __init__(
        self,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
        indexer: KBIndexer | None = None,
        embed_client: EmbeddingClient | None = None,
    ) -> None:
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self.indexer = indexer or KBIndexer(paths=self.paths, embed_client=embed_client)

    def list_mounts(self) -> list[KBMountConfig]:
        return list(self.config.kb_mounts)

    def get_mount(self, name: str | None = None) -> KBMountConfig:
        mounts = self.config.kb_mounts
        if not mounts:
            raise ValueError("No knowledge base mounts configured")
        if name:
            for m in mounts:
                if m.name == name:
                    return m
            raise KeyError(f"Knowledge base mount not found: {name}")
        for m in mounts:
            if m.is_default:
                return m
        return mounts[0]

    def add_mount(self, mount: KBMountConfig, *, persist: bool = True) -> KBMountConfig:
        mounts = [m for m in self.config.kb_mounts if m.name != mount.name]
        if mount.is_default:
            mounts = [m.model_copy(update={"is_default": False}) for m in mounts]
        mounts.append(mount)
        self.config.kb_mounts = mounts
        if persist:
            save_config(self.config, paths=self.paths)
        return mount

    def _mount_root(self, mount_name: str | None = None) -> tuple[KBMountConfig, Path]:
        mount = self.get_mount(mount_name)
        return mount, Path(mount.path).expanduser().resolve()

    # ------------------------------------------------------------------
    # L1: Locate (Index + Frontmatter only, never loads full bodies)
    # ------------------------------------------------------------------

    def get_index(self, mount_name: str | None = None) -> dict[str, Any]:
        """Return index markdown (`research/索引.md`) and lightweight note metadata."""
        mount, root = self._mount_root(mount_name)
        index_path = _safe_resolve_inside(root, mount.index_file)
        index_md = ""
        if index_path.is_file():
            index_md = index_path.read_text(encoding="utf-8", errors="replace")

        notes: list[dict[str, Any]] = []
        for md_path in _iter_vault_markdown(root):
            rel = md_path.relative_to(root).as_posix()
            # Read only top 2KB for frontmatter + first heading (L1 lightweight scan)
            with md_path.open("r", encoding="utf-8", errors="replace") as f:
                head = f.read(2048)
            fm, _ = parse_frontmatter(head)
            title = _extract_title(fm, head, rel)
            tags = fm.get("tags") or []
            if isinstance(tags, str):
                tags = [tags]
            section = "research" if rel.startswith("research/") else "daily" if rel.startswith("daily/") else "other"
            notes.append(
                {
                    "path": rel,
                    "title": title,
                    "category": str(fm.get("category", "")),
                    "tags": [str(t) for t in tags] if isinstance(tags, list) else [],
                    "date": str(fm.get("date", "")),
                    "summary": str(fm.get("summary", "")),
                    "images": int(fm.get("images", 0) or 0),
                    "section": section,
                }
            )
        return {
            "mount": mount.name,
            "path": str(root),
            "index_markdown": index_md,
            "notes": notes,
        }

    def locate(
        self,
        query: str = "",
        *,
        mount_name: str | None = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        """L1 Progressive Retrieval: locate candidate notes from index & frontmatter only."""
        idx = self.get_index(mount_name)
        notes = idx["notes"]
        if not query.strip():
            return {
                "mount": idx["mount"],
                "index_markdown": idx["index_markdown"],
                "candidates": notes[:top_k],
            }

        q_lower = query.strip().lower()
        q_tokens = set(_tokenize(query))
        index_lower = idx["index_markdown"].lower()

        scored: list[tuple[float, dict[str, Any]]] = []
        for note in notes:
            # Skip index file itself unless explicitly queried
            if note["path"] == self.get_mount(mount_name).index_file and "索引" not in query:
                continue
            haystack = " ".join(
                [
                    note["title"],
                    note["category"],
                    " ".join(note["tags"]),
                    note["summary"],
                    note["path"],
                ]
            ).lower()
            score = 0.0
            if q_lower in haystack:
                score += 5.0
            n_tokens = set(_tokenize(haystack))
            overlap = len(q_tokens & n_tokens)
            score += overlap * 1.5
            # Boost if mentioned in research/索引.md near query terms
            stem = Path(note["path"]).stem.lower()
            if stem in index_lower and q_lower in index_lower:
                score += 0.5
            if score > 0:
                scored.append((score, note))

        scored.sort(key=lambda pair: (-pair[0], pair[1]["path"]))
        candidates = [
            {**note, "score": round(score, 4)} for score, note in scored[: max(1, top_k)]
        ]
        return {
            "mount": idx["mount"],
            "index_markdown": idx["index_markdown"],
            "candidates": candidates,
        }

    # ------------------------------------------------------------------
    # L2: Outline & Hybrid Search (Keyword/BM25 + optional :8104 FAISS)
    # ------------------------------------------------------------------

    def outline(self, rel_path: str, *, mount_name: str | None = None) -> list[dict[str, Any]]:
        """Extract heading hierarchy with 1-indexed line ranges for L2 navigation."""
        _, root = self._mount_root(mount_name)
        file_path = _safe_resolve_inside(root, rel_path)
        if not file_path.is_file():
            raise FileNotFoundError(f"Note not found: {rel_path}")
        lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        headings: list[dict[str, Any]] = []
        for idx, line in enumerate(lines, start=1):
            m = _HEADING_RE.match(line)
            if m:
                headings.append(
                    {
                        "level": len(m.group(1)),
                        "title": m.group(2).strip(),
                        "start_line": idx,
                        "end_line": len(lines),
                    }
                )
        for i in range(len(headings) - 1):
            headings[i]["end_line"] = headings[i + 1]["start_line"] - 1
        return headings

    def reindex(self, mount_name: str | None = None, *, force: bool = False) -> dict[str, Any]:
        mount = self.get_mount(mount_name)
        return self.indexer.reindex(mount, force=force)

    def _keyword_search_chunks(
        self,
        root: Path,
        query: str,
        *,
        top_k: int = 10,
    ) -> list[tuple[KBChunk, float]]:
        chunks = self.indexer.load_chunks(self._find_mount_name_for_root(root))
        if not chunks:
            # Build transient in-memory chunks without writing to disk when index hasn't been built
            from moonlight.knowledge.indexer import chunk_markdown

            chunks = []
            for md_path in _iter_vault_markdown(root):
                rel = md_path.relative_to(root).as_posix()
                chunks.extend(chunk_markdown(md_path.read_text(encoding="utf-8", errors="replace"), rel))

        if not chunks:
            return []

        q_lower = query.strip().lower()
        q_tokens = _tokenize(query)
        if not q_tokens:
            return []

        # BM25-like scoring across chunks
        doc_freqs: dict[str, int] = {}
        chunk_tokens: list[list[str]] = []
        for ch in chunks:
            toks = _tokenize(f"{ch.title} {ch.heading} {ch.text}")
            chunk_tokens.append(toks)
            for t in set(toks):
                doc_freqs[t] = doc_freqs.get(t, 0) + 1

        n_docs = len(chunks)
        avg_len = max(1.0, sum(len(t) for t in chunk_tokens) / n_docs)
        k1 = 1.5
        b = 0.75

        scored: list[tuple[KBChunk, float]] = []
        for ch, toks in zip(chunks, chunk_tokens, strict=True):
            if not toks:
                continue
            tf_map: dict[str, int] = {}
            for t in toks:
                tf_map[t] = tf_map.get(t, 0) + 1
            score = 0.0
            dl = len(toks)
            for qt in set(q_tokens):
                tf = tf_map.get(qt, 0)
                if tf == 0:
                    continue
                df = doc_freqs.get(qt, 1)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                denom = tf + k1 * (1.0 - b + b * (dl / avg_len))
                score += idf * (tf * (k1 + 1.0)) / denom

            if q_lower in ch.text.lower() or q_lower in ch.heading.lower() or q_lower in ch.title.lower():
                score += 2.0
            if score > 0:
                scored.append((ch, score))

        scored.sort(key=lambda pair: (-pair[1], pair[0].path, pair[0].start_line))
        return scored[: max(1, top_k)]

    def _find_mount_name_for_root(self, root: Path) -> str:
        for m in self.config.kb_mounts:
            if Path(m.path).expanduser().resolve() == root.resolve():
                return m.name
        return self.get_mount().name

    def search(
        self,
        query: str,
        *,
        mount_name: str | None = None,
        top_k: int = 10,
    ) -> dict[str, Any]:
        """L2 Hybrid Search: keyword/BM25 + optional :8104 semantic FAISS search.

        Never auto-starts :8104 when stopped; degrades cleanly to `mode="keyword_fallback"`.
        """
        mount, root = self._mount_root(mount_name)
        kw_hits = self._keyword_search_chunks(root, query, top_k=top_k * 2)
        sem_hits = self.indexer.semantic_search(mount, query, top_k=top_k * 2)

        if sem_hits is None:
            mode = "keyword_fallback"
            combined: list[dict[str, Any]] = []
            for ch, score in kw_hits[:top_k]:
                combined.append(
                    {
                        "path": ch.path,
                        "title": ch.title,
                        "score": round(score, 4),
                        "heading": ch.heading,
                        "start_line": ch.start_line,
                        "end_line": ch.end_line,
                        "snippet": ch.text[:320],
                        "mode": mode,
                    }
                )
            return {"mount": mount.name, "mode": mode, "hits": combined}

        mode = "hybrid"
        # Reciprocal Rank Fusion + normalized score blend
        merged: dict[str, dict[str, Any]] = {}
        max_kw = max((s for _, s in kw_hits), default=1.0) or 1.0

        for rank, (ch, score) in enumerate(kw_hits):
            entry = merged.setdefault(
                ch.chunk_id,
                {
                    "path": ch.path,
                    "title": ch.title,
                    "heading": ch.heading,
                    "start_line": ch.start_line,
                    "end_line": ch.end_line,
                    "snippet": ch.text[:320],
                    "score": 0.0,
                    "mode": mode,
                },
            )
            entry["score"] += 0.45 * (score / max_kw) + 1.0 / (60.0 + rank + 1)

        for rank, (ch, sim) in enumerate(sem_hits):
            entry = merged.setdefault(
                ch.chunk_id,
                {
                    "path": ch.path,
                    "title": ch.title,
                    "heading": ch.heading,
                    "start_line": ch.start_line,
                    "end_line": ch.end_line,
                    "snippet": ch.text[:320],
                    "score": 0.0,
                    "mode": mode,
                },
            )
            entry["score"] += 0.55 * max(0.0, sim) + 1.0 / (60.0 + rank + 1)

        ranked = sorted(merged.values(), key=lambda x: (-x["score"], x["path"], x["start_line"]))
        for item in ranked:
            item["score"] = round(float(item["score"]), 4)
        return {"mount": mount.name, "mode": mode, "hits": ranked[:top_k]}

    # ------------------------------------------------------------------
    # L3: Read Section (Line slice or Heading slice only)
    # ------------------------------------------------------------------

    def read_section(
        self,
        rel_path: str,
        *,
        start_line: int | None = None,
        end_line: int | None = None,
        heading: str | None = None,
        mount_name: str | None = None,
    ) -> dict[str, Any]:
        """L3 Progressive Retrieval: read only requested line slice or matched heading section."""
        mount, root = self._mount_root(mount_name)
        file_path = _safe_resolve_inside(root, rel_path)
        if not file_path.is_file():
            raise FileNotFoundError(f"Note not found: {rel_path}")

        full_text = file_path.read_text(encoding="utf-8", errors="replace")
        fm, _ = parse_frontmatter(full_text)
        title = _extract_title(fm, full_text, rel_path)
        lines = full_text.splitlines()
        total_lines = len(lines)

        resolved_start = 1
        resolved_end = total_lines
        matched_heading = heading or ""

        if heading:
            headings = self.outline(rel_path, mount_name=mount.name)
            q = heading.strip().lower()
            exact = [h for h in headings if h["title"].lower() == q]
            partial = [h for h in headings if q in h["title"].lower()]
            target = (exact or partial or [None])[0]
            if target is None:
                raise KeyError(f"Heading {heading!r} not found in {rel_path}")
            resolved_start = target["start_line"]
            resolved_end = target["end_line"]
            matched_heading = target["title"]
        else:
            if start_line is not None:
                resolved_start = max(1, int(start_line))
            if end_line is not None:
                resolved_end = min(total_lines, int(end_line))
            resolved_end = max(resolved_end, resolved_start)

        slice_lines = lines[resolved_start - 1 : resolved_end]
        return {
            "mount": mount.name,
            "path": file_path.relative_to(root).as_posix(),
            "title": title,
            "heading": matched_heading,
            "start_line": resolved_start,
            "end_line": resolved_end,
            "total_lines": total_lines,
            "frontmatter": fm,
            "content": "\n".join(slice_lines),
        }

    # ------------------------------------------------------------------
    # L4: Follow Links ([[wikilinks]] + Formula vs Diagram images)
    # ------------------------------------------------------------------

    def follow_links(
        self,
        rel_path: str,
        *,
        mount_name: str | None = None,
    ) -> dict[str, Any]:
        """L4 Progressive Retrieval: resolve `[[wikilinks]]` and classify image links."""
        mount, root = self._mount_root(mount_name)
        file_path = _safe_resolve_inside(root, rel_path)
        if not file_path.is_file():
            raise FileNotFoundError(f"Note not found: {rel_path}")

        text = file_path.read_text(encoding="utf-8", errors="replace")
        all_md = _iter_vault_markdown(root)
        rel_set = {p.relative_to(root).as_posix() for p in all_md}
        stem_map: dict[str, list[str]] = {}
        for rel in rel_set:
            stem_map.setdefault(Path(rel).stem, []).append(rel)

        wikilinks: list[dict[str, Any]] = []
        seen_wiki: set[str] = set()
        for m in _WIKILINK_RE.finditer(text):
            raw = m.group(1).strip()
            if raw in seen_wiki:
                continue
            seen_wiki.add(raw)
            target_part, _, alias = raw.partition("|")
            note_part, _, anchor = target_part.partition("#")
            note_part = note_part.strip()
            resolved_path: str | None = None
            if note_part:
                cand_md = note_part if note_part.endswith((".md", ".base")) else f"{note_part}.md"
                if cand_md in rel_set or (root / cand_md).is_file():
                    resolved_path = cand_md
                elif note_part in stem_map:
                    resolved_path = stem_map[note_part][0]
            wikilinks.append(
                {
                    "raw": raw,
                    "target": note_part,
                    "anchor": anchor.strip(),
                    "alias": alias.strip(),
                    "resolved_path": resolved_path,
                    "exists": resolved_path is not None,
                }
            )

        formulas: list[dict[str, Any]] = []
        diagrams: list[dict[str, Any]] = []
        note_dir = file_path.parent
        for m in _IMAGE_RE.finditer(text):
            alt = m.group(1).strip()
            src = m.group(2).strip()
            is_formula = alt.lower().startswith("formula")
            resolved_img = (note_dir / src).resolve()
            img_rel = (
                resolved_img.relative_to(root).as_posix()
                if resolved_img.is_relative_to(root)
                else src
            )
            item = {
                "alt": alt,
                "src": src,
                "resolved_path": img_rel,
                "exists": resolved_img.is_file(),
                "kind": "formula" if is_formula else "diagram",
            }
            if is_formula:
                formulas.append(item)
            else:
                diagrams.append(item)

        return {
            "mount": mount.name,
            "path": file_path.relative_to(root).as_posix(),
            "wikilinks": wikilinks,
            "formulas": formulas,
            "diagrams": diagrams,
            "skip_dirs": sorted(SKIP_DIRS),
        }

    def resolve_asset(
        self,
        asset_path: str,
        *,
        note_path: str | None = None,
        mount_name: str | None = None,
    ) -> Path:
        """Resolve an image/media asset referenced inside an Obsidian note safely within the vault."""
        _, root = self._mount_root(mount_name)
        if "\x00" in asset_path or (note_path and "\x00" in note_path):
            raise ValueError("Asset path must not contain null bytes")

        cleaned = unquote(asset_path).strip().removeprefix("file://")
        # Strip optional Obsidian anchor/query suffix
        cleaned = cleaned.split("#", 1)[0].split("?", 1)[0].strip()
        if not cleaned:
            raise FileNotFoundError("Empty asset path")

        def _validate_asset(cand: Path) -> Path:
            resolved = cand.resolve()
            if resolved != root and not resolved.is_relative_to(root):
                raise PermissionError(f"Asset path escapes KB mount root: {asset_path}")
            name_lower = resolved.name.lower()
            if name_lower == ".env" or name_lower.startswith(".env."):
                raise PermissionError("Forbidden: sensitive .env file access denied")
            if resolved.suffix.lower() not in _ALLOWED_KB_ASSET_EXTS:
                raise PermissionError(
                    f"Forbidden: unsupported KB asset type '{resolved.suffix.lower()}'"
                )
            return resolved

        candidates: list[Path] = []
        raw_p = Path(cleaned)
        if raw_p.is_absolute():
            candidates.append(raw_p)
        else:
            # 1. Resolve relative to current note's folder (standard Markdown & Obsidian)
            if note_path and note_path.strip():
                note_file = _safe_resolve_inside(root, note_path.strip())
                candidates.append(note_file.parent / cleaned)
            # 2. Resolve relative to vault root
            candidates.append(root / cleaned.lstrip("/"))

        for cand in candidates:
            resolved = cand.resolve()
            if resolved != root and not resolved.is_relative_to(root):
                raise PermissionError(f"Asset path escapes KB mount root: {asset_path}")
            if resolved.is_file():
                return _validate_asset(resolved)

        # 3. Obsidian shortest-path wikilink fallback (search by basename inside vault)
        target_name = Path(cleaned).name
        if target_name and Path(target_name).suffix.lower() in _ALLOWED_KB_ASSET_EXTS:
            note_parent = (
                _safe_resolve_inside(root, note_path.strip()).parent
                if note_path and note_path.strip()
                else root
            )
            matches: list[Path] = []
            for p in root.rglob(target_name):
                if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
                    continue
                if p.is_file():
                    matches.append(p)
            if matches:
                # Prefer an asset sharing the longest common path with the current note
                matches.sort(
                    key=lambda m: (
                        0 if m.is_relative_to(note_parent) else 1,
                        len(m.parts),
                    )
                )
                return _validate_asset(matches[0])

        raise FileNotFoundError(f"KB asset not found: {asset_path}")
