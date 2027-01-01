"""Comprehensive FastAPI Daemon REST, WebSocket, SSE, OpenAI, and lifecycle tests."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from moonlight.capabilities.skills import SkillsScanner
from moonlight.capabilities.studios import StudiosManager
from moonlight.capabilities.tester import CapabilityTester
from moonlight.config import (
    KBMountConfig,
    MoonlightConfig,
    MoonlightPaths,
    get_repo_root,
    load_config,
)
from moonlight.daemon.app import create_app
from moonlight.dispatch.adapters import CLIAdapterSpec, CLIRegistry
from moonlight.dispatch.runner import TaskRunner
from moonlight.events import EventBus, EventType, MoonlightEvent
from moonlight.knowledge.vault import KnowledgeEngine
from moonlight.memory.manager import MemoryManager
from moonlight.runtime.engine import ApprovalDecision, EngineId, TurnContext
from moonlight.runtime.router import ModelRouter
from moonlight.services.registry import build_service_registry
from moonlight.services.supervisor import ServiceSupervisor
from moonlight.storage.db import Storage


class _FakeProc:
    def __init__(self, pid: int = 42424) -> None:
        self.pid = pid
        self._rc: int | None = None

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self._rc = 0

    def kill(self) -> None:
        self._rc = -9

    def wait(self, timeout: float | None = None) -> int:
        if self._rc is None:
            self._rc = 0
        return self._rc


class _MockAgentEngine:
    """Deterministic async AgentEngine supporting pause-on-approval, slow locks, and cancel."""

    def __init__(self, engine_id: EngineId = "deepagents") -> None:
        self.engine_id: EngineId = engine_id
        self.hold_event: asyncio.Event | None = None
        self.cancelled_turns: list[str] = []
        self.event_bus: EventBus | None = None

    async def run_turn(self, ctx: TurnContext) -> AsyncIterator[MoonlightEvent]:
        yield MoonlightEvent(
            session_id=ctx.session_id,
            turn_id=ctx.turn_id,
            type=EventType.TURN_STARTED,
            data={"engine": self.engine_id, "mode": ctx.mode},
        )
        if "HOLD" in ctx.user_message and self.hold_event is not None:
            await self.hold_event.wait()

        if "APPROVE" in ctx.user_message:
            aid = f"appr_{uuid.uuid4().hex[:8]}"
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TOOL_PROPOSED,
                data={"tool_call_id": "tc1", "tool_name": "run_shell", "args": {"command": "echo hi"}},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TOOL_APPROVAL_REQUIRED,
                data={
                    "approval_id": aid,
                    "tool_call_id": "tc1",
                    "tool_name": "run_shell",
                    "action_category": "shell",
                    "args": {"command": "echo hi"},
                    "command_preview": "echo hi",
                },
            )
            return

        yield MoonlightEvent(
            session_id=ctx.session_id,
            turn_id=ctx.turn_id,
            type=EventType.ASSISTANT_THINKING_DELTA,
            data={"delta": "Thinking..."},
        )
        yield MoonlightEvent(
            session_id=ctx.session_id,
            turn_id=ctx.turn_id,
            type=EventType.ASSISTANT_TEXT_DELTA,
            data={"delta": f"Echo({self.engine_id}): {ctx.user_message}"},
        )
        yield MoonlightEvent(
            session_id=ctx.session_id,
            turn_id=ctx.turn_id,
            type=EventType.TURN_COMPLETED,
            data={
                "text": f"Echo({self.engine_id}): {ctx.user_message}",
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    async def resume_approval(
        self,
        ctx: TurnContext,
        approval_id: str,
        decision: ApprovalDecision,
    ) -> AsyncIterator[MoonlightEvent]:
        if decision.decision == "deny":
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TOOL_REJECTED,
                data={"approval_id": approval_id, "tool_name": "run_shell", "reason": decision.reason},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.ASSISTANT_TEXT_DELTA,
                data={"delta": "Denied."},
            )
        else:
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TOOL_APPROVED,
                data={"approval_id": approval_id, "tool_name": "run_shell", "decision": decision.decision},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TOOL_COMPLETED,
                data={"tool_call_id": "tc1", "tool_name": "run_shell", "ok": True, "output": "hi"},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.ASSISTANT_TEXT_DELTA,
                data={"delta": "Resumed & done."},
            )
        yield MoonlightEvent(
            session_id=ctx.session_id,
            turn_id=ctx.turn_id,
            type=EventType.TURN_COMPLETED,
            data={"text": "Resumed & done." if decision.decision != "deny" else "Denied."},
        )

    async def cancel(self, session_id: str, turn_id: str) -> None:
        self.cancelled_turns.append(turn_id)
        if self.hold_event is not None:
            self.hold_event.set()


def _make_mock_env(tmp_path: Path):
    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    rc_root = tmp_path / "research-cli"
    rsi_root = tmp_path / "rsi-cli"
    vault_root = tmp_path / "obsidian_vault"
    outputs_root = rc_root / "outputs"

    # Build lightweight fake research-cli + obsidian vault + skill
    (rc_root / "skills" / "demo-skill").mkdir(parents=True, exist_ok=True)
    (rc_root / "skills" / "demo-skill" / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo testing skill\ncategory: development\n---\n\n# Demo Skill\n\n## Examples\n```bash\necho ok\n```\n",
        encoding="utf-8",
    )
    (rc_root / "skills" / "skill-optimizer").mkdir(parents=True, exist_ok=True)
    (rc_root / "skills" / "skill-optimizer" / "SKILL.md").write_text(
        "---\nname: skill-optimizer\ndescription: Optimize skills\n---\n# Skill Optimizer\n",
        encoding="utf-8",
    )
    (rc_root / "harness_rl").mkdir(parents=True, exist_ok=True)
    (rc_root / "harness_rl" / "__init__.py").write_text("", encoding="utf-8")
    (rc_root / "web" / "image_studio").mkdir(parents=True, exist_ok=True)
    (rc_root / "web" / "image_studio" / "server.py").write_text("app = None\n", encoding="utf-8")
    (rc_root / ".env").write_text("BRAIN_API_KEY=sk-research-secret-123456\nUNRELATED_VAR=skipme\n", encoding="utf-8")
    outputs_root.mkdir(parents=True, exist_ok=True)

    (rsi_root / "src" / "rsi_cli").mkdir(parents=True, exist_ok=True)
    (rsi_root / "src" / "rsi_cli" / "__init__.py").write_text("", encoding="utf-8")

    (vault_root / "research").mkdir(parents=True, exist_ok=True)
    (vault_root / "daily").mkdir(parents=True, exist_ok=True)
    (vault_root / "templates").mkdir(parents=True, exist_ok=True)
    (vault_root / "research" / "索引.md").write_text(
        "# Research Index\n- [[research/grpo_notes|GRPO Notes]]\n", encoding="utf-8"
    )
    (vault_root / "research" / "grpo_notes.md").write_text(
        "---\ntitle: GRPO Notes\ncategory: RL\ntags:\n  - GRPO\n---\n# GRPO Notes\n\n## Core Idea\nGroup relative policy optimization.\n",
        encoding="utf-8",
    )

    cfg = MoonlightConfig(
        research_cli_root=rc_root,
        rsi_cli_root=rsi_root,
        outputs_root=outputs_root,
        kb_mounts=[
            KBMountConfig(
                name="obsidian-personal",
                path=str(vault_root),
                vault_id="test-vault",
                index_file="research/索引.md",
                daily_dir="daily",
                daily_template="templates/日记模板.md",
                is_default=True,
            )
        ],
    )
    return paths, cfg, rc_root, vault_root, outputs_root


def _build_test_app(tmp_path: Path, **extra_kwargs: Any):
    paths, cfg, rc_root, _vault_root, outputs_root = _make_mock_env(tmp_path)
    paths.home.mkdir(parents=True, exist_ok=True)
    storage = Storage(paths.db_path, secret_values_provider=lambda: cfg.get_secret_values(paths=paths))
    bus = EventBus()

    def _transport_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models") or request.url.path.endswith("/v1beta/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-4o"}, {"id": "gpt-4o-mini"}]})
        return httpx.Response(200, json={"ok": True})

    router = ModelRouter(cfg, paths=paths, transport=httpx.MockTransport(_transport_handler))

    async def _fake_http(method: str, url: str, body: dict | None, timeout: float):
        if url.endswith("/v1/models"):
            return 200, {"data": [{"id": "qwen35-9b"}]}
        if url.endswith("/v1/chat/completions"):
            return 200, {"choices": [{"message": {"content": "OK"}}], "usage": {"completion_tokens": 2}}
        if url.endswith("/v1/embeddings"):
            return 200, {"data": [{"embedding": [1.0, 0.0]}, {"embedding": [0.9, 0.1]}]}
        if url.endswith("/transcribe"):
            return 200, {"ok": True, "text": "hello", "elapsed_sec": 0.1}
        if url.endswith("/generate"):
            return 200, {"ok": True, "width": 512, "height": 512, "steps": 4, "output_path": str(outputs_root / "img.png")}
        if url.endswith("/predict"):
            return 200, {"model": "timesfm3-mlx", "result": {"forecast": [11.0, 12.0]}}
        return 200, {"ok": True, "loaded": True}

    svc_reg = build_service_registry(cfg, research_cli_root=rc_root, outputs_root=outputs_root)
    supervisor = ServiceSupervisor(
        cfg,
        paths=paths,
        event_bus=bus,
        registry=svc_reg,
        spawner=lambda cmd, cwd, env, log: _FakeProc(),
        http_requester=_fake_http,
        poll_interval_sec=0.01,
    )

    py_echo_spec = CLIAdapterSpec(
        name="echo-cli",
        aliases=["echoer"],
        binary=sys.executable,
        category="test",
        description="Test CLI running python inline",
        dispatch_mode="cli_args",
        default_args=["-c"],
        version_cmd=["--version"],
        examples=["@echo-cli print('hi')"],
    )
    cli_reg = CLIRegistry(paths=paths, load_user_config=False)
    cli_reg.register(py_echo_spec)
    runner = TaskRunner(storage, bus, config=cfg, paths=paths, adapters=cli_reg)

    skills_scanner = SkillsScanner(config=cfg, paths=paths, research_cli_root=rc_root)
    studios_mgr = StudiosManager(
        config=cfg,
        paths=paths,
        research_cli_root=rc_root,
        spawner=lambda cmd, cwd, env, log: _FakeProc(),
        http_probe=lambda url, timeout: asyncio.sleep(0, result=(200, {"ok": True})),
        poll_interval_sec=0.01,
    )
    kb_engine = KnowledgeEngine(config=cfg, paths=paths)
    mem_mgr = MemoryManager(storage, config=cfg, paths=paths, kb_engine=kb_engine)
    tester = CapabilityTester(
        config=cfg,
        paths=paths,
        supervisor=supervisor,
        cli_registry=cli_reg,
        skills_scanner=skills_scanner,
        studios_manager=studios_mgr,
        model_router=router,
        knowledge_engine=kb_engine,
        http_requester=_fake_http,
        cli_runner=lambda argv, timeout: (True, "v1.0.0"),
        event_bus=bus,
    )

    da_engine = _MockAgentEngine("deepagents")
    native_engine = _MockAgentEngine("native")

    app = create_app(
        config=cfg,
        paths=paths,
        storage=storage,
        event_bus=bus,
        router=router,
        engines={"deepagents": da_engine, "native": native_engine},
        supervisor=supervisor,
        cli_registry=cli_reg,
        task_runner=runner,
        skills_scanner=skills_scanner,
        studios_manager=studios_mgr,
        tester=tester,
        kb_engine=kb_engine,
        memory_manager=mem_mgr,
        start_idle_reaper=False,
        **extra_kwargs,
    )
    return app, paths, storage, da_engine, native_engine, outputs_root


def test_doctor_readonly_and_system_routes(tmp_path: Path) -> None:
    # Point at a non-existent MOONLIGHT_HOME and verify /api/v1/doctor does NOT create it
    ro_paths = MoonlightPaths.from_env(tmp_path / "never_created_home")
    cfg = load_config(paths=ro_paths, readonly=True)
    ro_paths.home.mkdir(parents=True, exist_ok=True)
    st = Storage(ro_paths.db_path)
    app = create_app(
        config=cfg,
        paths=ro_paths,
        storage=st,
        manage_lifecycle=False,
        start_idle_reaper=False,
    )
    # Remove home dir before calling /api/v1/doctor
    for p in sorted(ro_paths.home.rglob("*"), reverse=True):
        if p.is_file():
            p.unlink()
        elif p.is_dir():
            p.rmdir()
    ro_paths.home.rmdir()

    try:
        with TestClient(app) as client:
            h = client.get("/health")
            assert h.status_code == 200
            assert h.json()["ok"] is True

            doc = client.get("/api/v1/doctor", params={"probe_clis": False})
            assert doc.status_code == 200
            assert doc.json()["moonlight_home_exists"] is False
            assert not ro_paths.home.exists()

            mem = client.get("/api/v1/system/memory")
            assert mem.status_code == 200
            mdata = mem.json()
            assert "local_models_budget_gb" in mdata
            assert "active_local_models_gb" in mdata

            cfg_res = client.get("/api/v1/config")
            assert cfg_res.status_code == 200
            assert cfg_res.json()["runtime"]["default_engine"] in {"deepagents", "native"}
    finally:
        st.close()


def test_daemon_lifecycle_pid_and_reconcile(tmp_path: Path) -> None:
    app, paths, storage, *_ = _build_test_app(tmp_path)
    # Seed stale running task and pending approval before startup
    sess = storage.create_session(title="Stale", cwd=str(tmp_path))
    stale_task = storage.create_task(cli_name="codex", status="running")
    stale_appr = storage.create_approval(sess.id, tool_name="run_shell", command_preview="rm -rf /tmp/x")

    with TestClient(app) as client:
        assert paths.daemon_pid.is_file()
        assert int(paths.daemon_pid.read_text().strip()) == os.getpid()

        t_rec = storage.get_task(stale_task.id)
        a_rec = storage.get_approval(stale_appr.id)
        assert t_rec is not None and t_rec.status == "failed"
        assert "restart" in t_rec.summary.lower()
        assert a_rec is not None and a_rec.status == "deny"

        # Update config via PUT
        upd = client.put("/api/v1/config", json={"runtime": {"default_mode": "auto"}})
        assert upd.status_code == 200
        assert upd.json()["runtime"]["default_mode"] == "auto"

    # PID file removed cleanly on shutdown
    assert not paths.daemon_pid.exists()
    storage.close()


def test_sessions_lock_409_approval_ws_sse_and_compact(tmp_path: Path) -> None:
    app, paths, storage, _da_engine, native_engine, _ = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            # Create session
            res = client.post("/api/v1/sessions", json={"title": "Test Chat", "cwd": str(tmp_path)})
            assert res.status_code == 200
            sid = res.json()["id"]

            # Patch session
            patched = client.patch(f"/api/v1/sessions/{sid}", json={"pinned": True, "engine": "native"})
            assert patched.status_code == 200
            assert patched.json()["pinned"] is True
            assert patched.json()["engine"] == "native"

            # Upload attachment
            att = client.post(
                f"/api/v1/sessions/{sid}/attachments",
                files={"file": ("note.txt", b"hello attachment", "text/plain")},
            )
            assert att.status_code == 200
            att_data = att.json()
            assert Path(att_data["path"]).is_file()
            assert str(paths.attachments_dir) in att_data["path"]

            # WebSocket bidirectional turn + ping/pong + approval
            with client.websocket_connect(f"/ws/sessions/{sid}") as ws:
                ws.send_json({"type": "ping"})
                assert ws.receive_json() == {"type": "pong"}

                ws.send_json({"type": "message.send", "content": "Please APPROVE this shell command"})
                seen_types: list[str] = []
                approval_id = ""
                while True:
                    ev = ws.receive_json()
                    seen_types.append(ev["type"])
                    if ev["type"] == "tool.approval_required":
                        approval_id = ev["data"]["approval_id"]
                        break
                assert "turn.started" in seen_types
                assert approval_id

                # While awaiting approval, POST /messages MUST return 409 Conflict!
                conflict = client.post(f"/api/v1/sessions/{sid}/messages", json={"content": "second"})
                assert conflict.status_code == 409

                # Resume approval via WS
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": approval_id,
                        "decision": "allow_once",
                    }
                )
                resumed_types: list[str] = []
                while True:
                    ev = ws.receive_json()
                    resumed_types.append(ev["type"])
                    if ev["type"] == "turn.completed":
                        break
                assert "tool.approved" in resumed_types
                assert "turn.completed" in resumed_types

            # Verify detail includes persisted messages & feedback & compact
            detail = client.get(f"/api/v1/sessions/{sid}").json()
            assert len(detail["messages"]) >= 2
            assistant_msg = [m for m in detail["messages"] if m["role"] == "assistant"][-1]
            fb = client.post(
                f"/api/v1/sessions/{sid}/feedback",
                json={"message_id": assistant_msg["id"], "feedback": 1},
            )
            assert fb.status_code == 200

            comp = client.post(f"/api/v1/sessions/{sid}/compact")
            assert comp.status_code == 200
            assert comp.json()["ok"] is True

            # Test active turn 409 lock + cancel
            native_engine.hold_event = asyncio.Event()
            start = client.post(f"/api/v1/sessions/{sid}/messages", json={"content": "HOLD here"})
            assert start.status_code == 200
            conflict2 = client.post(f"/api/v1/sessions/{sid}/messages", json={"content": "blocked"})
            assert conflict2.status_code == 409
            cancel_res = client.post(f"/api/v1/sessions/{sid}/cancel", json={})
            assert cancel_res.status_code == 200
            assert cancel_res.json()["ok"] is True
            native_engine.hold_event = None

            # Verify WS replay when REST turn finished before WS connected, plus model_override preservation
            client.patch(
                f"/api/v1/sessions/{sid}",
                json={"model_override": "local_qwen/qwen35-9b"},
            )
            rest_turn = client.post(
                f"/api/v1/sessions/{sid}/messages",
                json={"content": "Fast REST turn"},
            )
            assert rest_turn.status_code == 200
            import time as _t

            for _ in range(30):
                d_check = client.get(f"/api/v1/sessions/{sid}").json()
                if any("Fast REST turn" in m["content"] and m["role"] == "assistant" for m in d_check["messages"]):
                    break
                _t.sleep(0.05)

            with client.websocket_connect(f"/ws/sessions/{sid}") as ws_replay:
                replayed = []
                while True:
                    ev = ws_replay.receive_json()
                    replayed.append(ev)
                    if ev["type"] == "turn.completed":
                        break
                assert any(e["type"] == "turn.started" for e in replayed)
                assert any(e["type"] == "assistant.text.delta" for e in replayed)

                # Send WS message WITHOUT model_override -> preserves session.model_override
                ws_replay.send_json({"type": "message.send", "content": "Preserve override"})
                while True:
                    ev = ws_replay.receive_json()
                    if ev["type"] == "turn.completed":
                        # Assistant message MUST already be persisted before turn.completed arrives
                        snap = client.get(f"/api/v1/sessions/{sid}").json()
                        assert any(
                            m["role"] == "assistant" and "Preserve override" in m["content"]
                            for m in snap["messages"]
                        )
                        assert snap["session"]["model_override"] == "local_qwen/qwen35-9b"
                        break

            # Verify resolved approval replay guard -> 409 Conflict
            apprs = storage.list_approvals(sid)
            assert apprs
            resolved_aid = apprs[0].id
            replay_appr = client.post(
                f"/api/v1/sessions/{sid}/approvals/{resolved_aid}",
                json={"decision": "allow_once"},
            )
            assert replay_appr.status_code == 409

            # Test SSE replay
            with client.stream("GET", f"/api/v1/sessions/{sid}/events", params={"replay": True}) as sse:
                lines = []
                for line in sse.iter_lines():
                    if line:
                        lines.append(line)
                    if any("turn.completed" in ln for ln in lines):
                        break
                assert any("data:" in ln for ln in lines)

            # Session git files check
            files_res = client.get(f"/api/v1/sessions/{sid}/files")
            assert files_res.status_code == 200
            assert files_res.json()["is_git_repo"] is False

            # Delete session
            deleted = client.delete(f"/api/v1/sessions/{sid}")
            assert deleted.status_code == 200
    finally:
        storage.close()


def test_artifact_content_security_guard(tmp_path: Path) -> None:
    app, _paths, storage, *_ = _build_test_app(tmp_path)
    try:
        sess = storage.create_session(title="Art", cwd=str(tmp_path / "workspace"))
        (tmp_path / "workspace").mkdir(parents=True, exist_ok=True)
        valid_file = tmp_path / "workspace" / "hello.txt"
        valid_file.write_text("safe artifact", encoding="utf-8")
        art_ok = storage.create_artifact(
            session_id=sess.id,
            path=str(valid_file),
            mime_type="text/plain",
            title="hello.txt",
        )

        outside_file = Path("/tmp") / f"moonlight_outside_{uuid.uuid4().hex[:8]}.txt"
        outside_file.write_text("forbidden", encoding="utf-8")
        art_bad = storage.create_artifact(
            session_id=sess.id,
            path=str(outside_file),
            mime_type="text/plain",
            title="outside.txt",
        )
        # Sensitive internal MOONLIGHT_HOME files must be blocked with 403
        env_secret_file = _paths.env_file
        env_secret_file.write_text("OPENAI_API_KEY=sk-12345678\n", encoding="utf-8")
        art_env = storage.create_artifact(
            session_id=sess.id,
            path=str(env_secret_file),
            mime_type="text/plain",
            title=".env",
        )
        att_dir = _paths.attachments_dir / sess.id
        att_dir.mkdir(parents=True, exist_ok=True)
        att_file = att_dir / "safe_att.txt"
        att_file.write_text("attachment ok", encoding="utf-8")
        art_att = storage.create_artifact(
            session_id=sess.id,
            path=str(att_file),
            mime_type="text/plain",
            title="safe_att.txt",
        )
        try:
            with TestClient(app) as client:
                ok_resp = client.get(f"/api/v1/artifacts/{art_ok.id}/content")
                assert ok_resp.status_code == 200
                assert ok_resp.text == "safe artifact"

                att_resp = client.get(f"/api/v1/artifacts/{art_att.id}/content")
                assert att_resp.status_code == 200
                assert att_resp.text == "attachment ok"

                bad_resp = client.get(f"/api/v1/artifacts/{art_bad.id}/content")
                assert bad_resp.status_code == 403

                env_resp = client.get(f"/api/v1/artifacts/{art_env.id}/content")
                assert env_resp.status_code == 403
        finally:
            outside_file.unlink(missing_ok=True)
    finally:
        storage.close()


def test_providers_routing_and_secret_hygiene(tmp_path: Path) -> None:
    app, paths, storage, *_ = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            # Save provider with api_key -> stored in .env, never returned plaintext
            secret = "sk-super-secret-value-987654"
            saved = client.post(
                "/api/v1/providers",
                json={
                    "id": "custom_test",
                    "kind": "openai_compat",
                    "display_name": "Custom Test",
                    "base_url": "https://mock.api/v1",
                    "api_key_env": "CUSTOM_TEST_API_KEY",
                    "default_model": "gpt-4o",
                    "models": ["gpt-4o"],
                    "enabled": True,
                    "api_key": secret,
                },
            )
            assert saved.status_code == 200
            dto = saved.json()
            assert dto["has_key"] is True
            assert secret not in json.dumps(dto)
            assert dto["api_key_preview"].startswith("sk-")
            assert secret in paths.env_file.read_text(encoding="utf-8")

            # List providers never contains plaintext
            plist = client.get("/api/v1/providers")
            assert plist.status_code == 200
            assert secret not in plist.text

            # Test connection uses mocked transport
            tested = client.post("/api/v1/providers/custom_test/test")
            assert tested.status_code == 200
            assert tested.json()["ok"] is True
            assert "gpt-4o" in tested.json()["models"]

            # Import from research-cli/.env whitelist
            imp = client.post("/api/v1/providers/import-env")
            assert imp.status_code == 200
            assert "BRAIN_API_KEY" in imp.json()["imported"]
            assert "UNRELATED_VAR" not in imp.json()["imported"]

            # Update routing
            routing = client.get("/api/v1/routing").json()
            routing["brain"]["primary"] = "custom_test/gpt-4o"
            upd_r = client.put("/api/v1/routing", json=routing)
            assert upd_r.status_code == 200
            assert upd_r.json()["brain"]["primary"] == "custom_test/gpt-4o"

            # Validation errors return 422 cleanly (newline in api_key / invalid kind)
            bad_nl = client.post(
                "/api/v1/providers",
                json={"id": "bad_nl", "kind": "openai_compat", "api_key": "sk-abc\ndef"},
            )
            assert bad_nl.status_code == 422
            bad_kind = client.post(
                "/api/v1/providers",
                json={"id": "bad_kind", "kind": "invalid_kind"},
            )
            assert bad_kind.status_code == 422

            # Delete provider
            dres = client.delete("/api/v1/providers/custom_test")
            assert dres.status_code == 200
    finally:
        storage.close()


def test_services_clis_skills_studios_and_capability_tests(tmp_path: Path) -> None:
    app, _paths, storage, *_ = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            # Services
            svcs = client.get("/api/v1/services")
            assert svcs.status_code == 200
            assert len(svcs.json()) == 7

            started = client.post("/api/v1/services/embedding/start")
            assert started.status_code == 200
            assert started.json()["status"] == "ready"
            unloaded = client.post("/api/v1/services/embedding/unload")
            assert unloaded.status_code == 200
            assert unloaded.json()["status"] == "unloaded"
            logs = client.get("/api/v1/services/embedding/logs")
            assert logs.status_code == 200
            assert "logs" in logs.json()
            stopped = client.post("/api/v1/services/embedding/stop")
            assert stopped.status_code == 200
            assert stopped.json()["status"] == "stopped"

            # CLIs & Tasks dispatch
            clis = client.get("/api/v1/clis")
            assert clis.status_code == 200
            assert any(c["name"] == "echo-cli" for c in clis.json())

            disp = client.post(
                "/api/v1/dispatch",
                json={
                    "cli_name": "echo-cli",
                    "prompt_or_args": ["print('hello-task')"],
                    "cwd": str(tmp_path),
                    "background": False,
                },
            )
            assert disp.status_code == 200
            tid = disp.json()["task_id"]
            task_detail = client.get(f"/api/v1/tasks/{tid}").json()
            assert task_detail["status"] == "succeeded"
            assert "hello-task" in task_detail["logs"]

            with client.websocket_connect(f"/ws/tasks/{tid}") as tws:
                msgs = []
                while True:
                    m = tws.receive_json()
                    msgs.append(m)
                    if m["type"] == "task.status":
                        break
                assert any(m["type"] == "task.log" for m in msgs)

            # Skills & Studios
            skills = client.get("/api/v1/skills").json()
            assert any(s["name"] == "demo-skill" and s["content_md"] for s in skills)

            studios = client.get("/api/v1/studios").json()
            assert any(s["id"] == "image_studio" for s in studios)
            st_start = client.post("/api/v1/studios/image_studio/start")
            assert st_start.status_code == 200
            assert st_start.json()["status"] == "running"
            st_stop = client.post("/api/v1/studios/image_studio/stop")
            assert st_stop.status_code == 200
            assert st_stop.json()["status"] == "stopped"

            # Capability Test Quick & Full WS
            quick = client.post("/api/v1/capabilities/test", json={"mode": "quick"}).json()
            assert quick["status"] == "completed"
            assert len(quick["results"]) >= 5

            full_start = client.post("/api/v1/capabilities/test", json={"mode": "full"}).json()
            run_id = full_start["run_id"]
            with client.websocket_connect(f"/ws/tests/{run_id}") as ws_test:
                events = []
                while True:
                    ev = ws_test.receive_json()
                    events.append(ev)
                    if ev["type"] == "test.completed":
                        break
                assert events[0]["type"] == "test.started"
                assert any(e["type"] == "test.item" for e in events)
    finally:
        storage.close()


def test_kb_memory_evolution_and_openai_compat_and_static_ui(tmp_path: Path) -> None:
    app, _paths, storage, *_ = _build_test_app(tmp_path)
    try:
        with TestClient(app) as client:
            # KB routes
            mounts = client.get("/api/v1/kb/mounts").json()
            assert len(mounts) == 1
            idx = client.get("/api/v1/kb/index").json()
            assert len(idx["notes"]) >= 1
            search = client.post("/api/v1/kb/search", json={"query": "GRPO"}).json()
            assert len(search["hits"]) >= 1
            read_ok = client.get("/api/v1/kb/read", params={"path": "research/grpo_notes.md"})
            assert read_ok.status_code == 200
            read_bad = client.get("/api/v1/kb/read", params={"path": "../../etc/passwd"})
            assert read_bad.status_code == 403
            daily = client.post("/api/v1/kb/daily", json={"entry": "Tested daemon KB", "section": "done"})
            assert daily.status_code == 200 and daily.json()["ok"] is True
            note = client.post(
                "/api/v1/kb/notes",
                json={"rel_path": "research/daemon_note.md", "title": "Daemon Note", "category": "dev", "body": "Body"},
            )
            assert note.status_code == 200 and note.json()["ok"] is True

            # Memory CRUD + export
            mem = client.post(
                "/api/v1/memories",
                json={"layer": "episodic", "title": "Use pytest", "content": "Always run pytest", "pinned": True},
            ).json()
            mid = mem["id"]
            assert len(client.get("/api/v1/memories", params={"query": "pytest"}).json()) >= 1
            assert client.patch(f"/api/v1/memories/{mid}", json={"pinned": False}).json()["pinned"] is False
            assert client.post(f"/api/v1/memories/{mid}/export-kb", json={}).json()["ok"] is True
            assert client.delete(f"/api/v1/memories/{mid}").json()["ok"] is True

            # Evolution routes
            sess = client.post("/api/v1/sessions", json={"title": "Evo Session", "cwd": str(tmp_path)}).json()
            client.post(f"/api/v1/sessions/{sess['id']}/messages", json={"content": "Always prefer pytest"})
            # Wait briefly for async turn completion
            import time
            for _ in range(30):
                detail = client.get(f"/api/v1/sessions/{sess['id']}").json()
                if any(m["role"] == "assistant" for m in detail["messages"]):
                    break
                time.sleep(0.05)

            refl = client.post("/api/v1/evolution/reflect", json={"session_id": sess["id"]}).json()
            assert refl["ok"] is True and len(refl["proposals"]) >= 1
            pid = refl["proposals"][0]["id"]
            app_res = client.post(f"/api/v1/evolution/proposals/{pid}/approve").json()
            assert app_res["status"] == "approved"
            rb_res = client.post(f"/api/v1/evolution/proposals/{pid}/rollback").json()
            assert rb_res["status"] == "rolled_back"

            sopt = client.post("/api/v1/evolution/skill-opt", json={"skill_name": "demo-skill"}).json()
            assert sopt["ok"] is True
            rej = client.post(f"/api/v1/evolution/proposals/{sopt['proposal']['id']}/reject").json()
            assert rej["status"] == "rejected"

            rsi_st = client.get("/api/v1/evolution/rsi").json()
            assert "available" in rsi_st

            # Verify Harness-RL 32GB guard when heavy qwen35-9b is loaded -> 409 Conflict
            client.post("/api/v1/services/qwen35-9b/start")
            hrl_blocked = client.post(
                "/api/v1/evolution/rsi",
                json={"project": "default", "mode": "harness_rl"},
            )
            assert hrl_blocked.status_code == 409
            client.post("/api/v1/services/qwen35-9b/stop")

            # KB null-byte & unknown mount validation -> 422 / 404
            assert client.get("/api/v1/kb/read", params={"path": "bad\x00.md"}).status_code == 422
            assert client.post("/api/v1/kb/search", json={"query": "x", "mount": "nope"}).status_code == 404

            # Config update propagates to nested subcomponents
            upd_cfg = client.put("/api/v1/config", json={"runtime": {"max_turns": 42}})
            assert upd_cfg.status_code == 200
            assert app.state.daemon.evolution_manager.l1.config.runtime.max_turns == 42
            assert app.state.daemon.task_runner.config.runtime.max_turns == 42

            # OpenAI compat
            models = client.get("/v1/models").json()
            assert models["object"] == "list"
            assert any(m["id"] == "moonlight/brain" for m in models["data"])

            comp = client.post(
                "/v1/chat/completions",
                json={"model": "moonlight/brain", "messages": [{"role": "user", "content": "Hello OpenAI"}], "stream": False},
            )
            assert comp.status_code == 200
            assert "Echo" in comp.json()["choices"][0]["message"]["content"]

            with client.stream(
                "POST",
                "/v1/chat/completions",
                json={"model": "moonlight/brain", "messages": [{"role": "user", "content": "Stream me"}], "stream": True},
            ) as sse:
                body = "".join(sse.iter_text())
                assert "chat.completion.chunk" in body
                assert "data: [DONE]" in body

            # Static UI hosting (web/dist)
            if (get_repo_root() / "web" / "dist" / "index.html").is_file():
                root_resp = client.get("/")
                assert root_resp.status_code == 200
                assert "<!doctype html>" in root_resp.text.lower() or "<div id=\"root\">" in root_resp.text
                spa_resp = client.get("/capabilities")
                assert spa_resp.status_code == 200
                assert "<div id=\"root\">" in spa_resp.text
                api_404 = client.get("/api/v1/does-not-exist")
                assert api_404.status_code == 404
    finally:
        storage.close()
