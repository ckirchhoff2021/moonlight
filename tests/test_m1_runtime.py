"""M1 Runtime & Workspace Tools tests (fully offline via mock BaseChatModel & httpx.MockTransport)."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import BaseModel, Field

from moonlight.config import MoonlightConfig, MoonlightPaths, RoleRouteConfig, load_config
from moonlight.events import EventBus, EventType
from moonlight.runtime import (
    ApprovalDecision,
    ApprovalFSM,
    DeepAgentsEngine,
    HttpxLLMClient,
    ModelRouter,
    NativeEngine,
    TurnContext,
    compact_messages,
    extractive_summarize,
)
from moonlight.storage import Storage
from moonlight.tools import (
    DEEPAGENTS_BUILTIN_COLLISIONS,
    ToolRegistry,
    ToolSpec,
    build_default_registry,
    edit_file,
    list_dir,
    read_file,
    run_shell,
    search_files,
    update_plan,
    write_file,
)

# ---------------------------------------------------------------------------
# Helpers & Mock Models
# ---------------------------------------------------------------------------


class ScriptedFakeChatModel(BaseChatModel):
    """Deterministic BaseChatModel for testing DeepAgentsEngine offline."""

    scripted_messages: list[AIMessage]
    call_index: int = 0
    bound_tool_names: list[str] = Field(default_factory=list)
    seen_message_batches: list[list[str]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-fake"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedFakeChatModel:
        names: list[str] = []
        for t in tools or []:
            if hasattr(t, "name"):
                names.append(str(t.name))
            elif isinstance(t, dict):
                names.append(str(t.get("name") or t.get("function", {}).get("name", "")))
        self.bound_tool_names = names
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_message_batches.append([str(getattr(m, "content", "")) for m in messages])
        idx = min(self.call_index, len(self.scripted_messages) - 1)
        self.call_index += 1
        msg = self.scripted_messages[idx]
        return ChatResult(generations=[ChatGeneration(message=msg)])


class FailingFakeChatModel(BaseChatModel):
    """Fake BaseChatModel that raises a retriable error on _generate."""

    error_exc: Any

    @property
    def _llm_type(self) -> str:
        return "failing-fake"

    def bind_tools(self, tools: Any, **kwargs: Any) -> FailingFakeChatModel:
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise self.error_exc


def _build_test_config(monkeypatch: pytest.MonkeyPatch) -> MoonlightConfig:
    monkeypatch.setenv("BRAIN_API_KEY", "sk-test-brain-123456")
    monkeypatch.setenv("BRAIN_MODEL_NAME", "brain-model")
    monkeypatch.setenv("LITE_API_KEY", "sk-test-lite-123456")
    monkeypatch.setenv("LITE_MODEL_NAME", "lite-model")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai-123456")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-123456")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTestGemini12345678")
    cfg = load_config(readonly=True)
    cfg.providers["research_brain"].base_url = "https://mock-brain.local/v1"
    cfg.providers["research_lite"].base_url = "https://mock-lite.local/v1"
    cfg.providers["openai"].base_url = "https://mock-openai.local/v1"
    cfg.providers["anthropic"].base_url = "https://mock-anthropic.local"
    cfg.providers["gemini"].base_url = "https://mock-gemini.local"
    return cfg


# ---------------------------------------------------------------------------
# 1. ApprovalFSM Matrix & Blacklist
# ---------------------------------------------------------------------------


def test_approval_fsm_three_mode_matrix_and_blacklist(tmp_path: Path) -> None:
    cwd = tmp_path / "workspace"
    cwd.mkdir()
    outside = tmp_path / "outside.txt"

    # Read-only tools allowed in all modes
    for mode in ("plan", "accept-edits", "auto"):
        for tool in ("read_file", "list_dir", "search_files", "memory_search", "kb_search", "list_local_clis"):
            assert ApprovalFSM.classify_tool_call(mode, tool, {"path": "a.py"}, cwd, set()) == "allow"

    # Read-only shell allowlist allowed in plan & accept-edits & auto
    for cmd in (
        "ls -la",
        "pwd",
        "cat README.md",
        "head -n 10 a.py",
        "tail -f app.log",
        "git status",
        "git diff HEAD~1",
        "git log --oneline -n 5",
        "pytest -q",
        "which python",
        "echo hello",
    ):
        assert ApprovalFSM.classify_tool_call("plan", "run_shell", {"command": cmd}, cwd, set()) == "allow"
        assert ApprovalFSM.classify_tool_call("accept-edits", "execute", {"command": cmd}, cwd, set()) == "allow"

    # Redirection / subshell makes shell non-readonly
    assert ApprovalFSM.classify_tool_call("plan", "run_shell", {"command": "echo hi > out.txt"}, cwd, set()) == "deny"
    assert (
        ApprovalFSM.classify_tool_call("accept-edits", "run_shell", {"command": "echo hi > out.txt"}, cwd, set())
        == "require_approval"
    )

    # Dangerous shell blacklist denied in ALL modes (even auto + session_allowlist)
    dangerous_cmds = (
        "rm -rf /",
        "rm -rf /*",
        "sudo rm -rf /",
        "mkfs.ext4 /dev/disk2",
        "dd if=/dev/zero of=/dev/disk2",
        ":(){ :|:& };:",
        "git push --force origin main",
        "git push -f origin main",
        "shutdown -h now",
        "reboot",
    )
    for dcmd in dangerous_cmds:
        for mode in ("plan", "accept-edits", "auto"):
            assert (
                ApprovalFSM.classify_tool_call(
                    mode, "run_shell", {"command": dcmd}, cwd, {"shell", "run_shell"}
                )
                == "deny"
            ), f"Failed to deny {dcmd!r} in mode={mode}"

    # Workspace edits
    assert ApprovalFSM.classify_tool_call("plan", "write_file", {"path": "x.py"}, cwd, set()) == "deny"
    assert ApprovalFSM.classify_tool_call("accept-edits", "write_file", {"path": "x.py"}, cwd, set()) == "allow"
    assert ApprovalFSM.classify_tool_call("accept-edits", "edit_file", {"path": str(outside)}, cwd, set()) == "require_approval"
    assert ApprovalFSM.classify_tool_call("auto", "write_file", {"path": str(outside)}, cwd, set()) == "allow"

    # Local offline services
    assert ApprovalFSM.classify_tool_call("plan", "local_stt", {}, cwd, set()) == "deny"
    assert ApprovalFSM.classify_tool_call("accept-edits", "local_stt", {}, cwd, set()) == "allow"
    assert ApprovalFSM.classify_tool_call("auto", "local_image_gen", {}, cwd, set()) == "allow"

    # Mutating shell
    assert ApprovalFSM.classify_tool_call("plan", "run_shell", {"command": "touch a.txt"}, cwd, set()) == "deny"
    assert (
        ApprovalFSM.classify_tool_call("accept-edits", "run_shell", {"command": "touch a.txt"}, cwd, set())
        == "require_approval"
    )
    assert (
        ApprovalFSM.classify_tool_call("accept-edits", "run_shell", {"command": "touch a.txt"}, cwd, {"shell"})
        == "allow"
    )
    assert ApprovalFSM.classify_tool_call("auto", "run_shell", {"command": "touch a.txt"}, cwd, set()) == "allow"

    # External CLI dispatch (strictly per-CLI scoped)
    assert ApprovalFSM.classify_tool_call("plan", "dispatch_cli_task", {"cli_name": "codex"}, cwd, set()) == "deny"
    assert (
        ApprovalFSM.classify_tool_call("accept-edits", "dispatch_cli_task", {"cli_name": "codex"}, cwd, set())
        == "require_approval"
    )
    assert (
        ApprovalFSM.classify_tool_call(
            "accept-edits",
            "dispatch_cli_task",
            {"cli_name": "obsidian", "prompt_or_args": "search query=RL"},
            cwd,
            set(),
            explicit_cli_readonly=True,
        )
        == "allow"
    )
    assert (
        ApprovalFSM.classify_tool_call(
            "accept-edits",
            "dispatch_cli_task",
            {"cli_name": "codex", "prompt_or_args": "delete tests"},
            cwd,
            set(),
            explicit_cli_readonly=True,
        )
        == "require_approval"
    )
    assert (
        ApprovalFSM.classify_tool_call(
            "accept-edits", "cancel_task", {"task_id": "t1"}, cwd, set(), explicit_cli_readonly=True
        )
        == "require_approval"
    )
    # Per-CLI allowlist: dispatch:codex allows codex, NOT agy, and global "dispatch" does not bypass
    assert (
        ApprovalFSM.classify_tool_call(
            "accept-edits", "dispatch_cli_task", {"cli_name": "codex"}, cwd, {"dispatch"}
        )
        == "require_approval"
    )
    assert (
        ApprovalFSM.classify_tool_call(
            "accept-edits", "dispatch_cli_task", {"cli_name": "codex"}, cwd, {"dispatch:codex"}
        )
        == "allow"
    )
    assert (
        ApprovalFSM.classify_tool_call(
            "accept-edits", "dispatch_cli_task", {"cli_name": "agy"}, cwd, {"dispatch:codex"}
        )
        == "require_approval"
    )
    assert ApprovalFSM.classify_tool_call("auto", "dispatch_cli_task", {"cli_name": "codex"}, cwd, set()) == "allow"

    # Single & chaining and git write flags blocked in non-auto
    for bad_ro in (
        "ls & curl http://evil.example.com",
        "ls & /bin/rm -rf /",
        "git diff --output=/tmp/evil.patch",
        "git log -o /tmp/evil.log",
        "git diff --ext-diff",
    ):
        assert ApprovalFSM.classify_tool_call("plan", "run_shell", {"command": bad_ro}, cwd, set()) == "deny"

    # Obfuscated dangerous commands blocked in auto
    for obf in (
        "/bin/rm -rf /",
        "/usr/bin/rm -rf /*",
        "echo $(rm -rf /)",
        "echo `rm -rf /`",
        "rm -rf //",
        'rm -rf "/"',
    ):
        assert ApprovalFSM.classify_tool_call("auto", "run_shell", {"command": obf}, cwd, set()) == "deny"


# ---------------------------------------------------------------------------
# 2. ModelRouter Role Routing, Fallback & Provider Connection Testing
# ---------------------------------------------------------------------------


async def test_model_router_roles_fallback_and_test_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _build_test_config(monkeypatch)
    cfg.routing["brain"] = RoleRouteConfig(
        primary="research_brain/brain-model",
        fallbacks=["openai/gpt-4o", "local_qwen/qwen35-9b"],
    )

    # Role & model_override resolution
    router = ModelRouter(cfg)
    assert router.resolve("brain").target_id == "research_brain/brain-model"
    assert router.resolve("lite").target_id == "research_lite/lite-model"
    assert router.resolve("brain", model_override="local/qwen35-9b").target_id == "local_qwen/qwen35-9b"

    # Fallback on 429 -> 503 -> success on 3rd candidate
    seen_targets: list[str] = []

    async def _flaky_call(target: Any) -> str:
        seen_targets.append(target.target_id)
        req = httpx.Request("POST", f"{target.base_url}/chat/completions")
        if target.provider.id == "research_brain":
            resp = httpx.Response(429, request=req)
            raise httpx.HTTPStatusError("rate limited", request=req, response=resp)
        if target.provider.id == "openai":
            raise httpx.ReadTimeout("timed out", request=req)
        return f"ok-from-{target.target_id}"

    fb = await router.invoke_with_fallback("brain", _flaky_call)
    assert fb.value == "ok-from-local_qwen/qwen35-9b"
    assert fb.fallback_used is True
    assert seen_targets == [
        "research_brain/brain-model",
        "openai/gpt-4o",
        "local_qwen/qwen35-9b",
    ]
    assert len(fb.attempts) == 3 and fb.attempts[0].status_code == 429

    # test_provider_connection via MockTransport
    def _mock_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "mock-openai.local" and request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-4o"}, {"id": "gpt-4o-mini"}]})
        if request.url.host == "mock-anthropic.local" and request.url.path.endswith("/v1/models"):
            return httpx.Response(200, json={"data": [{"id": "claude-sonnet-4-20250514"}]})
        if request.url.host == "mock-gemini.local" and request.url.path.endswith("/v1beta/models"):
            return httpx.Response(200, json={"models": [{"name": "models/gemini-2.5-pro"}]})
        return httpx.Response(401, json={"error": "unauthorized"})

    probe_router = ModelRouter(cfg, transport=httpx.MockTransport(_mock_handler))
    res_oa = await probe_router.test_provider_connection("openai")
    assert res_oa.ok is True
    assert "gpt-4o" in res_oa.models
    assert res_oa.latency_ms >= 0.0

    res_ant = await probe_router.test_provider_connection("anthropic")
    assert res_ant.ok is True and "claude-sonnet-4-20250514" in res_ant.models

    res_gem = await probe_router.test_provider_connection("gemini")
    assert res_gem.ok is True and "gemini-2.5-pro" in res_gem.models

    # Missing key diagnostic
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    res_missing = await probe_router.test_provider_connection("deepseek")
    assert res_missing.ok is False and "DEEPSEEK_API_KEY" in res_missing.error


# ---------------------------------------------------------------------------
# 3. Workspace Tools & ToolRegistry
# ---------------------------------------------------------------------------


async def test_workspace_tools_and_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cwd = tmp_path / "proj"
    cwd.mkdir()

    # write_file + read_file + edit_file (with unified diff)
    w_out = write_file("hello.py", "def greet():\n    return 'hi'\n", cwd=str(cwd))
    assert "+def greet():" in w_out

    r_out = read_file("hello.py", offset=1, limit=10, cwd=str(cwd))
    assert "1: def greet():" in r_out

    e_out = edit_file("hello.py", "return 'hi'", "return 'hello'", cwd=str(cwd))
    assert "-    return 'hi'" in e_out
    assert "+    return 'hello'" in e_out

    # list_dir & search_files (force pure-Python fallback)
    ls_out = list_dir(".", depth=2, cwd=str(cwd))
    assert "hello.py" in ls_out

    monkeypatch.setattr("shutil.which", lambda _name: None)
    s_out = search_files("hello", path=".", glob="*.py", cwd=str(cwd))
    assert "hello.py:2:" in s_out

    # run_shell normal, timeout, and background
    sh_ok = await run_shell("echo moonlight-ok", cwd=str(cwd))
    assert "exit_code=0" in sh_ok and "moonlight-ok" in sh_ok

    sh_to = await run_shell("sleep 2", timeout=1, cwd=str(cwd))
    assert "timed out" in sh_to

    sh_bg = await run_shell("sleep 0.1", background=True, cwd=str(cwd))
    assert "Started background shell job" in sh_bg

    # update_plan
    plan_out = update_plan(
        [{"step": "Read code", "status": "completed"}, {"step": "Write tests", "status": "in_progress"}],
        explanation="Progress",
    )
    assert "[x] Read code" in plan_out and "[~] Write tests" in plan_out

    # ToolRegistry & optional module dynamic discovery
    class DummyArgs(BaseModel):
        q: str = Field(description="query")

    fake_mod = types.ModuleType("moonlight.tools.offline")

    def _build_tools(**_kwargs: Any) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="mock_offline_ping",
                description="Mock offline ping tool",
                args_schema=DummyArgs,
                func=lambda q: f"pong:{q}",
                category="offline",
                compact_safe=False,
            )
        ]

    fake_mod.build_tools = _build_tools  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "moonlight.tools.offline", fake_mod)

    async def _mock_subagent(role: str, prompt: str, _cwd: str) -> str:
        return f"subagent[{role}]: {prompt}"

    reg = build_default_registry(subagent_runner=_mock_subagent)
    assert "mock_offline_ping" in reg
    assert await reg.execute("spawn_subagent", {"role": "reviewer", "prompt": "check"}, cwd=cwd) == (
        "subagent[reviewer]: check"
    )

    # Non-colliding tools for DeepAgentsEngine exclude FilesystemMiddleware equivalents
    lc_tools = reg.to_langchain_tools(default_cwd=cwd, exclude_deepagents_builtins=True)
    lc_names = {t.name for t in lc_tools}
    assert lc_names.isdisjoint(DEEPAGENTS_BUILTIN_COLLISIONS)
    assert {"update_plan", "spawn_subagent", "mock_offline_ping"} <= lc_names

    # Native JSON schemas & compact pruning
    full_openai = reg.to_json_schemas(provider_format="openai", compact_only=False)
    compact_openai = reg.to_json_schemas(provider_format="openai", compact_only=True)
    assert len(compact_openai) < len(full_openai)


# ---------------------------------------------------------------------------
# 4. DeepAgentsEngine Streaming, Normalization, Plan-Deny & Interrupt/Resume
# ---------------------------------------------------------------------------


async def test_deepagents_engine_interrupt_resume_and_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moonlight_paths: MoonlightPaths,
    storage: Storage,
) -> None:
    cfg = _build_test_config(monkeypatch)
    cwd = tmp_path / "da_ws"
    cwd.mkdir()
    (cwd / "note.txt").write_text("initial\n", encoding="utf-8")
    bus = EventBus()

    sess = storage.create_session(title="DA Test", cwd=str(cwd), engine="deepagents", mode="accept-edits")

    # 4a. Plan mode denies write_file without executing it
    plan_model = ScriptedFakeChatModel(
        scripted_messages=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call_plan_write",
                        "name": "write_file",
                        "args": {"file_path": str(cwd / "blocked.txt"), "content": "nope"},
                    }
                ],
            ),
            AIMessage(content="Write was blocked in plan mode."),
        ]
    )
    da_plan = DeepAgentsEngine(
        cfg,
        paths=moonlight_paths,
        storage=storage,
        event_bus=bus,
        model_factory=lambda _ctx: plan_model,
    )
    plan_ctx = TurnContext(
        session_id=sess.id,
        user_message="Try writing blocked.txt",
        cwd=cwd,
        mode="plan",
    )
    plan_events = [ev async for ev in da_plan.run_turn(plan_ctx)]
    assert not (cwd / "blocked.txt").exists()
    assert any(ev.type == EventType.TOOL_REJECTED for ev in plan_events)
    assert any(ev.type == EventType.TURN_COMPLETED for ev in plan_events)
    # Verify non-colliding tools were bound (update_plan / spawn_subagent present, no duplicate run_shell)
    assert "update_plan" in plan_model.bound_tool_names
    assert "run_shell" not in plan_model.bound_tool_names

    # 4b. accept-edits interrupts on mutating execute, resumes with allow_session, then skips 2nd prompt
    sess2 = storage.create_session(title="DA Interrupt", cwd=str(cwd), engine="deepagents", mode="accept-edits")
    exec_model = ScriptedFakeChatModel(
        scripted_messages=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "c1", "name": "execute", "args": {"command": "touch first.txt"}},
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "c2", "name": "execute", "args": {"command": "touch second.txt"}},
                ],
            ),
            AIMessage(content="Both files created."),
        ]
    )
    da_exec = DeepAgentsEngine(
        cfg,
        paths=moonlight_paths,
        storage=storage,
        event_bus=bus,
        model_factory=lambda _ctx: exec_model,
    )
    ctx2 = TurnContext(
        session_id=sess2.id,
        user_message="Create first.txt then second.txt",
        cwd=cwd,
        mode="accept-edits",
    )
    events1 = [ev async for ev in da_exec.run_turn(ctx2)]
    appr_events = [ev for ev in events1 if ev.type == EventType.TOOL_APPROVAL_REQUIRED]
    assert len(appr_events) == 1
    appr_data = appr_events[0].data
    assert appr_data["tool_name"] == "run_shell"  # normalized from FilesystemMiddleware 'execute'
    approval_id = appr_data["approval_id"]
    assert not (cwd / "first.txt").exists()
    assert storage.get_approval(approval_id) is not None

    # Resume with allow_session -> first.txt executes, second.txt auto-allowed without interrupting!
    events2 = [
        ev
        async for ev in da_exec.resume_approval(
            ctx2,
            approval_id,
            ApprovalDecision(decision="allow_session"),
        )
    ]
    assert (cwd / "first.txt").is_file()
    assert (cwd / "second.txt").is_file()
    assert any(ev.type == EventType.TOOL_APPROVED for ev in events2)
    assert any(ev.type == EventType.TURN_COMPLETED for ev in events2)
    assert not any(ev.type == EventType.TOOL_APPROVAL_REQUIRED for ev in events2)
    assert storage.get_approval(approval_id).status == "allow_session"  # type: ignore[union-attr]

    # 4c. Resume with deny prevents command execution and lets model finish
    sess3 = storage.create_session(title="DA Deny", cwd=str(cwd), engine="deepagents", mode="accept-edits")
    deny_model = ScriptedFakeChatModel(
        scripted_messages=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "cd1", "name": "execute", "args": {"command": "touch denied.txt"}},
                ],
            ),
            AIMessage(content="Understood, skipped creating denied.txt."),
        ]
    )
    da_deny = DeepAgentsEngine(
        cfg,
        paths=moonlight_paths,
        storage=storage,
        event_bus=bus,
        model_factory=lambda _ctx: deny_model,
    )
    ctx3 = TurnContext(
        session_id=sess3.id,
        user_message="Try creating denied.txt",
        cwd=cwd,
        mode="accept-edits",
    )
    ev_deny_1 = [ev async for ev in da_deny.run_turn(ctx3)]
    ap_id_3 = next(ev.data["approval_id"] for ev in ev_deny_1 if ev.type == EventType.TOOL_APPROVAL_REQUIRED)
    ev_deny_2 = [
        ev
        async for ev in da_deny.resume_approval(
            ctx3, ap_id_3, ApprovalDecision(decision="deny", reason="Not needed")
        )
    ]
    assert not (cwd / "denied.txt").exists()
    assert len([ev for ev in ev_deny_2 if ev.type == EventType.TOOL_REJECTED]) == 1
    assert len(da_deny._pending_approvals) == 0
    assert any(ev.type == EventType.TURN_COMPLETED for ev in ev_deny_2)

    # 4d. allow_once + FilesystemMiddleware normalization (ls -> list_dir, write_file in accept-edits)
    sess4 = storage.create_session(title="DA AllowOnce", cwd=str(cwd), engine="deepagents", mode="accept-edits")
    once_model = ScriptedFakeChatModel(
        scripted_messages=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "fs_ls", "name": "ls", "args": {"path": str(cwd)}},
                    {
                        "id": "fs_wr",
                        "name": "write_file",
                        "args": {"file_path": str(cwd / "written.txt"), "content": "hello da"},
                    },
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "sh_once", "name": "execute", "args": {"command": "touch once.txt"}},
                ],
            ),
            AIMessage(content="Allow once completed."),
        ]
    )
    da_once = DeepAgentsEngine(
        cfg,
        paths=moonlight_paths,
        storage=storage,
        event_bus=bus,
        model_factory=lambda _ctx: once_model,
    )
    ctx4 = TurnContext(session_id=sess4.id, user_message="List, write, touch", cwd=cwd, mode="accept-edits")
    ev_once_1 = [ev async for ev in da_once.run_turn(ctx4)]
    assert (cwd / "written.txt").read_text(encoding="utf-8") == "hello da"
    proposed_names = [ev.data["tool_name"] for ev in ev_once_1 if ev.type == EventType.TOOL_PROPOSED]
    assert "list_dir" in proposed_names
    assert "write_file" in proposed_names
    assert "run_shell" in proposed_names
    ap_id_4 = next(ev.data["approval_id"] for ev in ev_once_1 if ev.type == EventType.TOOL_APPROVAL_REQUIRED)
    ev_once_2 = [
        ev
        async for ev in da_once.resume_approval(
            ctx4, ap_id_4, ApprovalDecision(decision="allow_once")
        )
    ]
    assert (cwd / "once.txt").is_file()
    assert "shell" not in ctx4.session_allowlist
    assert len(da_once._pending_approvals) == 0
    assert any(ev.type == EventType.TURN_COMPLETED for ev in ev_once_2)

    # 4e. DeepAgentsEngine 429/timeout fallback + ctx.history seeding on fresh thread
    cfg.routing["brain"] = RoleRouteConfig(
        primary="research_brain/brain-model",
        fallbacks=["openai/gpt-4o", "local_qwen/qwen35-9b"],
    )
    sess5 = storage.create_session(title="DA Fallback History", cwd=str(cwd), engine="deepagents")
    fb_model = ScriptedFakeChatModel(scripted_messages=[AIMessage(content="Recovered via fallback!")])
    seen_candidates: list[str] = []

    def _fallback_factory(_ctx: TurnContext, target: Any) -> BaseChatModel:
        seen_candidates.append(target.target_id)
        if target.provider.id == "research_brain":
            req = httpx.Request("POST", f"{target.base_url}/chat/completions")
            return FailingFakeChatModel(
                error_exc=httpx.HTTPStatusError("rate limited", request=req, response=httpx.Response(429, request=req))
            )
        if target.provider.id == "openai":
            return FailingFakeChatModel(error_exc=TimeoutError("openai timed out"))
        return fb_model

    da_fb = DeepAgentsEngine(
        cfg,
        paths=moonlight_paths,
        storage=storage,
        event_bus=bus,
        model_factory=_fallback_factory,
    )
    ctx5 = TurnContext(
        session_id=sess5.id,
        user_message="Continue our discussion",
        cwd=cwd,
        history=[
            {"role": "user", "content": "Prior user context"},
            {"role": "assistant", "content": "Prior assistant reply"},
        ],
    )
    ev_fb = [ev async for ev in da_fb.run_turn(ctx5)]
    assert seen_candidates == [
        "research_brain/brain-model",
        "openai/gpt-4o",
        "local_qwen/qwen35-9b",
    ]
    assert len([ev for ev in ev_fb if ev.type == EventType.TURN_STARTED]) == 1
    comp_fb = next(ev for ev in ev_fb if ev.type == EventType.TURN_COMPLETED)
    assert comp_fb.data["fallback_used"] is True
    assert comp_fb.data["model"] == "local_qwen/qwen35-9b"
    joined_seen = "\n".join(fb_model.seen_message_batches[0])
    assert "Prior user context" in joined_seen
    assert "Prior assistant reply" in joined_seen
    assert "Continue our discussion" in joined_seen


# ---------------------------------------------------------------------------
# 5. NativeEngine (httpx MockTransport, Local Qwen Compact Prompt, Interrupt/Resume)
# ---------------------------------------------------------------------------


async def test_native_engine_httpx_fallback_compact_prompt_and_approvals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moonlight_paths: MoonlightPaths,
    storage: Storage,
) -> None:
    cfg = _build_test_config(monkeypatch)
    cwd = tmp_path / "native_ws"
    cwd.mkdir()
    bus = EventBus()

    captured_requests: list[dict[str, Any]] = []
    step_counter = {"n": 0}

    def _native_http(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append({"host": request.url.host, "path": request.url.path, "body": body})

        # Simulate primary brain 429 on step 0, triggering fallback to openai
        if request.url.host == "mock-brain.local":
            return httpx.Response(429, json={"error": "rate limit"})

        step_counter["n"] += 1
        if step_counter["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "reasoning_content": "Need to run shell touch.",
                                "tool_calls": [
                                    {
                                        "id": "ntc1",
                                        "type": "function",
                                        "function": {
                                            "name": "run_shell",
                                            "arguments": json.dumps({"command": "touch native_ok.txt"}),
                                        },
                                    }
                                ],
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "Native done!"}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
            },
        )

    transport = httpx.MockTransport(_native_http)
    engine = NativeEngine(
        cfg,
        paths=moonlight_paths,
        storage=storage,
        event_bus=bus,
        transport=transport,
    )
    sess = storage.create_session(title="Native", cwd=str(cwd), engine="native", mode="accept-edits")
    ctx = TurnContext(session_id=sess.id, user_message="Touch file", cwd=cwd, mode="accept-edits")

    evs1 = [ev async for ev in engine.run_turn(ctx)]
    assert any(ev.type == EventType.ASSISTANT_THINKING_DELTA for ev in evs1)
    appr = next(ev for ev in evs1 if ev.type == EventType.TOOL_APPROVAL_REQUIRED)
    assert not (cwd / "native_ok.txt").exists()

    evs2 = [
        ev
        async for ev in engine.resume_approval(
            ctx, appr.data["approval_id"], ApprovalDecision(decision="allow_once")
        )
    ]
    assert (cwd / "native_ok.txt").is_file()
    completed = next(ev for ev in evs2 if ev.type == EventType.TURN_COMPLETED)
    assert completed.data["text"] == "Native done!"
    assert completed.data["fallback_used"] is True
    assert completed.data["model"].startswith("openai/")

    # Verify local_qwen uses compact prompt & pruned tools
    qwen_requests: list[dict[str, Any]] = []

    def _qwen_http(request: httpx.Request) -> httpx.Response:
        qwen_requests.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "Local Qwen OK"}}]},
        )

    reg = ToolRegistry()
    reg.register_many(build_default_registry().list_tools())

    class _HeavyArgs(BaseModel):
        x: str

    reg.register(
        ToolSpec(
            name="heavy_non_compact_tool",
            description="Excluded on local_qwen",
            args_schema=_HeavyArgs,
            func=lambda x: x,
            compact_safe=False,
        )
    )
    qwen_engine = NativeEngine(
        cfg,
        paths=moonlight_paths,
        registry=reg,
        transport=httpx.MockTransport(_qwen_http),
    )
    qwen_ctx = TurnContext(
        session_id="qwen-s1",
        user_message="hi",
        cwd=cwd,
        model_override="local_qwen/qwen35-9b",
    )
    q_evs = [ev async for ev in qwen_engine.run_turn(qwen_ctx)]
    assert any(ev.type == EventType.TURN_COMPLETED and ev.data["text"] == "Local Qwen OK" for ev in q_evs)
    sent_tools = {t["function"]["name"] for t in qwen_requests[0].get("tools", [])}
    assert "heavy_non_compact_tool" not in sent_tools
    assert "local Qwen3.5 mode" in qwen_requests[0]["messages"][0]["content"]

    # Verify Anthropic & Gemini httpx adapters + NativeEngine deny/allow_session
    def _multi_provider_http(request: httpx.Request) -> httpx.Response:
        if request.url.host == "mock-anthropic.local":
            return httpx.Response(
                200,
                json={
                    "content": [
                        {"type": "thinking", "thinking": "Anthropic thinking"},
                        {"type": "text", "text": "Anthropic OK"},
                    ],
                    "usage": {"input_tokens": 5, "output_tokens": 3},
                },
            )
        if request.url.host == "mock-gemini.local":
            return httpx.Response(
                200,
                json={
                    "candidates": [{"content": {"parts": [{"text": "Gemini OK"}]}}],
                    "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 2},
                },
            )
        return httpx.Response(404)

    multi_engine = NativeEngine(
        cfg,
        paths=moonlight_paths,
        transport=httpx.MockTransport(_multi_provider_http),
    )
    ant_evs = [
        ev
        async for ev in multi_engine.run_turn(
            TurnContext(session_id="ant-1", user_message="hi", cwd=cwd, model_override="anthropic/claude-sonnet-4-20250514")
        )
    ]
    assert any(ev.type == EventType.ASSISTANT_THINKING_DELTA for ev in ant_evs)
    assert any(ev.type == EventType.TURN_COMPLETED and ev.data["text"] == "Anthropic OK" for ev in ant_evs)

    gem_evs = [
        ev
        async for ev in multi_engine.run_turn(
            TurnContext(session_id="gem-1", user_message="hi", cwd=cwd, model_override="gemini/gemini-2.5-pro")
        )
    ]
    assert any(ev.type == EventType.TURN_COMPLETED and ev.data["text"] == "Gemini OK" for ev in gem_evs)

    # Verify NativeEngine resume_approval deny and scoped dispatch allow_session
    class _FakeDispatchArgs(BaseModel):
        cli_name: str
        prompt_or_args: str = ""

    scoped_reg = ToolRegistry()
    scoped_reg.register_many(build_default_registry().list_tools())
    scoped_reg.register(
        ToolSpec(
            name="dispatch_cli_task",
            description="Mock dispatch tool",
            args_schema=_FakeDispatchArgs,
            func=lambda cli_name, prompt_or_args="": f"dispatched:{cli_name}:{prompt_or_args}",
            category="dispatch",
        )
    )
    disp_step = {"n": 0}

    def _disp_http(_request: httpx.Request) -> httpx.Response:
        disp_step["n"] += 1
        if disp_step["n"] == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "d1",
                                        "type": "function",
                                        "function": {
                                            "name": "dispatch_cli_task",
                                            "arguments": json.dumps({"cli_name": "codex", "prompt_or_args": "fix"}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        if disp_step["n"] == 2:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "d2",
                                        "type": "function",
                                        "function": {
                                            "name": "dispatch_cli_task",
                                            "arguments": json.dumps({"cli_name": "codex", "prompt_or_args": "test"}),
                                        },
                                    },
                                    {
                                        "id": "d3",
                                        "type": "function",
                                        "function": {
                                            "name": "dispatch_cli_task",
                                            "arguments": json.dumps({"cli_name": "agy", "prompt_or_args": "run"}),
                                        },
                                    },
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "Dispatch test complete"}}]},
        )

    disp_engine = NativeEngine(
        cfg,
        paths=moonlight_paths,
        registry=scoped_reg,
        storage=storage,
        transport=httpx.MockTransport(_disp_http),
    )
    sess_disp = storage.create_session(title="Native Dispatch", cwd=str(cwd), engine="native", mode="accept-edits")
    disp_ctx = TurnContext(session_id=sess_disp.id, user_message="Run codex then agy", cwd=cwd, mode="accept-edits")
    d_evs1 = [ev async for ev in disp_engine.run_turn(disp_ctx)]
    ap_codex = next(ev.data["approval_id"] for ev in d_evs1 if ev.type == EventType.TOOL_APPROVAL_REQUIRED)
    d_evs2 = [
        ev
        async for ev in disp_engine.resume_approval(
            disp_ctx, ap_codex, ApprovalDecision(decision="allow_session")
        )
    ]
    # allow_session for codex must NOT add global "dispatch", so 2nd codex auto-runs while agy still requires approval!
    assert "dispatch" not in disp_ctx.session_allowlist
    assert "dispatch:codex" in disp_ctx.session_allowlist
    assert any(ev.type == EventType.TOOL_COMPLETED and ev.data["tool_name"] == "dispatch_cli_task" and ev.data["ok"] for ev in d_evs2)
    ap_agy = next(ev.data["approval_id"] for ev in d_evs2 if ev.type == EventType.TOOL_APPROVAL_REQUIRED)
    d_evs3 = [
        ev
        async for ev in disp_engine.resume_approval(
            disp_ctx, ap_agy, ApprovalDecision(decision="deny", reason="Skip agy")
        )
    ]
    assert len([ev for ev in d_evs3 if ev.type == EventType.TOOL_REJECTED]) == 1
    assert any(ev.type == EventType.TURN_COMPLETED and ev.data["text"] == "Dispatch test complete" for ev in d_evs3)


# ---------------------------------------------------------------------------
# 6. /compact Summarization & Extractive Fallback
# ---------------------------------------------------------------------------


async def test_compact_lite_role_and_extractive_fallback(
    monkeypatch: pytest.MonkeyPatch,
    moonlight_paths: MoonlightPaths,
    storage: Storage,
) -> None:
    cfg = _build_test_config(monkeypatch)
    sess = storage.create_session(title="Compact Test", cwd="/tmp")
    history = [
        {"role": "user", "content": f"Message {i} about feature {i}"}
        for i in range(8)
    ]

    # Case 1: lite role via MockTransport
    def _lite_http(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "Summary of msgs 0..3"}}]},
        )

    router = ModelRouter(cfg, paths=moonlight_paths, transport=httpx.MockTransport(_lite_http))
    res_llm = await compact_messages(
        history,
        config=cfg,
        paths=moonlight_paths,
        router=router,
        llm_client=HttpxLLMClient(transport=httpx.MockTransport(_lite_http)),
        keep_recent=4,
        storage=storage,
        session_id=sess.id,
    )
    assert res_llm.used_llm is True
    assert res_llm.compacted_count == 4
    assert len(res_llm.kept_messages) == 4
    assert res_llm.summary == "Summary of msgs 0..3"
    stored_msgs = storage.list_messages(sess.id)
    assert any("[COMPACT SUMMARY]" in m.content for m in stored_msgs)

    # Case 2: offline/error deterministic extractive fallback
    def _down_http(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "unavailable"})

    down_router = ModelRouter(cfg, paths=moonlight_paths, transport=httpx.MockTransport(_down_http))
    res_fb = await compact_messages(
        history,
        config=cfg,
        paths=moonlight_paths,
        router=down_router,
        llm_client=HttpxLLMClient(transport=httpx.MockTransport(_down_http)),
        keep_recent=3,
    )
    assert res_fb.used_llm is False
    assert res_fb.compacted_count == 5
    assert len(res_fb.kept_messages) == 3
    assert "Compacted 5 earlier message(s):" in res_fb.summary
    assert "Message 0 about feature 0" in res_fb.summary
    assert "No older messages" in extractive_summarize([])
