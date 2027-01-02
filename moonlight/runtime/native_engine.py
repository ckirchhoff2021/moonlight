"""NativeEngine — Zero-LangChain async ReAct AgentEngine using httpx adapters."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from moonlight.config import MoonlightConfig, MoonlightPaths, redact_secrets
from moonlight.events import EventBus, EventType, MoonlightEvent
from moonlight.runtime.approval import ApprovalFSM, extract_shell_command_prefix
from moonlight.runtime.engine import ApprovalDecision, EngineId, TurnContext
from moonlight.runtime.instructions import build_multimodal_user_content
from moonlight.runtime.router import ModelRouter, ResolvedTarget
from moonlight.storage.db import Storage
from moonlight.tools.registry import ToolRegistry, build_default_registry

logger = logging.getLogger(__name__)

DEFAULT_NATIVE_SYSTEM_PROMPT = (
    "You are Moonlight, a local AI agent platform for Apple Silicon.\n"
    "Use the available tools carefully, follow workspace permission rules, "
    "and respond clearly with verified results."
)

COMPACT_LOCAL_QWEN_PROMPT = (
    "You are Moonlight (local Qwen3.5 mode). Be concise, use tools directly, "
    "and state verified facts only."
)


@dataclass(slots=True)
class NativeToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(slots=True)
class NativeLLMResponse:
    text: str = ""
    thinking: str = ""
    tool_calls: list[NativeToolCall] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


class LLMClient(Protocol):
    """Injectable LLM client protocol for NativeEngine."""

    async def complete(
        self,
        *,
        target: ResolvedTarget,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_prompt: str,
    ) -> NativeLLMResponse:
        ...


def _parse_json_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            return loaded if isinstance(loaded, dict) else {"value": loaded}
        except json.JSONDecodeError:
            return {"raw": raw}
    return {}


class HttpxLLMClient:
    """Zero-LangChain httpx adapter supporting OpenAI-compat, Anthropic, and Gemini."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | httpx.BaseTransport | None = None,
        timeout_sec: float = 180.0,
    ) -> None:
        self._transport = transport
        self._timeout_sec = timeout_sec

    def _client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {"timeout": self._timeout_sec}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    async def complete(
        self,
        *,
        target: ResolvedTarget,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_prompt: str,
    ) -> NativeLLMResponse:
        kind = target.provider.kind
        async with self._client() as client:
            if kind == "anthropic":
                return await self._complete_anthropic(
                    client, target, messages, tools, system_prompt
                )
            if kind == "gemini":
                return await self._complete_gemini(
                    client, target, messages, tools, system_prompt
                )
            return await self._complete_openai(
                client, target, messages, tools, system_prompt
            )

    async def _complete_openai(
        self,
        client: httpx.AsyncClient,
        target: ResolvedTarget,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_prompt: str,
    ) -> NativeLLMResponse:
        api_messages: list[dict[str, Any]] = []
        if system_prompt:
            api_messages.append({"role": "system", "content": system_prompt})
        for msg in messages:
            role = msg.get("role", "user")
            if role == "assistant" and msg.get("tool_calls"):
                api_messages.append(
                    {
                        "role": "assistant",
                        "content": msg.get("content") or "",
                        "tool_calls": [
                            {
                                "id": tc["id"],
                                "type": "function",
                                "function": {
                                    "name": tc["name"],
                                    "arguments": json.dumps(tc.get("arguments", {}), ensure_ascii=False),
                                },
                            }
                            for tc in msg["tool_calls"]
                        ],
                    }
                )
            elif role == "tool":
                api_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg.get("tool_call_id", ""),
                        "content": str(msg.get("content", "")),
                    }
                )
            else:
                raw_content = msg.get("content", "")
                if isinstance(raw_content, list):
                    api_messages.append({"role": role, "content": raw_content})
                else:
                    api_messages.append({"role": role, "content": str(raw_content)})

        use_stream = self._transport is None
        payload: dict[str, Any] = {
            "model": target.model,
            "messages": api_messages,
            "stream": use_stream,
        }
        if use_stream:
            payload["stream_options"] = {"include_usage": True}
        if tools:
            payload["tools"] = tools

        headers = {"Content-Type": "application/json"}
        if target.api_key:
            headers["Authorization"] = f"Bearer {target.api_key}"

        if use_stream:
            return await self._complete_openai_stream(
                client, target, headers, payload
            )

        resp = await client.post(
            f"{target.base_url}/chat/completions",
            headers=headers,
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        return self._parse_openai_json(data)

    def _parse_openai_json(self, data: dict[str, Any]) -> NativeLLMResponse:
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        text = str(message.get("content") or "")
        thinking = str(message.get("reasoning_content") or "")
        parsed_calls: list[NativeToolCall] = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function") or {}
            parsed_calls.append(
                NativeToolCall(
                    id=str(tc.get("id") or uuid.uuid4().hex),
                    name=str(fn.get("name") or ""),
                    arguments=_parse_json_args(fn.get("arguments")),
                )
            )
        usage = data.get("usage") or {}
        return NativeLLMResponse(
            text=text,
            thinking=thinking,
            tool_calls=parsed_calls,
            usage={
                "prompt_tokens": int(usage.get("prompt_tokens", 0)),
                "completion_tokens": int(usage.get("completion_tokens", 0)),
                "total_tokens": int(usage.get("total_tokens", 0)),
            },
            raw=data,
        )

    async def _complete_openai_stream(
        self,
        client: httpx.AsyncClient,
        target: ResolvedTarget,
        headers: dict[str, str],
        payload: dict[str, Any],
        on_delta: Any | None = None,
    ) -> NativeLLMResponse:
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        tc_acc: dict[int, dict[str, str]] = {}
        usage_dict: dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }

        async with client.stream(
            "POST",
            f"{target.base_url}/chat/completions",
            headers=headers,
            json=payload,
        ) as resp:
            resp.raise_for_status()
            ctype = (resp.headers.get("content-type") or "").lower()
            if "text/event-stream" not in ctype:
                raw_bytes = await resp.aread()
                data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                return self._parse_openai_json(data)

            async for line in resp.aiter_lines():
                stripped = line.strip()
                if not stripped or not stripped.startswith("data:"):
                    continue
                body = stripped[5:].strip()
                if body == "[DONE]":
                    break
                try:
                    chunk = json.loads(body)
                except json.JSONDecodeError:
                    continue
                if isinstance(chunk.get("usage"), dict):
                    u = chunk["usage"]
                    usage_dict["prompt_tokens"] = int(u.get("prompt_tokens") or usage_dict["prompt_tokens"])
                    usage_dict["completion_tokens"] = int(u.get("completion_tokens") or usage_dict["completion_tokens"])
                    usage_dict["total_tokens"] = int(
                        u.get("total_tokens")
                        or (usage_dict["prompt_tokens"] + usage_dict["completion_tokens"])
                    )
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                r_delta = delta.get("reasoning_content")
                if isinstance(r_delta, str) and r_delta:
                    thinking_parts.append(r_delta)
                    if on_delta is not None:
                        await on_delta("thinking", r_delta)
                c_delta = delta.get("content")
                if isinstance(c_delta, str) and c_delta:
                    text_parts.append(c_delta)
                    if on_delta is not None:
                        await on_delta("text", c_delta)
                for tc_chunk in delta.get("tool_calls") or []:
                    idx = int(tc_chunk.get("index", 0))
                    entry = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc_chunk.get("id"):
                        entry["id"] = str(tc_chunk["id"])
                    fn = tc_chunk.get("function") or {}
                    if fn.get("name"):
                        entry["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        entry["arguments"] += str(fn["arguments"])

        parsed_calls = [
            NativeToolCall(
                id=entry["id"] or uuid.uuid4().hex,
                name=entry["name"],
                arguments=_parse_json_args(entry["arguments"]),
            )
            for _, entry in sorted(tc_acc.items())
            if entry["name"]
        ]
        return NativeLLMResponse(
            text="".join(text_parts),
            thinking="".join(thinking_parts),
            tool_calls=parsed_calls,
            usage=usage_dict,
            raw={},
        )

    async def _complete_anthropic(
        self,
        client: httpx.AsyncClient,
        target: ResolvedTarget,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_prompt: str,
    ) -> NativeLLMResponse:
        api_messages: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            if role == "assistant" and msg.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if msg.get("content"):
                    blocks.append({"type": "text", "text": str(msg["content"])})
                for tc in msg["tool_calls"]:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": tc["id"],
                            "name": tc["name"],
                            "input": tc.get("arguments", {}),
                        }
                    )
                api_messages.append({"role": "assistant", "content": blocks})
            elif role == "tool":
                api_messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": msg.get("tool_call_id", ""),
                                "content": str(msg.get("content", "")),
                            }
                        ],
                    }
                )
            else:
                api_messages.append({"role": role, "content": str(msg.get("content", ""))})

        payload: dict[str, Any] = {
            "model": target.model,
            "max_tokens": 8192,
            "messages": api_messages,
        }
        if system_prompt:
            payload["system"] = system_prompt
        if tools:
            payload["tools"] = tools

        headers = {
            "Content-Type": "application/json",
            "x-api-key": target.api_key,
            "anthropic-version": "2023-06-01",
        }
        resp = await client.post(
            f"{target.base_url}/v1/messages",
            headers=headers,
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        parsed_calls: list[NativeToolCall] = []
        for block in data.get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "thinking":
                thinking_parts.append(str(block.get("thinking") or ""))
            elif btype == "text":
                text_parts.append(str(block.get("text") or ""))
            elif btype == "tool_use":
                parsed_calls.append(
                    NativeToolCall(
                        id=str(block.get("id") or uuid.uuid4().hex),
                        name=str(block.get("name") or ""),
                        arguments=_parse_json_args(block.get("input")),
                    )
                )
        usage = data.get("usage") or {}
        pt = int(usage.get("input_tokens", 0))
        ct = int(usage.get("output_tokens", 0))
        return NativeLLMResponse(
            text="".join(text_parts),
            thinking="".join(thinking_parts),
            tool_calls=parsed_calls,
            usage={"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
            raw=data,
        )

    async def _complete_gemini(
        self,
        client: httpx.AsyncClient,
        target: ResolvedTarget,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_prompt: str,
    ) -> NativeLLMResponse:
        contents: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            g_role = "model" if role == "assistant" else "user"
            if role == "tool":
                contents.append(
                    {
                        "role": "user",
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": msg.get("name", "tool"),
                                    "response": {"result": str(msg.get("content", ""))},
                                }
                            }
                        ],
                    }
                )
            elif role == "assistant" and msg.get("tool_calls"):
                parts: list[dict[str, Any]] = []
                if msg.get("content"):
                    parts.append({"text": str(msg["content"])})
                for tc in msg["tool_calls"]:
                    parts.append(
                        {"functionCall": {"name": tc["name"], "args": tc.get("arguments", {})}}
                    )
                contents.append({"role": "model", "parts": parts})
            else:
                contents.append({"role": g_role, "parts": [{"text": str(msg.get("content", ""))}]})

        payload: dict[str, Any] = {"contents": contents}
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        if tools:
            payload["tools"] = [{"functionDeclarations": tools}]

        resp = await client.post(
            f"{target.base_url}/v1beta/models/{target.model}:generateContent",
            params={"key": target.api_key} if target.api_key else None,
            headers={"Content-Type": "application/json"},
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        cand = (data.get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts") or []
        text_parts: list[str] = []
        thinking_parts: list[str] = []
        parsed_calls: list[NativeToolCall] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if "text" in part:
                if part.get("thought"):
                    thinking_parts.append(str(part["text"]))
                else:
                    text_parts.append(str(part["text"]))
            if "functionCall" in part:
                fc = part["functionCall"]
                parsed_calls.append(
                    NativeToolCall(
                        id=uuid.uuid4().hex,
                        name=str(fc.get("name") or ""),
                        arguments=_parse_json_args(fc.get("args")),
                    )
                )
        usage = data.get("usageMetadata") or {}
        pt = int(usage.get("promptTokenCount", 0))
        ct = int(usage.get("candidatesTokenCount", 0))
        return NativeLLMResponse(
            text="".join(text_parts),
            thinking="".join(thinking_parts),
            tool_calls=parsed_calls,
            usage={"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
            raw=data,
        )


@dataclass(slots=True)
class _PausedNativeState:
    approval_id: str
    messages: list[dict[str, Any]]
    remaining_calls: list[NativeToolCall]
    step: int
    paused_call: NativeToolCall
    action_category: str
    system_prompt: str
    tools_payload: list[dict[str, Any]]


class NativeEngine:
    """Zero-LangChain ReAct engine sharing ApprovalFSM, ToolRegistry, and MoonlightEvent."""

    engine_id: EngineId = "native"

    def __init__(
        self,
        config: MoonlightConfig,
        *,
        paths: MoonlightPaths | None = None,
        router: ModelRouter | None = None,
        registry: ToolRegistry | None = None,
        storage: Storage | None = None,
        event_bus: EventBus | None = None,
        llm_client: LLMClient | None = None,
        transport: httpx.AsyncBaseTransport | httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.paths = paths or MoonlightPaths.from_env()
        self.router = router or ModelRouter(config, paths=self.paths, transport=transport)
        self.registry = registry or build_default_registry()
        self.storage = storage
        self.event_bus = event_bus
        self.llm_client: LLMClient = llm_client or HttpxLLMClient(transport=transport)
        self._cancel_flags: dict[str, asyncio.Event] = {}
        self._paused: dict[str, _PausedNativeState] = {}

    def _turn_key(self, session_id: str, turn_id: str) -> str:
        return f"{session_id}:{turn_id}"

    async def cancel(self, session_id: str, turn_id: str) -> None:
        flag = self._cancel_flags.get(self._turn_key(session_id, turn_id))
        if flag is not None:
            flag.set()

    async def _emit(self, event: MoonlightEvent) -> MoonlightEvent:
        if self.event_bus is not None:
            await self.event_bus.publish(event)
        return event

    def _redact(self, text: str) -> str:
        secrets = self.config.get_secret_values(paths=self.paths)
        return redact_secrets(text, secrets)

    def _is_compact_target(self, target: ResolvedTarget) -> bool:
        return target.provider.id == "local_qwen" or target.provider.kind == "local_mlx"

    def _tools_for_target(self, target: ResolvedTarget) -> list[dict[str, Any]]:
        compact = self._is_compact_target(target)
        kind = target.provider.kind
        fmt = "anthropic" if kind == "anthropic" else ("gemini" if kind == "gemini" else "openai")
        return self.registry.to_json_schemas(provider_format=fmt, compact_only=compact)

    def _prompt_for_target(self, ctx: TurnContext, target: ResolvedTarget) -> str:
        if self._is_compact_target(target):
            if ctx.system_prompt and len(ctx.system_prompt) <= 1200:
                return ctx.system_prompt
            return COMPACT_LOCAL_QWEN_PROMPT
        if ctx.system_prompt:
            return ctx.system_prompt
        return DEFAULT_NATIVE_SYSTEM_PROMPT

    async def _run_react_loop(
        self,
        ctx: TurnContext,
        messages: list[dict[str, Any]],
        *,
        start_step: int = 0,
        pending_calls: list[NativeToolCall] | None = None,
        emit_turn_started: bool = True,
    ) -> AsyncIterator[MoonlightEvent]:
        tkey = self._turn_key(ctx.session_id, ctx.turn_id)
        cancel_flag = asyncio.Event()
        self._cancel_flags[tkey] = cancel_flag

        if emit_turn_started:
            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TURN_STARTED,
                    data={"engine": self.engine_id, "mode": ctx.mode},
                )
            )

        final_text = ""
        total_usage: dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        try:
            step = start_step
            queued_calls = list(pending_calls or [])

            while step < ctx.max_turns:
                if cancel_flag.is_set():
                    yield await self._emit(
                        MoonlightEvent(
                            session_id=ctx.session_id,
                            turn_id=ctx.turn_id,
                            type=EventType.TURN_CANCELLED,
                            data={"reason": "Cancelled by user"},
                        )
                    )
                    return

                if not queued_calls:
                    delta_queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()
                    streamed_live = False

                    async def _on_delta(
                        kind: str,
                        delta_str: str,
                        _q: asyncio.Queue[tuple[str, str] | None] = delta_queue,
                    ) -> None:
                        await _q.put((kind, delta_str))

                    async def _call(target: ResolvedTarget) -> NativeLLMResponse:
                        prompt = self._prompt_for_target(ctx, target)
                        tools_payload = self._tools_for_target(target)
                        if (
                            isinstance(self.llm_client, HttpxLLMClient)
                            and self.llm_client._transport is None
                            and target.provider.kind not in ("anthropic", "gemini")
                        ):
                            api_messages: list[dict[str, Any]] = []
                            if prompt:
                                api_messages.append({"role": "system", "content": prompt})
                            for msg in messages:
                                role = msg.get("role", "user")
                                if role == "assistant" and msg.get("tool_calls"):
                                    api_messages.append(
                                        {
                                            "role": "assistant",
                                            "content": msg.get("content") or "",
                                            "tool_calls": [
                                                {
                                                    "id": tc["id"],
                                                    "type": "function",
                                                    "function": {
                                                        "name": tc["name"],
                                                        "arguments": json.dumps(
                                                            tc.get("arguments", {}),
                                                            ensure_ascii=False,
                                                        ),
                                                    },
                                                }
                                                for tc in msg["tool_calls"]
                                            ],
                                        }
                                    )
                                elif role == "tool":
                                    api_messages.append(
                                        {
                                            "role": "tool",
                                            "tool_call_id": msg.get("tool_call_id", ""),
                                            "content": str(msg.get("content", "")),
                                        }
                                    )
                                else:
                                    raw_c = msg.get("content", "")
                                    api_messages.append(
                                        {
                                            "role": role,
                                            "content": raw_c if isinstance(raw_c, list) else str(raw_c),
                                        }
                                    )
                            payload: dict[str, Any] = {
                                "model": target.model,
                                "messages": api_messages,
                                "stream": True,
                                "stream_options": {"include_usage": True},
                            }
                            if tools_payload:
                                payload["tools"] = tools_payload
                            headers = {"Content-Type": "application/json"}
                            if target.api_key:
                                headers["Authorization"] = f"Bearer {target.api_key}"
                            async with self.llm_client._client() as client:
                                return await self.llm_client._complete_openai_stream(
                                    client, target, headers, payload, on_delta=_on_delta
                                )
                        return await self.llm_client.complete(
                            target=target,
                            messages=messages,
                            tools=tools_payload,
                            system_prompt=prompt,
                        )

                    call_task = asyncio.create_task(
                        self.router.invoke_with_fallback(
                            ctx.role,
                            _call,
                            model_override=ctx.model_override,
                        )
                    )
                    call_task.add_done_callback(
                        lambda _t, _q=delta_queue: _q.put_nowait(None)
                    )

                    while True:
                        item = await delta_queue.get()
                        if item is None:
                            break
                        streamed_live = True
                        dkind, dval = item
                        clean_d = self._redact(dval)
                        if dkind == "thinking":
                            yield await self._emit(
                                MoonlightEvent(
                                    session_id=ctx.session_id,
                                    turn_id=ctx.turn_id,
                                    type=EventType.ASSISTANT_THINKING_DELTA,
                                    data={"delta": clean_d},
                                )
                            )
                        else:
                            yield await self._emit(
                                MoonlightEvent(
                                    session_id=ctx.session_id,
                                    turn_id=ctx.turn_id,
                                    type=EventType.ASSISTANT_TEXT_DELTA,
                                    data={"delta": clean_d},
                                )
                            )

                    fb_result = await call_task
                    resp = fb_result.value

                    if resp.usage:
                        total_usage["prompt_tokens"] += int(resp.usage.get("prompt_tokens", 0))
                        total_usage["completion_tokens"] += int(resp.usage.get("completion_tokens", 0))
                        total_usage["total_tokens"] += int(resp.usage.get("total_tokens", 0))

                    if not streamed_live:
                        if resp.thinking:
                            yield await self._emit(
                                MoonlightEvent(
                                    session_id=ctx.session_id,
                                    turn_id=ctx.turn_id,
                                    type=EventType.ASSISTANT_THINKING_DELTA,
                                    data={"delta": self._redact(resp.thinking)},
                                )
                            )
                        if resp.text:
                            clean_text = self._redact(resp.text)
                            final_text = clean_text
                            yield await self._emit(
                                MoonlightEvent(
                                    session_id=ctx.session_id,
                                    turn_id=ctx.turn_id,
                                    type=EventType.ASSISTANT_TEXT_DELTA,
                                    data={"delta": clean_text},
                                )
                            )
                    elif resp.text:
                        final_text = self._redact(resp.text)

                    assistant_entry: dict[str, Any] = {
                        "role": "assistant",
                        "content": resp.text,
                    }
                    if resp.tool_calls:
                        assistant_entry["tool_calls"] = [
                            {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                            for tc in resp.tool_calls
                        ]
                    messages.append(assistant_entry)

                    if not resp.tool_calls:
                        yield await self._emit(
                            MoonlightEvent(
                                session_id=ctx.session_id,
                                turn_id=ctx.turn_id,
                                type=EventType.TURN_COMPLETED,
                                data={
                                    "text": final_text,
                                    "model": fb_result.target.target_id,
                                    "fallback_used": fb_result.fallback_used,
                                    "usage": total_usage,
                                },
                            )
                        )
                        return

                    queued_calls = list(resp.tool_calls)
                    for tc in queued_calls:
                        yield await self._emit(
                            MoonlightEvent(
                                session_id=ctx.session_id,
                                turn_id=ctx.turn_id,
                                type=EventType.TOOL_PROPOSED,
                                data={
                                    "tool_call_id": tc.id,
                                    "tool_name": tc.name,
                                    "args": tc.arguments,
                                },
                            )
                        )

                # Execute queued tool calls sequentially with ApprovalFSM gating
                while queued_calls:
                    if cancel_flag.is_set():
                        yield await self._emit(
                            MoonlightEvent(
                                session_id=ctx.session_id,
                                turn_id=ctx.turn_id,
                                type=EventType.TURN_CANCELLED,
                                data={"reason": "Cancelled by user"},
                            )
                        )
                        return

                    tc = queued_calls[0]
                    action = ApprovalFSM.classify_tool_call(
                        mode=ctx.mode,
                        tool_name=tc.name,
                        args=tc.arguments,
                        cwd=ctx.cwd,
                        session_allowlist=ctx.session_allowlist,
                        explicit_cli_readonly=ctx.explicit_cli_readonly,
                    )
                    category = ApprovalFSM.action_category_for_tool(
                        tc.name, tc.arguments, ctx.cwd
                    )
                    preview = ApprovalFSM.format_command_preview(tc.name, tc.arguments)

                    if action == "deny":
                        queued_calls.pop(0)
                        reason = f"Denied by Moonlight ApprovalFSM (mode={ctx.mode}): {preview}"
                        yield await self._emit(
                            MoonlightEvent(
                                session_id=ctx.session_id,
                                turn_id=ctx.turn_id,
                                type=EventType.TOOL_REJECTED,
                                data={
                                    "tool_call_id": tc.id,
                                    "tool_name": tc.name,
                                    "reason": reason,
                                },
                            )
                        )
                        yield await self._emit(
                            MoonlightEvent(
                                session_id=ctx.session_id,
                                turn_id=ctx.turn_id,
                                type=EventType.TOOL_COMPLETED,
                                data={
                                    "tool_call_id": tc.id,
                                    "tool_name": tc.name,
                                    "ok": False,
                                    "output": reason,
                                },
                            )
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "name": tc.name,
                                "content": reason,
                            }
                        )
                        continue

                    if action == "require_approval":
                        approval_id = uuid.uuid4().hex
                        if self.storage is not None:
                            self.storage.create_approval(
                                ctx.session_id,
                                approval_id=approval_id,
                                turn_id=ctx.turn_id,
                                tool_name=tc.name,
                                action_category=category,
                                args=tc.arguments,
                                command_preview=preview,
                            )
                        self._paused[approval_id] = _PausedNativeState(
                            approval_id=approval_id,
                            messages=messages,
                            remaining_calls=queued_calls,
                            step=step,
                            paused_call=tc,
                            action_category=category,
                            system_prompt="",
                            tools_payload=[],
                        )
                        yield await self._emit(
                            MoonlightEvent(
                                session_id=ctx.session_id,
                                turn_id=ctx.turn_id,
                                type=EventType.TOOL_APPROVAL_REQUIRED,
                                data={
                                    "approval_id": approval_id,
                                    "tool_call_id": tc.id,
                                    "tool_name": tc.name,
                                    "action_category": category,
                                    "args": tc.arguments,
                                    "command_preview": self._redact(preview),
                                },
                            )
                        )
                        return

                    # action == "allow"
                    queued_calls.pop(0)
                    yield await self._emit(
                        MoonlightEvent(
                            session_id=ctx.session_id,
                            turn_id=ctx.turn_id,
                            type=EventType.TOOL_STARTED,
                            data={
                                "tool_call_id": tc.id,
                                "tool_name": tc.name,
                                "args": tc.arguments,
                            },
                        )
                    )
                    output = await self.registry.execute(tc.name, tc.arguments, cwd=ctx.cwd)
                    clean_output = self._redact(output)
                    ok = not clean_output.startswith("Error:")
                    yield await self._emit(
                        MoonlightEvent(
                            session_id=ctx.session_id,
                            turn_id=ctx.turn_id,
                            type=EventType.TOOL_COMPLETED,
                            data={
                                "tool_call_id": tc.id,
                                "tool_name": tc.name,
                                "ok": ok,
                                "output": clean_output,
                            },
                        )
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": clean_output,
                        }
                    )

                step += 1

            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TURN_FAILED,
                    data={"error": f"Max turns ({ctx.max_turns}) reached"},
                )
            )
        except Exception as exc:
            logger.exception("NativeEngine turn failed")
            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TURN_FAILED,
                    data={"error": self._redact(str(exc))},
                )
            )
        finally:
            self._cancel_flags.pop(tkey, None)

    async def run_turn(self, ctx: TurnContext) -> AsyncIterator[MoonlightEvent]:
        messages = list(ctx.history)
        if ctx.user_message or ctx.attachments:
            content = build_multimodal_user_content(ctx.user_message, ctx.attachments)
            messages.append({"role": "user", "content": content})
        async for ev in self._run_react_loop(
            ctx,
            messages,
            start_step=0,
            emit_turn_started=True,
        ):
            yield ev

    async def resume_approval(
        self,
        ctx: TurnContext,
        approval_id: str,
        decision: ApprovalDecision,
    ) -> AsyncIterator[MoonlightEvent]:
        paused = self._paused.pop(approval_id, None)
        if paused is None:
            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TURN_FAILED,
                    data={"error": f"Unknown or expired approval_id: {approval_id}"},
                )
            )
            return

        if self.storage is not None:
            self.storage.resolve_approval(
                approval_id,
                status=decision.decision,
                reason=decision.reason,
            )

        tc = paused.remaining_calls.pop(0)
        if decision.decision in ("allow_once", "allow_session"):
            if decision.decision == "allow_session":
                if tc.name == "dispatch_cli_task":
                    cli_name = str(tc.arguments.get("cli_name", "")).strip()
                    if cli_name:
                        ctx.session_allowlist.add(f"dispatch:{cli_name}")
                elif tc.name in ("run_shell", "execute"):
                    cmd = str(tc.arguments.get("command") or tc.arguments.get("cmd") or "")
                    prefix = extract_shell_command_prefix(cmd)
                    if prefix:
                        ctx.session_allowlist.add(f"shell_prefix:{prefix}")
                    else:
                        ctx.session_allowlist.add(paused.action_category)
                        ctx.session_allowlist.add(tc.name)
                else:
                    ctx.session_allowlist.add(paused.action_category)
                    ctx.session_allowlist.add(tc.name)

            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TOOL_APPROVED,
                    data={
                        "approval_id": approval_id,
                        "tool_name": tc.name,
                        "decision": decision.decision,
                    },
                )
            )
            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TOOL_STARTED,
                    data={
                        "tool_call_id": tc.id,
                        "tool_name": tc.name,
                        "args": tc.arguments,
                    },
                )
            )
            output = await self.registry.execute(tc.name, tc.arguments, cwd=ctx.cwd)
            clean_output = self._redact(output)
            ok = not clean_output.startswith("Error:")
            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TOOL_COMPLETED,
                    data={
                        "tool_call_id": tc.id,
                        "tool_name": tc.name,
                        "ok": ok,
                        "output": clean_output,
                    },
                )
            )
            paused.messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "content": clean_output,
                }
            )
        else:
            reason_msg = f"Tool call '{tc.name}' denied by user"
            if decision.reason:
                reason_msg += f": {decision.reason}"
            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TOOL_REJECTED,
                    data={
                        "approval_id": approval_id,
                        "tool_name": tc.name,
                        "reason": decision.reason or "Denied",
                    },
                )
            )
            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TOOL_COMPLETED,
                    data={
                        "tool_call_id": tc.id,
                        "tool_name": tc.name,
                        "ok": False,
                        "output": reason_msg,
                    },
                )
            )
            paused.messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "content": reason_msg,
                }
            )

        async for ev in self._run_react_loop(
            ctx,
            paused.messages,
            start_step=paused.step + (0 if paused.remaining_calls else 1),
            pending_calls=paused.remaining_calls,
            emit_turn_started=False,
        ):
            yield ev
