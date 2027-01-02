"""Session context-window token estimation, active-window slicing after /compact, and compaction alerts."""

from __future__ import annotations

import json
import math
from typing import Any

COMPACT_MARKER = "[COMPACT SUMMARY]"
DEFAULT_KEEP_RECENT = 4
WARNING_RATIO = 0.65
CRITICAL_RATIO = 0.80


def estimate_text_tokens(text: str | None) -> int:
    """Estimate token count for mixed ASCII / CJK text without requiring external tokenizers."""
    if not text:
        return 0
    ascii_chars = 0
    non_ascii_chars = 0
    for ch in text:
        if ord(ch) < 128:
            ascii_chars += 1
        else:
            non_ascii_chars += 1
    return math.ceil(ascii_chars / 4.0 + non_ascii_chars / 1.5)


def infer_context_limit(model_id: str | None) -> int:
    """Infer context window limit (in tokens) from a model or provider/model identifier."""
    m = (model_id or "").strip().lower()
    if not m:
        return 128_000
    # Local MLX Qwen3.5 (4B / 9B) configured for 32K unified memory budget
    if "local_qwen" in m or "qwen35" in m or "qwen3.5" in m:
        return 32_768
    if "gemini" in m or "claude" in m:
        return 200_000
    if any(k in m for k in ("gpt-5", "gpt-4.1", "o3", "o4")):
        return 200_000
    if any(k in m for k in ("deepseek", "doubao", "seed", "gpt-4o", "kimi", "glm", "qwen")):
        return 128_000
    return 128_000


def _msg_role(msg: Any) -> str:
    if isinstance(msg, dict):
        return str(msg.get("role") or "")
    return str(getattr(msg, "role", "") or "")


def _msg_content(msg: Any) -> str:
    if isinstance(msg, dict):
        return str(msg.get("content") or "")
    return str(getattr(msg, "content", "") or "")


def _msg_tool_calls(msg: Any) -> list[Any]:
    if isinstance(msg, dict):
        raw = msg.get("tool_calls")
    else:
        raw = getattr(msg, "tool_calls", None)
    return list(raw) if isinstance(raw, list) else []


def is_compact_summary_message(msg: Any) -> bool:
    return _msg_role(msg) == "system" and _msg_content(msg).lstrip().startswith(COMPACT_MARKER)


def slice_active_context_messages(
    messages: list[Any],
    *,
    keep_recent: int = DEFAULT_KEEP_RECENT,
) -> tuple[list[Any], int]:
    """Return `(active_messages, compacted_times)` respecting the latest `[COMPACT SUMMARY]` marker.

    When `/compact` appends a `[COMPACT SUMMARY]` system message, older messages prior to the
    most recent `keep_recent` non-summary messages before that marker are considered compacted.
    """
    compact_indices = [i for i, m in enumerate(messages) if is_compact_summary_message(m)]
    compacted_times = len(compact_indices)
    if not compact_indices:
        return list(messages), 0

    last_idx = compact_indices[-1]
    before = [m for m in messages[:last_idx] if not is_compact_summary_message(m)]
    kept_before = before[-keep_recent:] if keep_recent > 0 else []
    after = messages[last_idx + 1 :]
    active = [messages[last_idx], *kept_before, *after]
    return active, compacted_times


def compute_session_context_stats(
    messages: list[Any],
    *,
    system_prompt: str = "",
    model_id: str | None = None,
    cumulative_tokens: dict[str, int] | None = None,
    context_limit_override: int | None = None,
) -> dict[str, Any]:
    """Compute current active context-window token usage and compaction recommendations."""
    active_messages, compacted_times = slice_active_context_messages(messages)

    system_tokens = estimate_text_tokens(system_prompt) + 32
    messages_tokens = 0
    tool_outputs_tokens = 0

    for msg in active_messages:
        role = _msg_role(msg)
        if role not in {"user", "assistant", "system", "tool"}:
            continue
        messages_tokens += 6 + estimate_text_tokens(_msg_content(msg))
        tool_calls = _msg_tool_calls(msg)
        if tool_calls:
            try:
                tc_blob = json.dumps(tool_calls, ensure_ascii=False)
            except TypeError:
                tc_blob = str(tool_calls)
            tool_outputs_tokens += estimate_text_tokens(tc_blob)

    context_tokens = system_tokens + messages_tokens + tool_outputs_tokens
    context_limit = (
        max(1024, int(context_limit_override))
        if context_limit_override is not None
        else infer_context_limit(model_id)
    )
    usage_ratio = min(1.0, context_tokens / float(context_limit))
    usage_pct = round(usage_ratio * 100.0, 1)

    if usage_ratio >= CRITICAL_RATIO:
        status = "critical"
    elif usage_ratio >= WARNING_RATIO:
        status = "warning"
    else:
        status = "ok"

    non_summary_active = [m for m in active_messages if not is_compact_summary_message(m)]
    should_compact = status in {"warning", "critical"} and len(non_summary_active) >= 4

    cum = cumulative_tokens or {}
    return {
        "context_tokens": context_tokens,
        "context_limit": context_limit,
        "usage_ratio": round(usage_ratio, 4),
        "usage_pct": usage_pct,
        "status": status,
        "should_compact": should_compact,
        "warning_threshold_pct": int(WARNING_RATIO * 100),
        "critical_threshold_pct": int(CRITICAL_RATIO * 100),
        "message_count": len(messages),
        "active_message_count": len(active_messages),
        "compacted_times": compacted_times,
        "model_id": model_id or "",
        "breakdown": {
            "system_tokens": system_tokens,
            "messages_tokens": messages_tokens,
            "tool_outputs_tokens": tool_outputs_tokens,
        },
        "cumulative_tokens": {
            "prompt_tokens": int(cum.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(cum.get("completion_tokens", 0) or 0),
            "total_tokens": int(cum.get("total_tokens", 0) or 0),
        },
    }
