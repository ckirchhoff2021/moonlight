"""Moonlight Knowledge Base subsystem (Obsidian 4-layer retrieval, FAISS/numpy index, daily journal)."""

from moonlight.knowledge.indexer import EmbeddingClient, HTTPEmbeddingClient, KBChunk, KBIndexer
from moonlight.knowledge.journal import append_daily, rename_note, write_note
from moonlight.knowledge.vault import KnowledgeEngine

__all__ = [
    "EmbeddingClient",
    "HTTPEmbeddingClient",
    "KBChunk",
    "KBIndexer",
    "KnowledgeEngine",
    "append_daily",
    "rename_note",
    "write_note",
]
