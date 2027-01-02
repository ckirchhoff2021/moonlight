"""DeepAgentsEngine — default AgentEngine backed by deepagents>=0.7.34 & LangGraph."""

from __future__ import annotations

import asyncio
import inspect
import logging
import sqlite3
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ToolCallRequest
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command, interrupt

from moonlight.config import MoonlightConfig, MoonlightPaths, redact_secrets
from moonlight.events import EventBus, EventType, MoonlightEvent
from moonlight.runtime.approval import ApprovalFSM, extract_shell_command_prefix
from moonlight.runtime.context_meter import summarize_tool_content_for_display
from moonlight.runtime.engine import ApprovalDecision, EngineId, TurnContext
from moonlight.runtime.instructions import build_multimodal_user_content
from moonlight.runtime.router import (
    AllRoutesFailedError,
    ModelRouter,
    ResolvedTarget,
    RouteAttempt,
    is_missing_key_error,
    is_retriable_error,
)
from moonlight.storage.db import Storage
from moonlight.tools.registry import ToolRegistry, build_default_registry

logger = logging.getLogger(__name__)

_FILESYSTEM_TOOL_NAME_MAP: dict[str, str] = {
    "execute": "run_shell",
    "ls": "list_dir",
    "glob": "search_files",
    "grep": "search_files",
    "read_file": "read_file",
    "write_file": "write_file",
    "edit_file": "edit_file",
    "delete": "delete",
}

DEFAULT_DEEPAGENTS_SYSTEM_PROMPT = (
    "You are Moonlight, a local AI agent platform for Apple Silicon.\n"
    "Operate cleanly in the assigned workspace, verify edits with tests when relevant, "
    "respect permission modes, and avoid exposing secrets."
)


def normalize_deepagents_tool_name(raw_name: str) -> str:
    return _FILESYSTEM_TOOL_NAME_MAP.get(raw_name, raw_name)


def _extract_text_from_content(content: Any) -> tuple[str, str]:
    """Return (text_delta, thinking_delta) from LangChain message content."""
    if isinstance(content, str):
        return content, ""
    if isinstance(content, list):
        texts: list[str] = []
        thinkings: list[str] = []
        for block in content:
            if isinstance(block, str):
                texts.append(block)
            elif isinstance(block, dict):
                btype = block.get("type", "")
                if btype == "thinking":
                    val = block.get("thinking") or block.get("text") or ""
                    if val:
                        thinkings.append(str(val))
                elif btype == "text":
                    val = block.get("text") or ""
                    if val:
                        texts.append(str(val))
        return "".join(texts), "".join(thinkings)
    return "", ""


def _add_session_allow_entries(
    allowlist: set[str],
    *,
    norm_name: str,
    category: str,
    args: dict[str, Any],
) -> None:
    if norm_name == "dispatch_cli_task":
        cli_name = str(args.get("cli_name", "")).strip()
        if cli_name:
            allowlist.add(f"dispatch:{cli_name}")
        return
    if norm_name in ("run_shell", "execute"):
        cmd = str(args.get("command") or args.get("cmd") or args.get("script") or "")
        prefix = extract_shell_command_prefix(cmd)
        if prefix:
            allowlist.add(f"shell_prefix:{prefix}")
            return
    if category:
        allowlist.add(category)
    if norm_name:
        allowlist.add(norm_name)


class MoonlightApprovalMiddleware(AgentMiddleware):
    """Middleware enforcing Moonlight ApprovalFSM + LangGraph interrupt/resume."""

    def __init__(
        self,
        *,
        ctx: TurnContext,
        storage: Storage | None = None,
        pending_approvals: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.ctx = ctx
        self.storage = storage
        self.pending_approvals = pending_approvals if pending_approvals is not None else {}

    def _evaluate(self, request: ToolCallRequest) -> tuple[str, str, str, str, dict[str, Any], str]:
        tool_call = request.tool_call
        raw_name = str(tool_call.get("name", ""))
        norm_name = normalize_deepagents_tool_name(raw_name)
        args = dict(tool_call.get("args") or {})
        action = ApprovalFSM.classify_tool_call(
            mode=self.ctx.mode,
            tool_name=norm_name,
            args=args,
            cwd=self.ctx.cwd,
            session_allowlist=self.ctx.session_allowlist,
            explicit_cli_readonly=self.ctx.explicit_cli_readonly,
        )
        category = ApprovalFSM.action_category_for_tool(norm_name, args, self.ctx.cwd)
        preview = ApprovalFSM.format_command_preview(norm_name, args)
        return action, raw_name, norm_name, category, args, preview

    def _deny_message(
        self,
        request: ToolCallRequest,
        raw_name: str,
        message: str,
    ) -> ToolMessage:
        return ToolMessage(
            content=message,
            tool_call_id=str(request.tool_call.get("id", "")),
            name=raw_name,
            status="error",
        )

    def _handle_decision(
        self,
        resume_payload: Any,
        *,
        raw_name: str,
        norm_name: str,
        category: str,
        args: dict[str, Any],
        request: ToolCallRequest,
    ) -> ToolMessage | None:
        if isinstance(resume_payload, dict):
            decision = str(resume_payload.get("decision", "deny"))
            reason = str(resume_payload.get("reason", ""))
        else:
            decision = str(resume_payload or "deny")
            reason = ""

        if decision == "allow_session":
            _add_session_allow_entries(
                self.ctx.session_allowlist,
                norm_name=norm_name,
                category=category,
                args=args,
            )
            return None
        if decision == "allow_once":
            return None

        detail = f": {reason}" if reason else ""
        return self._deny_message(
            request,
            raw_name,
            f"Tool call '{norm_name}' denied by user{detail}",
        )

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        action, raw_name, norm_name, category, args, preview = self._evaluate(request)
        if action == "deny":
            return self._deny_message(
                request,
                raw_name,
                f"Denied by Moonlight ApprovalFSM (mode={self.ctx.mode}): {preview}",
            )
        if action == "require_approval":
            approval_id = uuid.uuid4().hex
            payload = {
                "approval_id": approval_id,
                "tool_call_id": str(request.tool_call.get("id", "")),
                "tool_name": norm_name,
                "raw_tool_name": raw_name,
                "action_category": category,
                "args": args,
                "command_preview": preview,
            }
            self.pending_approvals[approval_id] = payload
            resume_payload = interrupt(payload)
            self.pending_approvals.pop(approval_id, None)
            denied_msg = self._handle_decision(
                resume_payload,
                raw_name=raw_name,
                norm_name=norm_name,
                category=category,
                args=args,
                request=request,
            )
            if denied_msg is not None:
                return denied_msg
        return handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        action, raw_name, norm_name, category, args, preview = self._evaluate(request)
        if action == "deny":
            return self._deny_message(
                request,
                raw_name,
                f"Denied by Moonlight ApprovalFSM (mode={self.ctx.mode}): {preview}",
            )
        if action == "require_approval":
            approval_id = uuid.uuid4().hex
            payload = {
                "approval_id": approval_id,
                "tool_call_id": str(request.tool_call.get("id", "")),
                "tool_name": norm_name,
                "raw_tool_name": raw_name,
                "action_category": category,
                "args": args,
                "command_preview": preview,
            }
            self.pending_approvals[approval_id] = payload
            resume_payload = interrupt(payload)
            # Runs only once interrupt() returns on resume; clean up replay entry
            self.pending_approvals.pop(approval_id, None)
            denied_msg = self._handle_decision(
                resume_payload,
                raw_name=raw_name,
                norm_name=norm_name,
                category=category,
                args=args,
                request=request,
            )
            if denied_msg is not None:
                return denied_msg
        return await handler(request)


class DeepAgentsEngine:
    """AgentEngine implementation wrapping `deepagents.create_deep_agent` and LangGraph SQLite."""

    engine_id: EngineId = "deepagents"

    def __init__(
        self,
        config: MoonlightConfig,
        *,
        paths: MoonlightPaths | None = None,
        router: ModelRouter | None = None,
        registry: ToolRegistry | None = None,
        storage: Storage | None = None,
        event_bus: EventBus | None = None,
        model_factory: Callable[..., Any] | None = None,
        checkpoints_db: Path | str | None = None,
    ) -> None:
        self.config = config
        self.paths = paths or MoonlightPaths.from_env()
        self.router = router or ModelRouter(config, paths=self.paths)
        self.registry = registry or build_default_registry()
        self.storage = storage
        self.event_bus = event_bus
        self.model_factory = model_factory
        self._checkpoints_db = Path(checkpoints_db) if checkpoints_db else self.paths.checkpoints_db
        self._cancel_flags: dict[str, asyncio.Event] = {}
        self._pending_approvals: dict[str, dict[str, Any]] = {}

    def _turn_key(self, session_id: str, turn_id: str) -> str:
        return f"{session_id}:{turn_id}"

    async def cancel(self, session_id: str, turn_id: str) -> None:
        flag = self._cancel_flags.get(self._turn_key(session_id, turn_id))
        if flag is not None:
            flag.set()

    async def reset_session_checkpoint(self, session_id: str) -> bool:
        """Delete LangGraph checkpoint history for `session_id` so the next turn re-seeds from compacted history."""
        db_path = self._checkpoints_db
        if not db_path.is_file():
            return False

        def _delete_sync() -> bool:
            conn = sqlite3.connect(str(db_path))
            try:
                tables = {
                    row[0]
                    for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                deleted = False
                for tbl in ("checkpoints", "writes", "checkpoint_blobs"):
                    if tbl in tables:
                        cur = conn.execute(f"DELETE FROM {tbl} WHERE thread_id = ?", (session_id,))
                        if cur.rowcount and cur.rowcount > 0:
                            deleted = True
                conn.commit()
                return deleted
            finally:
                conn.close()

        try:
            return await asyncio.to_thread(_delete_sync)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to reset checkpoint for session %s: %s", session_id, exc)
            return False

    def _factory_accepts_target(self) -> bool:
        if self.model_factory is None:
            return False
        sig = inspect.signature(self.model_factory)
        positional = [
            p
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        return has_varargs or len(positional) >= 2

    def _candidate_targets(self, ctx: TurnContext) -> list[ResolvedTarget | None]:
        if self.model_factory is not None and not self._factory_accepts_target():
            return [None]
        return list(self.router.resolve_candidates(role=ctx.role, model_override=ctx.model_override))

    def _build_model_for_target(self, ctx: TurnContext, target: ResolvedTarget | None) -> Any:
        if self.model_factory is not None:
            if target is None:
                return self.model_factory(ctx)
            return self.model_factory(ctx, target)
        assert target is not None
        return self.router.build_langchain_model(target)

    def _build_agent(self, ctx: TurnContext, model: Any, checkpointer: Any) -> Any:
        from deepagents import create_deep_agent
        from deepagents.backends import LocalShellBackend

        non_colliding_tools = self.registry.to_langchain_tools(
            default_cwd=ctx.cwd,
            exclude_deepagents_builtins=True,
        )
        system_prompt = ctx.system_prompt or DEFAULT_DEEPAGENTS_SYSTEM_PROMPT
        backend = LocalShellBackend(
            root_dir=str(ctx.cwd),
            virtual_mode=False,
            timeout=120,
            inherit_env=True,
        )
        middleware = [
            MoonlightApprovalMiddleware(
                ctx=ctx,
                storage=self.storage,
                pending_approvals=self._pending_approvals,
            )
        ]

        kwargs: dict[str, Any] = {
            "model": model,
            "tools": non_colliding_tools,
            "system_prompt": system_prompt,
            "middleware": middleware,
            "backend": backend,
            "checkpointer": checkpointer,
        }
        if ctx.skills is not None:
            kwargs["skills"] = ctx.skills
        if ctx.memory_paths is not None:
            kwargs["memory"] = ctx.memory_paths

        return create_deep_agent(**kwargs)

    async def _emit(self, event: MoonlightEvent) -> MoonlightEvent:
        if self.event_bus is not None:
            await self.event_bus.publish(event)
        return event

    def _redact(self, text: str) -> str:
        secrets = self.config.get_secret_values(paths=self.paths)
        return redact_secrets(text, secrets)

    async def _prepare_graph_input(
        self,
        agent: Any,
        run_cfg: dict[str, Any],
        ctx: TurnContext,
        raw_input: Any,
        *,
        seed_history: bool,
    ) -> Any:
        if not seed_history or not ctx.history or not isinstance(raw_input, dict):
            return raw_input
        try:
            state = await agent.aget_state(run_cfg)
            values = getattr(state, "values", None) if state is not None else None
            existing_msgs = values.get("messages") if isinstance(values, dict) else None
        except Exception:  # noqa: BLE001 - treat missing/empty state as unseeded
            existing_msgs = None

        if existing_msgs:
            return raw_input

        seeded: list[dict[str, str]] = []
        for item in ctx.history:
            role = str(item.get("role", "")).strip()
            if role in ("user", "assistant", "system"):
                seeded.append({"role": role, "content": str(item.get("content", ""))})
        current_msgs = list(raw_input.get("messages") or [])
        return {"messages": [*seeded, *current_msgs]}

    async def _stream_graph(
        self,
        ctx: TurnContext,
        graph_input: Any,
        *,
        emit_turn_started: bool,
        seed_history: bool = False,
        already_rejected_call_ids: set[str] | None = None,
    ) -> AsyncIterator[MoonlightEvent]:
        self._checkpoints_db.parent.mkdir(parents=True, exist_ok=True)
        cancel_flag = asyncio.Event()
        tkey = self._turn_key(ctx.session_id, ctx.turn_id)
        self._cancel_flags[tkey] = cancel_flag
        pre_rejected = set(already_rejected_call_ids or ())

        if emit_turn_started:
            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TURN_STARTED,
                    data={"engine": self.engine_id, "mode": ctx.mode},
                )
            )

        candidates = self._candidate_targets(ctx)
        attempts: list[RouteAttempt] = []

        try:
            async with AsyncSqliteSaver.from_conn_string(str(self._checkpoints_db)) as checkpointer:
                run_cfg = {
                    "configurable": {"thread_id": ctx.session_id},
                    "recursion_limit": max(10, ctx.max_turns * 4),
                }

                for idx, target in enumerate(candidates):
                    target_label = target.target_id if target is not None else "custom_model"
                    has_more = idx < len(candidates) - 1
                    side_effects_started = False
                    streamed_msg_ids: set[str] = set()
                    proposed_call_ids: set[str] = set()
                    prior_msg_ids: set[str] = set()
                    prior_tool_call_ids: set[str] = set()
                    usage_counted_msg_ids: set[str] = set()
                    turn_usage: dict[str, int] = {
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                    }
                    final_text_parts: list[str] = []
                    interrupted = False

                    try:
                        model = self._build_model_for_target(ctx, target)
                        agent = self._build_agent(ctx, model, checkpointer)
                        # Snapshot pre-existing checkpoint message/tool IDs so internal middleware
                        # (e.g. PatchToolCallsMiddleware after an interrupted turn) never replays
                        # prior turns' AIMessages or ToolMessages into the current turn's output.
                        try:
                            prev_state = await agent.aget_state(run_cfg)
                            prev_vals = getattr(prev_state, "values", None) if prev_state is not None else None
                            prev_msgs = prev_vals.get("messages") if isinstance(prev_vals, dict) else None
                            if isinstance(prev_msgs, list):
                                for pm in prev_msgs:
                                    pm_id = str(getattr(pm, "id", "") or "")
                                    if pm_id:
                                        prior_msg_ids.add(pm_id)
                                    if isinstance(pm, AIMessage):
                                        for ptc in pm.tool_calls or []:
                                            ptc_id = str(ptc.get("id") or "")
                                            if ptc_id:
                                                prior_tool_call_ids.add(ptc_id)
                                    elif isinstance(pm, ToolMessage):
                                        ptc_id = str(pm.tool_call_id or "")
                                        if ptc_id:
                                            prior_tool_call_ids.add(ptc_id)
                        except Exception as state_exc:  # noqa: BLE001
                            logger.debug("Skipping prior state snapshot: %s", state_exc)

                        prepared_input = await self._prepare_graph_input(
                            agent,
                            run_cfg,
                            ctx,
                            graph_input,
                            seed_history=seed_history,
                        )

                        async for item in agent.astream(
                            prepared_input,
                            config=run_cfg,
                            stream_mode=["messages", "updates"],
                            subgraphs=True,
                        ):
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

                            if not (isinstance(item, tuple) and len(item) == 3):
                                continue
                            namespace, mode, data = item
                            subagent_ns = "/".join(str(p) for p in namespace) if namespace else ""

                            if mode == "messages":
                                if subagent_ns:
                                    # Do not merge subgraph/subagent intermediate text into parent reply stream
                                    continue
                                if not (isinstance(data, tuple) and len(data) >= 1):
                                    continue
                                msg = data[0]
                                if isinstance(msg, BaseMessage) and getattr(msg, "type", "") in (
                                    "ai",
                                    "AIMessageChunk",
                                ):
                                    msg_id = str(getattr(msg, "id", "") or "")
                                    text_delta, thinking_delta = _extract_text_from_content(
                                        msg.content
                                    )
                                    if thinking_delta:
                                        side_effects_started = True
                                        if msg_id:
                                            streamed_msg_ids.add(msg_id)
                                        yield await self._emit(
                                            MoonlightEvent(
                                                session_id=ctx.session_id,
                                                turn_id=ctx.turn_id,
                                                type=EventType.ASSISTANT_THINKING_DELTA,
                                                data={"delta": self._redact(thinking_delta)},
                                            )
                                        )
                                    if text_delta:
                                        side_effects_started = True
                                        if msg_id:
                                            streamed_msg_ids.add(msg_id)
                                        clean_delta = self._redact(text_delta)
                                        final_text_parts.append(clean_delta)
                                        yield await self._emit(
                                            MoonlightEvent(
                                                session_id=ctx.session_id,
                                                turn_id=ctx.turn_id,
                                                type=EventType.ASSISTANT_TEXT_DELTA,
                                                data={"delta": clean_delta},
                                            )
                                        )

                            elif mode == "updates" and isinstance(data, dict):
                                if "__interrupt__" in data:
                                    interrupted = True
                                    side_effects_started = True
                                    interrupts = data["__interrupt__"]
                                    for intr in interrupts:
                                        val = getattr(intr, "value", intr)
                                        if not isinstance(val, dict):
                                            val = {"raw": str(val)}
                                        approval_id = str(val.get("approval_id") or uuid.uuid4().hex)
                                        norm_name = str(val.get("tool_name", ""))
                                        category = str(val.get("action_category", "shell"))
                                        args = dict(val.get("args") or {})
                                        preview = self._redact(str(val.get("command_preview", "")))
                                        if self.storage is not None:
                                            existing = self.storage.get_approval(approval_id)
                                            if existing is None:
                                                self.storage.create_approval(
                                                    ctx.session_id,
                                                    approval_id=approval_id,
                                                    turn_id=ctx.turn_id,
                                                    tool_name=norm_name,
                                                    action_category=category,
                                                    args=args,
                                                    command_preview=preview,
                                                )
                                        yield await self._emit(
                                            MoonlightEvent(
                                                session_id=ctx.session_id,
                                                turn_id=ctx.turn_id,
                                                type=EventType.TOOL_APPROVAL_REQUIRED,
                                                data={
                                                    "approval_id": approval_id,
                                                    "tool_call_id": val.get("tool_call_id", ""),
                                                    "tool_name": norm_name,
                                                    "action_category": category,
                                                    "args": args,
                                                    "command_preview": preview,
                                                },
                                            )
                                        )
                                    return

                                for node_name, node_update in data.items():
                                    if not isinstance(node_update, dict):
                                        continue
                                    msgs = node_update.get("messages")
                                    if not isinstance(msgs, list):
                                        continue
                                    for msg in msgs:
                                        if isinstance(msg, AIMessage):
                                            msg_id = str(getattr(msg, "id", "") or "")
                                            if msg_id and msg_id in prior_msg_ids:
                                                continue
                                            # Accumulate real LLM usage metadata once per AIMessage
                                            usage_key = msg_id or f"ai_{id(msg)}"
                                            if usage_key not in usage_counted_msg_ids:
                                                usage_meta = getattr(msg, "usage_metadata", None)
                                                if isinstance(usage_meta, dict):
                                                    inp = int(usage_meta.get("input_tokens") or 0)
                                                    out = int(usage_meta.get("output_tokens") or 0)
                                                    tot = int(usage_meta.get("total_tokens") or (inp + out))
                                                    if inp or out or tot:
                                                        usage_counted_msg_ids.add(usage_key)
                                                        turn_usage["prompt_tokens"] += inp
                                                        turn_usage["completion_tokens"] += out
                                                        turn_usage["total_tokens"] += tot
                                                else:
                                                    resp_meta = getattr(msg, "response_metadata", None)
                                                    tu = resp_meta.get("token_usage") if isinstance(resp_meta, dict) else None
                                                    if isinstance(tu, dict):
                                                        inp = int(tu.get("prompt_tokens") or 0)
                                                        out = int(tu.get("completion_tokens") or 0)
                                                        tot = int(tu.get("total_tokens") or (inp + out))
                                                        if inp or out or tot:
                                                            usage_counted_msg_ids.add(usage_key)
                                                            turn_usage["prompt_tokens"] += inp
                                                            turn_usage["completion_tokens"] += out
                                                            turn_usage["total_tokens"] += tot
                                            if not subagent_ns and msg_id not in streamed_msg_ids:
                                                if msg_id:
                                                    streamed_msg_ids.add(msg_id)
                                                text_val, thinking_val = _extract_text_from_content(
                                                    msg.content
                                                )
                                                if thinking_val:
                                                    side_effects_started = True
                                                    yield await self._emit(
                                                        MoonlightEvent(
                                                            session_id=ctx.session_id,
                                                            turn_id=ctx.turn_id,
                                                            type=EventType.ASSISTANT_THINKING_DELTA,
                                                            data={"delta": self._redact(thinking_val)},
                                                        )
                                                    )
                                                if text_val:
                                                    side_effects_started = True
                                                    clean_text = self._redact(text_val)
                                                    final_text_parts.append(clean_text)
                                                    yield await self._emit(
                                                        MoonlightEvent(
                                                            session_id=ctx.session_id,
                                                            turn_id=ctx.turn_id,
                                                            type=EventType.ASSISTANT_TEXT_DELTA,
                                                            data={"delta": clean_text},
                                                        )
                                                    )

                                            for tc in msg.tool_calls or []:
                                                tc_id = str(tc.get("id") or uuid.uuid4().hex)
                                                raw_name = str(tc.get("name", ""))
                                                norm_name = normalize_deepagents_tool_name(raw_name)
                                                tc_args = dict(tc.get("args") or {})
                                                if tc_id not in proposed_call_ids:
                                                    proposed_call_ids.add(tc_id)
                                                    side_effects_started = True
                                                    tc_event_data: dict[str, Any] = {
                                                        "tool_call_id": tc_id,
                                                        "tool_name": norm_name,
                                                        "raw_tool_name": raw_name,
                                                        "args": tc_args,
                                                    }
                                                    if subagent_ns:
                                                        tc_event_data["subagent_namespace"] = subagent_ns
                                                    yield await self._emit(
                                                        MoonlightEvent(
                                                            session_id=ctx.session_id,
                                                            turn_id=ctx.turn_id,
                                                            type=EventType.TOOL_PROPOSED,
                                                            data=tc_event_data,
                                                        )
                                                    )
                                                    action = ApprovalFSM.classify_tool_call(
                                                        mode=ctx.mode,
                                                        tool_name=norm_name,
                                                        args=tc_args,
                                                        cwd=ctx.cwd,
                                                        session_allowlist=ctx.session_allowlist,
                                                        explicit_cli_readonly=ctx.explicit_cli_readonly,
                                                    )
                                                    if action == "allow":
                                                        yield await self._emit(
                                                            MoonlightEvent(
                                                                session_id=ctx.session_id,
                                                                turn_id=ctx.turn_id,
                                                                type=EventType.TOOL_STARTED,
                                                                data={
                                                                    "tool_call_id": tc_id,
                                                                    "tool_name": norm_name,
                                                                    "raw_tool_name": raw_name,
                                                                    "args": tc_args,
                                                                },
                                                            )
                                                        )

                                        elif isinstance(msg, ToolMessage):
                                            tc_id = str(msg.tool_call_id or "")
                                            tm_id = str(getattr(msg, "id", "") or "")
                                            if (tm_id and tm_id in prior_msg_ids) or (
                                                tc_id and tc_id in prior_tool_call_ids and tc_id not in proposed_call_ids
                                            ):
                                                continue
                                            side_effects_started = True
                                            raw_name = str(msg.name or "")
                                            norm_name = normalize_deepagents_tool_name(raw_name)
                                            content_str = self._redact(
                                                summarize_tool_content_for_display(msg.content)
                                            )
                                            status = getattr(msg, "status", "success")
                                            is_denied = status == "error" and (
                                                content_str.startswith("Denied by Moonlight ApprovalFSM")
                                                or (
                                                    content_str.startswith("Tool call ")
                                                    and "denied by user" in content_str
                                                )
                                            )
                                            if is_denied and tc_id not in pre_rejected:
                                                pre_rejected.add(tc_id)
                                                yield await self._emit(
                                                    MoonlightEvent(
                                                        session_id=ctx.session_id,
                                                        turn_id=ctx.turn_id,
                                                        type=EventType.TOOL_REJECTED,
                                                        data={
                                                            "tool_call_id": tc_id,
                                                            "tool_name": norm_name,
                                                            "raw_tool_name": raw_name,
                                                            "reason": content_str,
                                                        },
                                                    )
                                                )
                                            yield await self._emit(
                                                MoonlightEvent(
                                                    session_id=ctx.session_id,
                                                    turn_id=ctx.turn_id,
                                                    type=EventType.TOOL_COMPLETED,
                                                    data={
                                                        "tool_call_id": tc_id,
                                                        "tool_name": norm_name,
                                                        "raw_tool_name": raw_name,
                                                        "ok": status != "error",
                                                        "output": content_str,
                                                        "node": node_name,
                                                    },
                                                )
                                            )

                        if not interrupted:
                            completed_data: dict[str, Any] = {
                                "text": "".join(final_text_parts),
                                "fallback_used": idx > 0,
                            }
                            if target is not None:
                                completed_data["model"] = target.target_id
                            if turn_usage["total_tokens"] > 0:
                                completed_data["usage"] = turn_usage
                            yield await self._emit(
                                MoonlightEvent(
                                    session_id=ctx.session_id,
                                    turn_id=ctx.turn_id,
                                    type=EventType.TURN_COMPLETED,
                                    data=completed_data,
                                )
                            )
                        return

                    except Exception as exc:
                        clean_err = self._redact(str(exc))
                        attempts.append(RouteAttempt(target=target_label, ok=False, error=clean_err))
                        if (
                            not side_effects_started
                            and has_more
                            and (is_retriable_error(exc) or is_missing_key_error(exc))
                        ):
                            logger.warning(
                                "DeepAgentsEngine route %s failed before output (%s); falling back",
                                target_label,
                                clean_err,
                            )
                            continue
                        raise AllRoutesFailedError(clean_err, attempts=attempts) from exc

        except Exception as exc:
            logger.exception("DeepAgentsEngine turn failed")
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
        messages: list[dict[str, Any]] = []
        if ctx.user_message or ctx.attachments:
            content = build_multimodal_user_content(ctx.user_message, ctx.attachments)
            messages.append({"role": "user", "content": content})
        async for ev in self._stream_graph(
            ctx,
            {"messages": messages},
            emit_turn_started=True,
            seed_history=True,
        ):
            yield ev

    async def resume_approval(
        self,
        ctx: TurnContext,
        approval_id: str,
        decision: ApprovalDecision,
    ) -> AsyncIterator[MoonlightEvent]:
        pending = self._pending_approvals.pop(approval_id, {})
        tool_name = str(pending.get("tool_name", ""))
        tool_call_id = str(pending.get("tool_call_id", ""))
        category = str(pending.get("action_category", "shell"))
        args = dict(pending.get("args") or {})
        pre_rejected: set[str] = set()

        if self.storage is not None:
            self.storage.resolve_approval(
                approval_id,
                status=decision.decision,
                reason=decision.reason,
            )

        if decision.decision in ("allow_once", "allow_session"):
            if decision.decision == "allow_session":
                _add_session_allow_entries(
                    ctx.session_allowlist,
                    norm_name=tool_name,
                    category=category,
                    args=args,
                )
            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TOOL_APPROVED,
                    data={
                        "approval_id": approval_id,
                        "tool_name": tool_name,
                        "decision": decision.decision,
                    },
                )
            )
            if tool_name:
                yield await self._emit(
                    MoonlightEvent(
                        session_id=ctx.session_id,
                        turn_id=ctx.turn_id,
                        type=EventType.TOOL_STARTED,
                        data={
                            "tool_call_id": tool_call_id,
                            "tool_name": tool_name,
                            "args": args,
                        },
                    )
                )
        else:
            if tool_call_id:
                pre_rejected.add(tool_call_id)
            yield await self._emit(
                MoonlightEvent(
                    session_id=ctx.session_id,
                    turn_id=ctx.turn_id,
                    type=EventType.TOOL_REJECTED,
                    data={
                        "approval_id": approval_id,
                        "tool_call_id": tool_call_id,
                        "tool_name": tool_name,
                        "reason": decision.reason,
                    },
                )
            )

        resume_cmd = Command(
            resume={
                "approval_id": approval_id,
                "decision": decision.decision,
                "reason": decision.reason,
            }
        )
        async for ev in self._stream_graph(
            ctx,
            resume_cmd,
            emit_turn_started=False,
            seed_history=False,
            already_rejected_call_ids=pre_rejected,
        ):
            yield ev
