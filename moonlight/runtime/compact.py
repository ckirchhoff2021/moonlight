"""Conversation /compact summarization via `lite` role with deterministic extractive fallback."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from moonlight.config import MoonlightConfig, MoonlightPaths, redact_secrets
from moonlight.runtime.native_engine import HttpxLLMClient, LLMClient
from moonlight.runtime.router import AllRoutesFailedError, ModelRouter, ResolvedTarget
from moonlight.storage.db import Storage

logger = logging.getLogger(__name__)

COMPACT_SYSTEM_PROMPT = (
    "Summarize the older conversation turns concisely for an AI coding/research assistant. "
    "Preserve user goals, file paths, decisions, errors encountered, and pending next steps."
)


@dataclass(slots=True)
class CompactResult:
    summary: str
    compacted_count: int
    kept_messages: list[dict[str, Any]] = field(default_factory=list)
    used_llm: bool = False
    model_used: str = ""


def extractive_summarize(messages: list[dict[str, Any]], *, max_chars: int = 2400) -> str:
    """Deterministic extractive fallback when offline or no LLM is reachable."""
    if not messages:
        return "No older messages to compact."

    bullets: list[str] = []
    for msg in messages:
        role = str(msg.get("role", "user")).lower()
        content = " ".join(str(msg.get("content", "")).strip().split())
        if not content:
            tool_calls = msg.get("tool_calls") or []
            if tool_calls:
                names = ", ".join(str(tc.get("name", "")) for tc in tool_calls if isinstance(tc, dict))
                content = f"[tool calls: {names}]"
        if not content:
            continue
        snippet = content[:180] + ("..." if len(content) > 180 else "")
        bullets.append(f"- [{role}] {snippet}")

    header = f"Compacted {len(messages)} earlier message(s):"
    lines = [header]
    total = len(header)
    for bullet in bullets:
        if total + len(bullet) + 1 > max_chars:
            lines.append("- ... (additional older turns omitted)")
            break
        lines.append(bullet)
        total += len(bullet) + 1
    return "\n".join(lines)


async def compact_messages(
    messages: list[dict[str, Any]],
    *,
    config: MoonlightConfig | None = None,
    paths: MoonlightPaths | None = None,
    router: ModelRouter | None = None,
    llm_client: LLMClient | None = None,
    summarizer: Callable[[list[dict[str, Any]]], Awaitable[str]] | None = None,
    keep_recent: int = 4,
    storage: Storage | None = None,
    session_id: str | None = None,
) -> CompactResult:
    """Compact older messages into a summary while preserving the most recent `keep_recent`."""
    keep_recent = max(keep_recent, 0)

    if len(messages) <= keep_recent:
        return CompactResult(
            summary="",
            compacted_count=0,
            kept_messages=list(messages),
            used_llm=False,
        )

    split_idx = len(messages) - keep_recent if keep_recent > 0 else len(messages)
    older = list(messages[:split_idx])
    kept = list(messages[split_idx:])

    secrets = config.get_secret_values(paths=paths) if config else []
    summary_text = ""
    used_llm = False
    model_used = ""

    if summarizer is not None:
        try:
            summary_text = (await summarizer(older)).strip()
            used_llm = bool(summary_text)
            model_used = "custom"
        except (RuntimeError, ValueError, OSError, httpx.HTTPError) as exc:
            logger.warning("Custom compact summarizer failed, using extractive fallback: %s", exc)

    if not summary_text and (router is not None or config is not None):
        active_router = router or ModelRouter(config, paths=paths)  # type: ignore[arg-type]
        client = llm_client or HttpxLLMClient()
        transcript = "\n".join(
            f"{m.get('role', 'user')}: {str(m.get('content', ''))[:600]}"
            for m in older
        )
        try:
            async def _run_lite(target: ResolvedTarget) -> str:
                if target.provider.api_key_env and not target.api_key and target.provider.kind != "local_mlx":
                    raise RuntimeError(f"Missing API key {target.provider.api_key_env}")
                resp = await client.complete(
                    target=target,
                    messages=[{"role": "user", "content": transcript}],
                    tools=[],
                    system_prompt=COMPACT_SYSTEM_PROMPT,
                )
                return resp.text.strip()

            fb = await active_router.invoke_with_fallback("lite", _run_lite)
            if fb.value:
                summary_text = fb.value
                used_llm = True
                model_used = fb.target.target_id
        except (
            AllRoutesFailedError,
            httpx.HTTPError,
            RuntimeError,
            ValueError,
            KeyError,
            OSError,
        ) as exc:
            logger.info("Lite role unavailable for /compact, using extractive fallback: %s", exc)

    if not summary_text:
        summary_text = extractive_summarize(older)
        used_llm = False
        model_used = "extractive_fallback"

    summary_text = redact_secrets(summary_text, secrets)

    if storage is not None and session_id:
        storage.add_message(
            session_id,
            role="system",
            content=f"[COMPACT SUMMARY]\n{summary_text}",
        )

    return CompactResult(
        summary=summary_text,
        compacted_count=len(older),
        kept_messages=kept,
        used_llm=used_llm,
        model_used=model_used,
    )
