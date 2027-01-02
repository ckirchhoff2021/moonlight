"""Session CRUD, turn execution, attachments, git files, SSE/WS streaming, approvals, and artifacts."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import subprocess
import time
import urllib.parse
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    Body,
    File,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from moonlight.config import ensure_home_dirs, redact_secrets
from moonlight.daemon.state import ActiveSessionTurn, DaemonState
from moonlight.dispatch.parsers import discover_extra_output_roots, extract_artifacts_from_text
from moonlight.events import EventType, MoonlightEvent
from moonlight.runtime.approval import ApprovalFSM, extract_shell_command_prefix
from moonlight.runtime.compact import compact_messages
from moonlight.runtime.context_meter import (
    compute_session_context_stats,
    sanitize_base64_for_display,
    slice_active_context_messages,
)
from moonlight.runtime.engine import ApprovalDecision, TurnContext
from moonlight.runtime.instructions import (
    build_pinned_memories_prompt,
    build_workspace_instructions_prompt,
)
from moonlight.runtime.slash_workflows import expand_slash_workflow, list_slash_workflows
from moonlight.storage.db import ApprovalRecord, SessionRecord

router = APIRouter()


def _state_from_request(request: Request) -> DaemonState:
    return request.app.state.daemon


def _state_from_ws(ws: WebSocket) -> DaemonState:
    return ws.app.state.daemon


def _build_session_system_prompt_bundle(
    state: DaemonState,
    session_cwd: Path,
) -> tuple[str, list[dict[str, Any]], int]:
    base_system_prompt = (
        "You are Moonlight, a local AI agent platform for Apple Silicon.\n"
        "Operate cleanly in the assigned workspace, verify edits with tests when relevant, "
        "respect permission modes, and avoid exposing secrets."
    )
    sections = [base_system_prompt]
    instr_block, instr_meta = build_workspace_instructions_prompt(session_cwd, paths=state.paths)
    if instr_block:
        sections.append(instr_block)
    mem_block, mem_count = build_pinned_memories_prompt(state.storage, session_cwd)
    if mem_block:
        sections.append(mem_block)
    skills_prompt = state.skills_scanner.build_skills_system_prompt(cwd=session_cwd)
    if skills_prompt:
        sections.append(skills_prompt)
    return "\n\n".join(sections), instr_meta, mem_count


def _build_session_system_prompt(state: DaemonState, session_cwd: Path) -> str:
    prompt, _, _ = _build_session_system_prompt_bundle(state, session_cwd)
    return prompt


def _effective_session_model(state: DaemonState, session: SessionRecord) -> str:
    if session.model_override:
        return session.model_override
    brain_route = state.config.routing.get("brain")
    if brain_route and brain_route.primary:
        return brain_route.primary
    return ""


def _resolve_provider_context_window(state: DaemonState, model_spec: str) -> int | None:
    if not model_spec:
        return None
    pid = model_spec.split("/", 1)[0].strip() if "/" in model_spec else model_spec.strip()
    prov = state.config.providers.get(pid)
    if prov is not None and prov.context_window:
        return prov.context_window
    return None


def _compute_session_context(
    state: DaemonState,
    session: SessionRecord,
    messages: list[Any] | None = None,
) -> dict[str, Any]:
    msg_list = messages if messages is not None else state.storage.list_messages(session.id)
    session_cwd = Path(session.cwd).expanduser() if session.cwd else Path.cwd()
    sys_prompt, instr_meta, mem_count = _build_session_system_prompt_bundle(state, session_cwd)
    eff_model = _effective_session_model(state, session)
    ctx_override = _resolve_provider_context_window(state, eff_model)
    stats = compute_session_context_stats(
        msg_list,
        system_prompt=sys_prompt,
        model_id=eff_model,
        cumulative_tokens=session.token_usage,
        context_limit_override=ctx_override,
    )
    stats["loaded_instructions"] = instr_meta
    stats["loaded_pinned_memories"] = mem_count
    return stats


def _session_to_dto(rec: SessionRecord) -> dict[str, Any]:
    return rec.model_dump(mode="json")


def _approval_to_dto(rec: ApprovalRecord) -> dict[str, Any]:
    data = rec.model_dump(mode="json")
    data["approval_id"] = rec.id
    return data


class CreateSessionReq(BaseModel):
    title: str = "New Session"
    cwd: str | None = None
    engine: Literal["deepagents", "native"] | None = None
    mode: Literal["plan", "accept-edits", "auto"] | None = None
    model_override: str | None = None
    mount_skills: list[str] = Field(default_factory=list)
    mount_mode: Literal["symlink", "copy"] = "symlink"


class UpdateSessionReq(BaseModel):
    title: str | None = None
    cwd: str | None = None
    engine: Literal["deepagents", "native"] | None = None
    mode: Literal["plan", "accept-edits", "auto"] | None = None
    model_override: str | None = None
    pinned: bool | None = None
    archived: bool | None = None


class SendMessageReq(BaseModel):
    content: str
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    mode: Literal["plan", "accept-edits", "auto"] | None = None
    engine: Literal["deepagents", "native"] | None = None
    model_override: str | None = None


class ApprovalDecisionReq(BaseModel):
    decision: Literal["allow_once", "allow_session", "deny"]
    reason: str = ""


class FeedbackReq(BaseModel):
    message_id: str
    feedback: int


class CancelReq(BaseModel):
    turn_id: str | None = None


async def _emit_session_event(state: DaemonState, engine: Any, event: MoonlightEvent) -> None:
    state.record_session_event(event)
    if getattr(engine, "event_bus", None) is not state.event_bus:
        await state.event_bus.publish(event)
    elif event.type in {
        EventType.TURN_COMPLETED,
        EventType.TURN_FAILED,
        EventType.TURN_CANCELLED,
    }:
        # Terminal events are buffered in _consume_turn_stream and published after persistence
        await state.event_bus.publish(event)


def _persist_event(state: DaemonState, event: MoonlightEvent) -> None:
    if event.session_id:
        state.storage.append_event(
            event.session_id,
            event_type=event.type.value,
            payload=event.data,
            turn_id=event.turn_id,
            created_at=event.timestamp,
        )


def _record_tool_in_map(
    tools_by_id: dict[str, dict[str, Any]],
    event: MoonlightEvent,
) -> None:
    d = event.data or {}
    tc_id = str(d.get("tool_call_id") or d.get("call_id") or "")
    tool_name = str(d.get("tool_name") or d.get("name") or "")
    key = tc_id or f"{tool_name}_{len(tools_by_id)}"
    entry = tools_by_id.setdefault(
        key,
        {
            "tool_call_id": tc_id or key,
            "tool_name": tool_name,
            "args": d.get("args") or {},
            "status": "proposed",
            "output": "",
        },
    )
    if tool_name and not entry.get("tool_name"):
        entry["tool_name"] = tool_name
    if d.get("args"):
        entry["args"] = d["args"]

    if event.type == EventType.TOOL_STARTED:
        entry["status"] = "running"
    elif event.type == EventType.TOOL_OUTPUT_DELTA:
        combined = str(entry.get("output") or "") + str(d.get("delta") or d.get("output") or "")
        entry["output"] = sanitize_base64_for_display(combined)
    elif event.type == EventType.TOOL_APPROVAL_REQUIRED:
        entry["status"] = "approval_required"
    elif event.type == EventType.TOOL_APPROVED:
        entry["status"] = "approved"
    elif event.type == EventType.TOOL_REJECTED:
        entry["status"] = "rejected"
        entry["error"] = str(d.get("reason") or "Rejected")
    elif event.type == EventType.TOOL_COMPLETED:
        entry["status"] = "completed" if d.get("ok", True) else "failed"
        if "output" in d and d["output"] is not None:
            entry["output"] = sanitize_base64_for_display(str(d["output"]))
        if d.get("diff"):
            entry["diff"] = d["diff"]
        if d.get("error"):
            entry["error"] = d["error"]


async def _consume_turn_stream(
    state: DaemonState,
    engine: Any,
    active_turn: ActiveSessionTurn,
    stream: AsyncIterator[MoonlightEvent],
) -> None:
    session_id = active_turn.ctx.session_id
    turn_id = active_turn.turn_id
    t0 = time.monotonic()

    text_parts: list[str] = []
    thinking_parts: list[str] = []
    tools_by_id: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    emitted_artifact_paths: set[str] = set()
    model_used = active_turn.ctx.model_override or ""
    paused_for_approval = False
    terminal_event: MoonlightEvent | None = None

    extra_output_roots = discover_extra_output_roots()

    async def _capture_media_artifacts_from_text(raw_text: str) -> None:
        if not raw_text:
            return
        found = extract_artifacts_from_text(
            raw_text,
            base_cwd=active_turn.ctx.cwd,
            outputs_root=state.config.outputs_root,
            extra_roots=extra_output_roots,
            existing_only=True,
        )
        for item in found:
            if item.kind not in {"image", "audio", "video"}:
                continue
            if item.path in emitted_artifact_paths:
                continue
            emitted_artifact_paths.add(item.path)
            rec = state.storage.create_artifact(
                session_id=session_id,
                kind=item.kind,
                path=item.path,
                mime_type=item.mime_type,
                title=item.title or Path(item.path).name,
                metadata={**item.metadata, "turn_id": turn_id},
            )
            art_ev = MoonlightEvent(
                session_id=session_id,
                turn_id=turn_id,
                type=EventType.ARTIFACT_CREATED,
                data={"artifact": rec.model_dump(mode="json")},
            )
            await _emit_session_event(state, engine, art_ev)
            _persist_event(state, art_ev)

    try:
        async for ev in stream:
            if ev.type in {
                EventType.TURN_COMPLETED,
                EventType.TURN_FAILED,
                EventType.TURN_CANCELLED,
            }:
                terminal_event = ev
                if ev.data.get("model"):
                    model_used = str(ev.data["model"])
                if ev.type == EventType.TURN_FAILED and ev.data.get("error"):
                    errors.append(str(ev.data["error"]))
                usage = ev.data.get("usage")
                if isinstance(usage, dict):
                    sess = state.storage.get_session(session_id)
                    if sess is not None:
                        prev = sess.token_usage
                        merged = {
                            "prompt_tokens": int(prev.get("prompt_tokens", 0))
                            + int(usage.get("prompt_tokens", 0)),
                            "completion_tokens": int(prev.get("completion_tokens", 0))
                            + int(usage.get("completion_tokens", 0)),
                            "total_tokens": int(prev.get("total_tokens", 0))
                            + int(usage.get("total_tokens", 0)),
                        }
                        state.storage.update_session(session_id, token_usage=merged)

                if not text_parts and ev.data.get("text"):
                    text_parts.append(str(ev.data["text"]))
                break

            await _emit_session_event(state, engine, ev)
            _persist_event(state, ev)

            if ev.type == EventType.ASSISTANT_TEXT_DELTA:
                delta = str(ev.data.get("delta") or ev.data.get("text") or "")
                if delta:
                    text_parts.append(delta)
            elif ev.type == EventType.ASSISTANT_THINKING_DELTA:
                delta = str(ev.data.get("delta") or ev.data.get("text") or "")
                if delta:
                    thinking_parts.append(delta)
            elif ev.type in {
                EventType.TOOL_PROPOSED,
                EventType.TOOL_STARTED,
                EventType.TOOL_OUTPUT_DELTA,
                EventType.TOOL_COMPLETED,
                EventType.TOOL_REJECTED,
                EventType.TOOL_APPROVED,
            }:
                _record_tool_in_map(tools_by_id, ev)
                if ev.type == EventType.TOOL_COMPLETED and ev.data.get("output"):
                    await _capture_media_artifacts_from_text(str(ev.data["output"]))
            elif ev.type == EventType.TOOL_APPROVAL_REQUIRED:
                _record_tool_in_map(tools_by_id, ev)
                aid = str(ev.data.get("approval_id") or uuid.uuid4().hex)
                active_turn.awaiting_approval_id = aid
                paused_for_approval = True
                if state.storage.get_approval(aid) is None:
                    state.storage.create_approval(
                        session_id,
                        approval_id=aid,
                        turn_id=turn_id,
                        tool_name=str(ev.data.get("tool_name") or ""),
                        action_category=str(ev.data.get("action_category") or "shell"),
                        args=dict(ev.data.get("args") or {}),
                        command_preview=str(ev.data.get("command_preview") or ""),
                    )
            elif ev.type == EventType.ARTIFACT_CREATED:
                art = ev.data.get("artifact")
                if isinstance(art, dict) and art.get("path"):
                    aid = art.get("id")
                    if not (aid and state.storage.get_artifact(str(aid))):
                        emitted_artifact_paths.add(str(art["path"]))
                        art_meta = dict(art.get("metadata") or {})
                        art_meta.setdefault("turn_id", turn_id)
                        state.storage.create_artifact(
                            artifact_id=str(aid) if aid else None,
                            session_id=session_id,
                            task_id=art.get("task_id"),
                            kind=str(art.get("kind") or "file"),
                            path=str(art["path"]),
                            mime_type=str(art.get("mime_type") or "application/octet-stream"),
                            title=str(art.get("title") or Path(str(art["path"])).name),
                            metadata=art_meta,
                        )

        if not paused_for_approval:
            final_text = "".join(text_parts)
            final_thinking = "".join(thinking_parts)
            tool_list = list(tools_by_id.values())

            failure_banner = ""
            if terminal_event is not None and terminal_event.type == EventType.TURN_FAILED:
                err_detail = str(terminal_event.data.get("error") or (errors[-1] if errors else "Unknown error"))
                failure_banner = f"> **Turn failed:** {err_detail}"
                for t in tool_list:
                    if t.get("status") in {"running", "proposed"}:
                        t["status"] = "failed"
                        t["error"] = err_detail
            elif terminal_event is not None and terminal_event.type == EventType.TURN_CANCELLED:
                reason = str(terminal_event.data.get("reason") or "Turn cancelled")
                failure_banner = f"> **Turn interrupted:** {reason}"
                for t in tool_list:
                    if t.get("status") in {"running", "proposed"}:
                        t["status"] = "failed"
                        t["error"] = reason

            if failure_banner:
                final_text = f"{final_text.rstrip()}\n\n{failure_banner}" if final_text.strip() else failure_banner

            if final_text:
                await _capture_media_artifacts_from_text(final_text)
            if final_text or final_thinking or tool_list:
                state.storage.add_message(
                    session_id,
                    turn_id=turn_id,
                    role="assistant",
                    content=final_text,
                    thinking=final_thinking,
                    tool_calls=tool_list,
                )

            duration_ms = int((time.monotonic() - t0) * 1000)
            state.storage.create_trace(
                session_id=session_id,
                turn_id=turn_id,
                engine=active_turn.engine_id,
                model_used=model_used,
                tool_sequence=[
                    {
                        "tool_name": t.get("tool_name", ""),
                        "status": t.get("status", ""),
                    }
                    for t in tool_list
                ],
                errors=errors,
                step_count=max(1, len(tool_list)),
                duration_ms=duration_ms,
            )

            if state.active_turns.get(session_id) is active_turn:
                state.active_turns.pop(session_id, None)

            if terminal_event is None:
                terminal_event = MoonlightEvent(
                    session_id=session_id,
                    turn_id=turn_id,
                    type=EventType.TURN_COMPLETED,
                    data={"text": final_text},
                )
            if terminal_event.type == EventType.TURN_COMPLETED:
                latest_sess = state.storage.get_session(session_id)
                if latest_sess is not None:
                    terminal_event.data = {
                        **dict(terminal_event.data or {}),
                        "context_stats": _compute_session_context(state, latest_sess),
                    }
            _persist_event(state, terminal_event)
            state.record_session_event(terminal_event)
            await state.event_bus.publish(terminal_event)
    except asyncio.CancelledError:
        if state.active_turns.get(session_id) is active_turn:
            state.active_turns.pop(session_id, None)
        # Preserve any partial text, thinking, and tool call logs collected before cancellation
        partial_text = "".join(text_parts).rstrip()
        partial_thinking = "".join(thinking_parts)
        tool_list = list(tools_by_id.values())
        cancel_reason = "Turn cancelled or interrupted (e.g. user stop or daemon restart)."
        for t in tool_list:
            if t.get("status") in {"running", "proposed"}:
                t["status"] = "failed"
                t["error"] = cancel_reason
        saved_text = (
            f"{partial_text}\n\n> **Turn interrupted:** {cancel_reason}"
            if partial_text
            else f"> **Turn interrupted:** {cancel_reason}"
        )
        state.storage.add_message(
            session_id,
            turn_id=turn_id,
            role="assistant",
            content=saved_text,
            thinking=partial_thinking,
            tool_calls=tool_list,
        )
        cancel_ev = MoonlightEvent(
            session_id=session_id,
            turn_id=turn_id,
            type=EventType.TURN_CANCELLED,
            data={"reason": cancel_reason},
        )
        _persist_event(state, cancel_ev)
        state.record_session_event(cancel_ev)
        await state.event_bus.publish(cancel_ev)
        raise
    except Exception as exc:  # noqa: BLE001
        if state.active_turns.get(session_id) is active_turn:
            state.active_turns.pop(session_id, None)
        secrets = state.config.get_secret_values(paths=state.paths)
        err_msg = redact_secrets(str(exc), secrets) or exc.__class__.__name__
        errors.append(err_msg)
        # Persist partial text, thinking, tool call logs, and error message so the chat UI never loses logs
        partial_text = "".join(text_parts).rstrip()
        partial_thinking = "".join(thinking_parts)
        tool_list = list(tools_by_id.values())
        for t in tool_list:
            if t.get("status") in {"running", "proposed"}:
                t["status"] = "failed"
                t["error"] = err_msg
        saved_text = (
            f"{partial_text}\n\n> **Turn failed:** {err_msg}"
            if partial_text
            else f"> **Turn failed:** {err_msg}"
        )
        state.storage.add_message(
            session_id,
            turn_id=turn_id,
            role="assistant",
            content=saved_text,
            thinking=partial_thinking,
            tool_calls=tool_list,
        )
        duration_ms = int((time.monotonic() - t0) * 1000)
        state.storage.create_trace(
            session_id=session_id,
            turn_id=turn_id,
            engine=active_turn.engine_id,
            model_used=model_used,
            tool_sequence=[
                {"tool_name": t.get("tool_name", ""), "status": t.get("status", "")}
                for t in tool_list
            ],
            errors=errors,
            step_count=max(1, len(tool_list)),
            duration_ms=duration_ms,
        )
        fail_ev = MoonlightEvent(
            session_id=session_id,
            turn_id=turn_id,
            type=EventType.TURN_FAILED,
            data={"error": err_msg},
        )
        _persist_event(state, fail_ev)
        state.record_session_event(fail_ev)
        await state.event_bus.publish(fail_ev)
    finally:
        if not paused_for_approval and state.active_turns.get(session_id) is active_turn:
            state.active_turns.pop(session_id, None)


async def _start_session_turn(
    state: DaemonState,
    session: SessionRecord,
    req: SendMessageReq,
) -> dict[str, Any]:
    lock = state.get_session_lock(session.id)
    async with lock:
        if state.is_session_busy(session.id):
            raise HTTPException(
                status_code=409,
                detail=f"Session {session.id} already has an active turn or pending approval",
            )

        # Apply optional runtime overrides on session
        patch_kwargs: dict[str, Any] = {}
        if req.mode and req.mode != session.mode:
            patch_kwargs["mode"] = req.mode
        if req.engine and req.engine != session.engine:
            patch_kwargs["engine"] = req.engine
        if "model_override" in req.model_fields_set and req.model_override != session.model_override:
            patch_kwargs["model_override"] = req.model_override
        if patch_kwargs:
            updated = state.storage.update_session(session.id, **patch_kwargs)
            if updated is not None:
                session = updated

        turn_id = uuid.uuid4().hex
        prior_messages = state.storage.list_messages(session.id)
        active_prior, _ = slice_active_context_messages(prior_messages)
        history = [
            {
                "role": m.role,
                "content": m.content,
            }
            for m in active_prior
            if m.role in {"user", "assistant", "system"}
        ]

        persisted_user_content = req.content
        if req.attachments:
            att_lines = "\n".join(
                f"- {a.get('filename', 'file')}: {a.get('path', '')} ({a.get('mime_type', '')})"
                for a in req.attachments
            )
            persisted_user_content = (
                f"{req.content}\n\n[Attachments]\n{att_lines}"
                if req.content.strip()
                else f"[Attachments]\n{att_lines}"
            )

        state.storage.add_message(
            session.id,
            turn_id=turn_id,
            role="user",
            content=persisted_user_content,
        )

        # Auto-title first turn if default title
        if session.title in {"", "New Session", "New Chat"} and req.content.strip():
            auto_title = req.content.strip().splitlines()[0][:60]
            updated = state.storage.update_session(session.id, title=auto_title)
            if updated is not None:
                session = updated

        mention = state.cli_registry.parse_cli_mention(req.content)
        expanded_workflow = expand_slash_workflow(
            req.content,
            current_mode=session.mode,  # type: ignore[arg-type]
            default_max_turns=state.config.runtime.max_turns,
        )
        effective_user_msg = (
            expanded_workflow.effective_prompt if expanded_workflow is not None else req.content
        )
        effective_mode = (
            expanded_workflow.effective_mode if expanded_workflow is not None else session.mode
        )
        effective_max_turns = (
            expanded_workflow.effective_max_turns
            if expanded_workflow is not None
            else state.config.runtime.max_turns
        )
        if req.attachments:
            att_lines = "\n".join(
                f"- {a.get('filename', 'file')}: {a.get('path', '')} ({a.get('mime_type', '')})"
                for a in req.attachments
            )
            effective_user_msg = f"{effective_user_msg}\n\n[Attachments]\n{att_lines}"

        session_cwd = Path(session.cwd).expanduser()
        full_system_prompt = _build_session_system_prompt(state, session_cwd)

        engine = state.get_engine(session.engine)
        ctx = TurnContext(
            session_id=session.id,
            turn_id=turn_id,
            user_message=effective_user_msg,
            cwd=session_cwd,
            mode=effective_mode,  # type: ignore[arg-type]
            model_override=session.model_override,
            system_prompt=full_system_prompt,
            history=history,
            session_allowlist=state.get_session_allowlist(session.id),
            attachments=list(req.attachments),
            explicit_cli_readonly=bool(mention.readonly_hint) if mention else False,
            max_turns=effective_max_turns,
        )

        active_turn = ActiveSessionTurn(
            turn_id=turn_id,
            engine_id=getattr(engine, "engine_id", session.engine),
            ctx=ctx,
        )
        state.active_turns[session.id] = active_turn
        stream = engine.run_turn(ctx)
        active_turn.task = asyncio.create_task(
            _consume_turn_stream(state, engine, active_turn, stream),
            name=f"moonlight-turn-{session.id}-{turn_id[:8]}",
        )
        # Allow task to schedule
        await asyncio.sleep(0)

    return {
        "turn_id": turn_id,
        "session_id": session.id,
        "status": "started",
    }


async def _resume_session_approval(
    state: DaemonState,
    session_id: str,
    approval_id: str,
    req: ApprovalDecisionReq,
) -> dict[str, Any]:
    approval = state.storage.get_approval(approval_id)
    if approval is None or approval.session_id != session_id:
        raise HTTPException(status_code=404, detail=f"Approval not found: {approval_id}")
    if approval.status != "pending":
        raise HTTPException(
            status_code=409,
            detail=f"Approval {approval_id} already resolved ({approval.status})",
        )

    lock = state.get_session_lock(session_id)
    async with lock:
        active_turn = state.active_turns.get(session_id)
        if active_turn is None:
            # Approval persisted from earlier or test; resolve in DB directly
            state.storage.resolve_approval(
                approval_id,
                status=req.decision,
                reason=req.reason,
            )
            return {"ok": True, "approval_id": approval_id, "decision": req.decision}

        if active_turn.task is not None and not active_turn.task.done():
            raise HTTPException(status_code=409, detail="Turn is currently executing")

        if req.decision == "allow_session":
            if approval.tool_name == "dispatch_cli_task" and approval.args.get("cli_name"):
                active_turn.ctx.session_allowlist.add(
                    f"dispatch:{approval.args['cli_name']}"
                )
            elif approval.tool_name in ("run_shell", "execute"):
                cmd = str(approval.args.get("command") or approval.args.get("cmd") or "")
                prefix = extract_shell_command_prefix(cmd)
                if prefix:
                    active_turn.ctx.session_allowlist.add(f"shell_prefix:{prefix}")
                else:
                    cat = ApprovalFSM.action_category_for_tool(
                        approval.tool_name, approval.args, active_turn.ctx.cwd
                    )
                    active_turn.ctx.session_allowlist.add(cat)
                    active_turn.ctx.session_allowlist.add(approval.tool_name)
            else:
                cat = ApprovalFSM.action_category_for_tool(
                    approval.tool_name, approval.args, active_turn.ctx.cwd
                )
                active_turn.ctx.session_allowlist.add(cat)
                active_turn.ctx.session_allowlist.add(approval.tool_name)

        state.storage.resolve_approval(
            approval_id,
            status=req.decision,
            reason=req.reason,
        )
        active_turn.awaiting_approval_id = None
        engine = state.get_engine(active_turn.engine_id)
        stream = engine.resume_approval(
            active_turn.ctx,
            approval_id,
            ApprovalDecision(decision=req.decision, reason=req.reason),
        )
        active_turn.task = asyncio.create_task(
            _consume_turn_stream(state, engine, active_turn, stream),
            name=f"moonlight-resume-{session_id}-{approval_id[:8]}",
        )
        await asyncio.sleep(0)

    return {"ok": True, "approval_id": approval_id, "decision": req.decision}


async def _cancel_session_turn(
    state: DaemonState,
    session_id: str,
    turn_id: str | None = None,
) -> dict[str, Any]:
    active_turn = state.active_turns.get(session_id)
    if active_turn is None:
        return {"ok": True, "cancelled": False}

    target_turn_id = turn_id or active_turn.turn_id
    active_turn.cancel_requested = True
    engine = state.get_engine(active_turn.engine_id)
    await engine.cancel(session_id, target_turn_id)

    if active_turn.awaiting_approval_id:
        state.storage.resolve_approval(
            active_turn.awaiting_approval_id,
            status="deny",
            reason="Cancelled by user",
        )
        active_turn.awaiting_approval_id = None
        cancel_ev = MoonlightEvent(
            session_id=session_id,
            turn_id=target_turn_id,
            type=EventType.TURN_CANCELLED,
            data={"reason": "Cancelled by user"},
        )
        _persist_event(state, cancel_ev)
        state.record_session_event(cancel_ev)
        await state.event_bus.publish(cancel_ev)

    if active_turn.task is not None and not active_turn.task.done():
        active_turn.task.cancel()
        try:
            await active_turn.task
        except asyncio.CancelledError:
            pass

    if state.active_turns.get(session_id) is active_turn:
        state.active_turns.pop(session_id, None)
    return {"ok": True, "cancelled": True, "turn_id": target_turn_id}


# ------------------------------------------------------------------
# REST Endpoints
# ------------------------------------------------------------------


@router.get("/api/v1/workflows/slash")
async def get_slash_workflows() -> dict[str, Any]:
    """List built-in Antigravity-style workflow slash commands."""
    return {"workflows": list_slash_workflows()}


@router.get("/api/v1/sessions")
async def list_sessions(
    request: Request,
    cwd: str | None = None,
    include_archived: bool = False,
    limit: int = 100,
) -> list[dict[str, Any]]:
    state = _state_from_request(request)
    sessions = state.storage.list_sessions(
        include_archived=include_archived,
        cwd=cwd,
        limit=limit,
    )
    return [_session_to_dto(s) for s in sessions]


@router.post("/api/v1/sessions")
async def create_session(
    request: Request,
    req: Annotated[CreateSessionReq, Body(default_factory=CreateSessionReq)],
) -> dict[str, Any]:
    state = _state_from_request(request)
    ensure_home_dirs(state.paths)
    raw_cwd = (req.cwd or os.getcwd()).strip()
    if raw_cwd.startswith("~"):
        raw_cwd = os.path.expanduser(raw_cwd)
    if os.path.isdir(raw_cwd):
        raw_cwd = os.path.realpath(raw_cwd)

    rec = state.storage.create_session(
        title=req.title or "New Session",
        cwd=raw_cwd,
        engine=req.engine or state.config.runtime.default_engine,
        mode=req.mode or state.config.runtime.default_mode,
        model_override=req.model_override,
    )

    if req.mount_skills and os.path.isdir(rec.cwd):
        seen_names: set[str] = set()
        for raw_name in req.mount_skills:
            name = raw_name.strip()
            if not name or name in seen_names:
                continue
            seen_names.add(name)
            try:
                state.skills_scanner.mount_skill_to_workspace(
                    name,
                    rec.cwd,
                    mode=req.mount_mode,
                )
            except (FileExistsError, KeyError, FileNotFoundError, ValueError):
                # Do not abort session creation if a skill is already local or missing
                continue

    return _session_to_dto(rec)


def _backfill_session_media_artifacts(
    state: DaemonState,
    session: SessionRecord,
    messages: list[dict[str, Any]],
    existing_artifacts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Ensure any existing local image/audio/video files referenced in session messages are registered as artifacts."""
    seen_paths = {str(a.get("path") or "") for a in existing_artifacts if a.get("path")}
    extra_roots = discover_extra_output_roots()
    base_cwd = Path(session.cwd).expanduser() if session.cwd else None
    result = list(existing_artifacts)

    for msg in messages:
        if msg.get("role") == "user":
            continue
        blobs: list[str] = []
        if msg.get("content"):
            blobs.append(str(msg["content"]))
        for tc in msg.get("tool_calls") or []:
            if isinstance(tc, dict) and tc.get("output"):
                blobs.append(str(tc["output"]))
        if not blobs:
            continue
        combined = "\n".join(blobs)
        found = extract_artifacts_from_text(
            combined,
            base_cwd=base_cwd,
            outputs_root=state.config.outputs_root,
            extra_roots=extra_roots,
            existing_only=True,
        )
        turn_id = str(msg.get("turn_id") or "")
        for item in found:
            if item.kind not in {"image", "audio", "video"}:
                continue
            if item.path in seen_paths:
                continue
            seen_paths.add(item.path)
            rec = state.storage.create_artifact(
                session_id=session.id,
                kind=item.kind,
                path=item.path,
                mime_type=item.mime_type,
                title=item.title or Path(item.path).name,
                metadata={**item.metadata, "turn_id": turn_id},
            )
            result.append(rec.model_dump(mode="json"))
    return result


@router.get("/api/v1/sessions/{session_id}")
async def get_session(request: Request, session_id: str) -> dict[str, Any]:
    state = _state_from_request(request)
    session = state.storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    msg_records = state.storage.list_messages(session_id)
    messages = [m.model_dump(mode="json") for m in msg_records]
    for msg in messages:
        for tc in msg.get("tool_calls") or []:
            if isinstance(tc, dict) and isinstance(tc.get("output"), str):
                out_str = tc["output"]
                if len(out_str) > 32_768 or ";base64," in out_str or "'base64':" in out_str or '"base64":' in out_str:
                    tc["output"] = sanitize_base64_for_display(out_str)
    artifacts = [
        a.model_dump(mode="json") for a in state.storage.list_artifacts(session_id=session_id)
    ]
    artifacts = _backfill_session_media_artifacts(state, session, messages, artifacts)
    pending = [
        _approval_to_dto(a)
        for a in state.storage.list_approvals(session_id, status="pending")
    ]
    return {
        "session": _session_to_dto(session),
        "messages": messages,
        "artifacts": artifacts,
        "pending_approvals": pending,
        "context_stats": _compute_session_context(state, session, msg_records),
    }


@router.get("/api/v1/sessions/{session_id}/context")
async def get_session_context(request: Request, session_id: str) -> dict[str, Any]:
    state = _state_from_request(request)
    session = state.storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    return _compute_session_context(state, session)


@router.patch("/api/v1/sessions/{session_id}")
async def update_session(
    request: Request,
    session_id: str,
    req: UpdateSessionReq,
) -> dict[str, Any]:
    state = _state_from_request(request)
    existing = state.storage.get_session(session_id)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")

    kwargs: dict[str, Any] = {}
    if "title" in req.model_fields_set and req.title is not None:
        kwargs["title"] = req.title
    if "cwd" in req.model_fields_set and req.cwd is not None:
        raw_cwd = req.cwd.strip()
        if raw_cwd.startswith("~"):
            raw_cwd = os.path.expanduser(raw_cwd)
        if os.path.isdir(raw_cwd):
            raw_cwd = os.path.realpath(raw_cwd)
        existing_cwd = existing.cwd.strip()
        if existing_cwd.startswith("~"):
            existing_cwd = os.path.expanduser(existing_cwd)
        if os.path.isdir(existing_cwd):
            existing_cwd = os.path.realpath(existing_cwd)
        if raw_cwd != existing_cwd:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Session workspace directory (cwd) is locked once created. "
                    "Start a new session to work in another folder."
                ),
            )
    if "engine" in req.model_fields_set and req.engine is not None:
        kwargs["engine"] = req.engine
    if "mode" in req.model_fields_set and req.mode is not None:
        kwargs["mode"] = req.mode
    if "model_override" in req.model_fields_set:
        kwargs["model_override"] = req.model_override
    if "pinned" in req.model_fields_set and req.pinned is not None:
        kwargs["pinned"] = req.pinned
    if "archived" in req.model_fields_set and req.archived is not None:
        kwargs["archived"] = req.archived

    updated = state.storage.update_session(session_id, **kwargs)
    assert updated is not None
    return _session_to_dto(updated)


@router.delete("/api/v1/sessions/{session_id}")
async def delete_session(request: Request, session_id: str) -> dict[str, Any]:
    state = _state_from_request(request)
    await _cancel_session_turn(state, session_id)
    deleted = state.storage.delete_session(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    state.session_locks.pop(session_id, None)
    state.session_allowlists.pop(session_id, None)
    return {"ok": True}


@router.post("/api/v1/sessions/{session_id}/messages")
async def send_message(
    request: Request,
    session_id: str,
    req: SendMessageReq,
) -> dict[str, Any]:
    state = _state_from_request(request)
    session = state.storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    return await _start_session_turn(state, session, req)


@router.post("/api/v1/sessions/{session_id}/attachments")
async def upload_attachment(
    request: Request,
    session_id: str,
    file: Annotated[UploadFile, File(...)],
) -> dict[str, Any]:
    state = _state_from_request(request)
    session = state.storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")

    ensure_home_dirs(state.paths)
    att_dir = state.paths.attachments_dir / session_id
    att_dir.mkdir(parents=True, exist_ok=True)

    att_id = uuid.uuid4().hex
    raw_name = Path(file.filename or "attachment").name
    safe_name = "".join(c if c.isalnum() or c in "._-" else "_" for c in raw_name) or "file"
    dest_path = (att_dir / f"{att_id}_{safe_name}").resolve()
    if not dest_path.is_relative_to(att_dir.resolve()):
        raise HTTPException(status_code=403, detail="Invalid attachment filename")

    content = await file.read()
    dest_path.write_bytes(content)

    mime_type = (
        file.content_type
        or mimetypes.guess_type(safe_name)[0]
        or "application/octet-stream"
    )
    return {
        "id": att_id,
        "filename": raw_name,
        "path": str(dest_path),
        "mime_type": mime_type,
        "size_bytes": len(content),
    }


def _collect_git_files_sync(cwd_path: Path) -> dict[str, Any]:
    if not cwd_path.is_dir():
        return {"cwd": str(cwd_path), "is_git_repo": False, "files": []}

    try:
        probe = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=str(cwd_path),
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"cwd": str(cwd_path), "is_git_repo": False, "files": []}

    if probe.returncode != 0 or probe.stdout.strip() != "true":
        return {"cwd": str(cwd_path), "is_git_repo": False, "files": []}

    status_proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(cwd_path),
        capture_output=True,
        text=True,
        timeout=5.0,
        check=False,
    )
    files: list[dict[str, str]] = []
    for line in status_proc.stdout.splitlines():
        if len(line) < 4:
            continue
        code = line[:2]
        rel_path = line[3:].strip()
        if " -> " in rel_path:
            rel_path = rel_path.split(" -> ", 1)[1].strip()
        if "?" in code:
            st = "?"
        elif "D" in code:
            st = "D"
        elif "A" in code:
            st = "A"
        else:
            st = "M"

        diff_text = ""
        if st != "?":
            diff_proc = subprocess.run(
                ["git", "diff", "HEAD", "--", rel_path],
                cwd=str(cwd_path),
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            diff_text = diff_proc.stdout[:16000]
        files.append({"path": rel_path, "status": st, "diff": diff_text})

    return {"cwd": str(cwd_path), "is_git_repo": True, "files": files}


@router.get("/api/v1/sessions/{session_id}/files")
async def get_session_files(request: Request, session_id: str) -> dict[str, Any]:
    state = _state_from_request(request)
    session = state.storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")

    cwd_path = Path(session.cwd).expanduser()
    return await asyncio.to_thread(_collect_git_files_sync, cwd_path)


@router.post("/api/v1/sessions/{session_id}/feedback")
async def post_feedback(
    request: Request,
    session_id: str,
    req: FeedbackReq,
) -> dict[str, Any]:
    state = _state_from_request(request)
    msg = state.storage.get_message(req.message_id)
    if msg is None or msg.session_id != session_id:
        raise HTTPException(status_code=404, detail=f"Message not found: {req.message_id}")
    fb_val = None if req.feedback == 0 else (1 if req.feedback > 0 else -1)
    state.storage.update_message_feedback(req.message_id, fb_val)
    if msg.turn_id:
        for tr in state.storage.list_traces(session_id=session_id):
            if tr.turn_id == msg.turn_id:
                state.storage.update_trace_feedback(tr.id, fb_val)
    return {"ok": True}


@router.post("/api/v1/sessions/{session_id}/compact")
async def compact_session(request: Request, session_id: str) -> dict[str, Any]:
    state = _state_from_request(request)
    session = state.storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")

    msgs = [
        {
            "role": m.role,
            "content": m.content,
            "tool_calls": m.tool_calls,
        }
        for m in state.storage.list_messages(session_id)
    ]
    res = await compact_messages(
        msgs,
        config=state.config,
        paths=state.paths,
        router=state.router,
        storage=state.storage,
        session_id=session_id,
    )
    # Reset DeepAgents LangGraph checkpoint so the next turn re-seeds from the compacted history
    checkpoint_reset = False
    for eng in state.engines.values():
        reset_fn = getattr(eng, "reset_session_checkpoint", None)
        if callable(reset_fn):
            did_reset = await reset_fn(session_id)
            if did_reset:
                checkpoint_reset = True

    return {
        "ok": True,
        "summary": res.summary,
        "compacted_count": res.compacted_count,
        "used_llm": res.used_llm,
        "model_used": res.model_used,
        "checkpoint_reset": checkpoint_reset,
        "context_stats": _compute_session_context(state, session),
    }


@router.post("/api/v1/sessions/{session_id}/cancel")
async def cancel_session(
    request: Request,
    session_id: str,
    req: Annotated[CancelReq, Body(default_factory=CancelReq)],
) -> dict[str, Any]:
    state = _state_from_request(request)
    session = state.storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    return await _cancel_session_turn(state, session_id, turn_id=req.turn_id)


@router.post("/api/v1/sessions/{session_id}/approvals/{approval_id}")
async def respond_approval(
    request: Request,
    session_id: str,
    approval_id: str,
    req: ApprovalDecisionReq,
) -> dict[str, Any]:
    state = _state_from_request(request)
    session = state.storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
    return await _resume_session_approval(state, session_id, approval_id, req)


@router.get("/api/v1/sessions/{session_id}/events")
async def stream_session_events(
    request: Request,
    session_id: str,
    after_id: int = 0,
    replay: bool = False,
) -> StreamingResponse:
    state = _state_from_request(request)
    session = state.storage.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")

    async def _sse_generator() -> AsyncIterator[str]:
        if replay:
            for ev_rec in state.storage.list_events(session_id, after_id=after_id):
                payload = json.dumps(
                    {
                        "id": str(ev_rec.id),
                        "session_id": ev_rec.session_id,
                        "turn_id": ev_rec.turn_id,
                        "type": ev_rec.type,
                        "timestamp": ev_rec.created_at,
                        "data": ev_rec.payload,
                    },
                    ensure_ascii=False,
                )
                yield f"event: {ev_rec.type}\ndata: {payload}\n\n"

        async with state.event_bus.subscribe(f"session:{session_id}") as queue:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: {ev.type.value}\ndata: {ev.to_ndjson()}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"

    return StreamingResponse(
        _sse_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.websocket("/ws/sessions/{session_id}")
async def ws_session(ws: WebSocket, session_id: str) -> None:
    state = _state_from_ws(ws)
    session = state.storage.get_session(session_id)
    if session is None:
        await ws.close(code=4404, reason="Session not found")
        return

    stop_event = asyncio.Event()
    async with state.event_bus.subscribe(f"session:{session_id}") as queue:
        await ws.accept()
        seen_ids: set[str] = set()
        for past_ev in state.get_recent_session_events(session_id):
            if past_ev.id not in seen_ids:
                seen_ids.add(past_ev.id)
                await ws.send_json(past_ev.to_dict())

        async def _sender() -> None:
            while not stop_event.is_set():
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=0.5)
                    if ev.id not in seen_ids:
                        seen_ids.add(ev.id)
                        await ws.send_json(ev.to_dict())
                except TimeoutError:
                    continue

        sender_task = asyncio.create_task(_sender())
        try:
            while True:
                raw = await ws.receive_json()
                if not isinstance(raw, dict):
                    continue
                msg_type = str(raw.get("type") or "")
                if msg_type == "ping":
                    await ws.send_json({"type": "pong"})
                elif msg_type == "message.send":
                    current_session = state.storage.get_session(session_id)
                    if current_session is None:
                        break
                    try:
                        req_kwargs: dict[str, Any] = {
                            "content": str(raw.get("content") or ""),
                            "attachments": list(raw.get("attachments") or []),
                            "mode": raw.get("mode"),
                            "engine": raw.get("engine"),
                        }
                        if "model_override" in raw:
                            req_kwargs["model_override"] = raw["model_override"]
                        req = SendMessageReq(**req_kwargs)
                        await _start_session_turn(state, current_session, req)
                    except HTTPException as exc:
                        err_ev = MoonlightEvent(
                            session_id=session_id,
                            turn_id="",
                            type=EventType.TURN_FAILED,
                            data={"error": str(exc.detail), "status_code": exc.status_code},
                        )
                        await ws.send_json(err_ev.to_dict())
                elif msg_type == "approval.respond":
                    approval_id = str(raw.get("approval_id") or "")
                    decision = str(raw.get("decision") or "deny")
                    reason = str(raw.get("reason") or "")
                    try:
                        req_app = ApprovalDecisionReq(
                            decision=decision,  # type: ignore[arg-type]
                            reason=reason,
                        )
                        await _resume_session_approval(state, session_id, approval_id, req_app)
                    except HTTPException as exc:
                        err_ev = MoonlightEvent(
                            session_id=session_id,
                            turn_id="",
                            type=EventType.TURN_FAILED,
                            data={"error": str(exc.detail), "status_code": exc.status_code},
                        )
                        await ws.send_json(err_ev.to_dict())
                elif msg_type == "turn.cancel":
                    await _cancel_session_turn(
                        state, session_id, turn_id=raw.get("turn_id")
                    )
        except WebSocketDisconnect:
            pass
        finally:
            stop_event.set()
            sender_task.cancel()
            try:
                await sender_task
            except asyncio.CancelledError:
                pass


def _allowed_content_roots(state: DaemonState, session_id: str | None = None) -> list[Path]:
    outputs_root = Path(os.path.realpath(state.config.outputs_root.expanduser()))
    roots: list[Path] = [
        outputs_root,
        Path(os.path.realpath(state.paths.attachments_dir)),
        Path(os.path.realpath(state.paths.evolution_dir)),
        Path(os.path.realpath(state.paths.logs_dir)),
        *discover_extra_output_roots(),
    ]
    if session_id:
        sess = state.storage.get_session(session_id)
        if sess is not None and sess.cwd:
            roots.append(Path(os.path.realpath(Path(sess.cwd).expanduser())))
    return roots


def _assert_safe_content_target(
    state: DaemonState,
    raw_path: str,
    *,
    session_id: str | None = None,
    include_all_session_cwds: bool = False,
) -> Path:
    resolved_raw = raw_path
    candidate = Path(os.path.realpath(os.path.expanduser(resolved_raw)))
    if not candidate.is_file() and "%" in resolved_raw:
        unquoted = urllib.parse.unquote(resolved_raw)
        alt = Path(os.path.realpath(os.path.expanduser(unquoted)))
        if alt.is_file():
            candidate = alt
    target = candidate
    home_root = Path(os.path.realpath(state.paths.home))

    # Explicitly block sensitive internal files inside MOONLIGHT_HOME or .env anywhere
    if target.name == ".env" or target.name.startswith(".env."):
        raise HTTPException(status_code=403, detail="Forbidden: access to .env files is denied")
    if (target == home_root or target.is_relative_to(home_root)) and (
        target.name in {".env", "config.toml", "daemon.pid"}
        or target.name.startswith(("moonlight.db", "checkpoints.db"))
    ):
        raise HTTPException(
            status_code=403,
            detail="Forbidden: access to internal Moonlight configuration or database files is denied",
        )

    allowed_roots = _allowed_content_roots(state, session_id=session_id)
    if include_all_session_cwds:
        for sess in state.storage.list_sessions(include_archived=True):
            if sess.cwd:
                allowed_roots.append(Path(os.path.realpath(Path(sess.cwd).expanduser())))

    if not any(target == root or target.is_relative_to(root) for root in allowed_roots):
        raise HTTPException(
            status_code=403,
            detail="Forbidden: artifact path is outside allowed outputs, workspace, or safe MOONLIGHT_HOME subdirectories",
        )

    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"Artifact file not found on disk: {target}")
    return target


@router.get("/api/v1/artifacts/{artifact_id}/content")
async def get_artifact_content(request: Request, artifact_id: str) -> FileResponse:
    state = _state_from_request(request)
    artifact = state.storage.get_artifact(artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail=f"Artifact not found: {artifact_id}")

    target = _assert_safe_content_target(state, artifact.path, session_id=artifact.session_id)
    media_type = (
        artifact.mime_type
        or mimetypes.guess_type(target.name)[0]
        or "application/octet-stream"
    )
    return FileResponse(path=str(target), media_type=media_type, filename=target.name)


_PREVIEW_MEDIA_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".svg",
    ".bmp",
    ".wav",
    ".mp3",
    ".m4a",
    ".ogg",
    ".flac",
    ".mp4",
    ".webm",
    ".mov",
}


@router.get("/api/v1/media/preview")
async def get_local_media_preview(request: Request, path: str) -> FileResponse:
    """Serve safe inline previews for generated local image/audio/video files referenced in chat."""
    state = _state_from_request(request)
    target = _assert_safe_content_target(state, path, include_all_session_cwds=True)
    if target.suffix.lower() not in _PREVIEW_MEDIA_EXTS:
        raise HTTPException(status_code=403, detail="Forbidden: only media files can be previewed via this endpoint")
    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(path=str(target), media_type=media_type, filename=target.name)
