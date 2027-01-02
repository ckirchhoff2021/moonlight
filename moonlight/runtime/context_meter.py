"""Session context-window token estimation, active-window slicing after /compact, and compaction alerts."""

from __future__ import annotations

import json
import math
import re
from typing import Any

COMPACT_MARKER = "[COMPACT SUMMARY]"
DEFAULT_KEEP_RECENT = 4
WARNING_RATIO = 0.65
CRITICAL_RATIO = 0.80
VISION_IMAGE_TOKEN_ESTIMATE = 1_024
MAX_TOOL_DISPLAY_CHARS = 32_768

_DATA_URI_BASE64_RE = re.compile(
    r"data:(image|audio|video)/([a-z0-9.+-]+);base64,[A-Za-z0-9+/=\s]{128,}",
    re.IGNORECASE,
)
_DICT_BASE64_RE = re.compile(
    r"""(['"]base64['"]\s*:\s*['"])([A-Za-z0-9+/=\s]{256,})(['"])""",
)


def parse_context_window_value(raw: str | int | None) -> int | None:
    """Parse context window specs such as `1000000`, `1M`, `200K`, `128k`."""
    if raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw >= 1024 else None
    text = str(raw).strip().lower().replace(",", "").replace("_", "")
    if not text:
        return None
    mult = 1
    if text.endswith("m"):
        mult = 1_000_000
        text = text[:-1].strip()
    elif text.endswith("k"):
        mult = 1_000
        text = text[:-1].strip()
    try:
        val = int(float(text) * mult)
    except ValueError:
        return None
    return val if val >= 1024 else None


def sanitize_base64_for_display(
    text: str,
    *,
    max_chars: int = MAX_TOOL_DISPLAY_CHARS,
) -> str:
    """Strip inline base64 media payloads from display/DB strings and cap length."""
    if not text:
        return ""
    cleaned = text
    if ";base64," in cleaned:
        def _repl_uri(m: re.Match[str]) -> str:
            kind = m.group(1).lower()
            subtype = m.group(2).lower()
            approx_kb = max(1, (len(m.group(0)) * 3) // 4096)
            return f"[{kind}/{subtype} base64 omitted (~{approx_kb} KB)]"

        cleaned = _DATA_URI_BASE64_RE.sub(_repl_uri, cleaned)

    if "base64" in cleaned:
        def _repl_dict(m: re.Match[str]) -> str:
            approx_kb = max(1, (len(m.group(2)) * 3) // 4096)
            return f"{m.group(1)}<base64 omitted: ~{approx_kb} KB>{m.group(3)}"

        cleaned = _DICT_BASE64_RE.sub(_repl_dict, cleaned)

    if max_chars > 0 and len(cleaned) > max_chars:
        omitted = len(cleaned) - max_chars
        head = max_chars - 2048 if max_chars > 4096 else max_chars
        tail = max_chars - head
        if tail > 0:
            cleaned = (
                f"{cleaned[:head]}\n\n... [output truncated: {omitted:,} chars omitted] ...\n\n"
                f"{cleaned[-tail:]}"
            )
        else:
            cleaned = f"{cleaned[:max_chars]}\n... [output truncated: {omitted:,} chars omitted]"
    return cleaned


def summarize_tool_content_for_display(
    content: Any,
    *,
    max_chars: int = MAX_TOOL_DISPLAY_CHARS,
) -> str:
    """Format LangChain ToolMessage content (including multimodal image blocks) safely for UI/DB."""
    if content is None:
        return ""
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(sanitize_base64_for_display(block, max_chars=max_chars))
            elif isinstance(block, dict):
                btype = str(block.get("type") or "").lower()
                if btype in {"image", "image_url"} or "base64" in block:
                    b64 = block.get("base64")
                    if not isinstance(b64, str):
                        img_url = block.get("image_url")
                        if isinstance(img_url, dict):
                            url_str = str(img_url.get("url") or "")
                        else:
                            url_str = str(img_url or "")
                        if ";base64," in url_str:
                            b64 = url_str.split(";base64,", 1)[1]
                    mime = str(block.get("mime_type") or block.get("media_type") or "image")
                    if isinstance(b64, str) and len(b64) > 64:
                        approx_kb = max(1, (len(b64) * 3) // 4096)
                        parts.append(
                            f"[Image loaded for vision model: {mime}, ~{approx_kb} KB (base64 omitted from log)]"
                        )
                    else:
                        parts.append(f"[Image block: {mime}]")
                elif btype == "text":
                    parts.append(
                        sanitize_base64_for_display(str(block.get("text") or ""), max_chars=max_chars)
                    )
                else:
                    parts.append(
                        sanitize_base64_for_display(
                            json.dumps(block, ensure_ascii=False), max_chars=max_chars
                        )
                    )
            else:
                parts.append(sanitize_base64_for_display(str(block), max_chars=max_chars))
        return sanitize_base64_for_display("\n".join(p for p in parts if p), max_chars=max_chars)
    return sanitize_base64_for_display(str(content), max_chars=max_chars)


def estimate_text_tokens(text: str | None) -> int:
    """Estimate token count for mixed ASCII / CJK text without requiring external tokenizers."""
    if not text:
        return 0
    # Avoid counting legacy inline base64 image blobs as millions of text tokens.
    media_blocks = 0
    working = text
    if ";base64," in working:
        def _count_uri(_m: re.Match[str]) -> str:
            nonlocal media_blocks
            media_blocks += 1
            return ""

        working = _DATA_URI_BASE64_RE.sub(_count_uri, working)
    if "base64" in working:
        def _count_dict(m: re.Match[str]) -> str:
            nonlocal media_blocks
            media_blocks += 1
            return f"{m.group(1)}{m.group(3)}"

        working = _DICT_BASE64_RE.sub(_count_dict, working)

    ascii_chars = 0
    non_ascii_chars = 0
    for ch in working:
        if ord(ch) < 128:
            ascii_chars += 1
        else:
            non_ascii_chars += 1
    return math.ceil(ascii_chars / 4.0 + non_ascii_chars / 1.5) + (
        media_blocks * VISION_IMAGE_TOKEN_ESTIMATE
    )


def infer_context_limit(model_id: str | None) -> int:
    """Infer context window limit (in tokens) from a model or provider/model identifier."""
    m = (model_id or "").strip().lower()
    if not m:
        return 128_000
    # Local MLX Qwen3.5 (4B / 9B) configured for 32K unified memory budget
    if "local_qwen" in m or "qwen35" in m or "qwen3.5" in m:
        return 32_768
    # 1M-context frontier models (Seed 2.x, DeepSeek V4, Kimi K3, Gemini 1.5/2.x, GPT-4.1)
    if any(
        k in m
        for k in (
            "seed_2",
            "seed-2",
            "seed2",
            "deepseek_v4",
            "deepseek-v4",
            "deepseek4",
            "kimi_k3",
            "kimi-k3",
            "kimi3",
            "gemini-2.5",
            "gemini-2.0",
            "gemini-1.5",
            "gpt-4.1",
            "1m",
        )
    ):
        return 1_000_000
    if "gemini" in m or "claude" in m:
        return 200_000
    if any(k in m for k in ("gpt-5", "o3", "o4")):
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
