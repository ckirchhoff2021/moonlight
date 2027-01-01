"""Gate 2 Challenger Shard B adversarial, boundary, security, and concurrency tests."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from moonlight.capabilities.doctor import run_doctor
from moonlight.cli.app import app as cli_app
from moonlight.cli.app import set_test_overrides
from moonlight.config import KBMountConfig, MoonlightConfig, MoonlightPaths, set_env_secret
from moonlight.daemon.app import create_app
from moonlight.daemon.state import create_daemon_state
from moonlight.events import EventType, MoonlightEvent
from moonlight.evolution.manager import EvolutionManager
from moonlight.knowledge.indexer import HTTPEmbeddingClient
from moonlight.knowledge.journal import append_daily, rename_note, write_note
from moonlight.knowledge.vault import KnowledgeEngine, parse_frontmatter
from moonlight.memory.manager import MemoryManager
from moonlight.runtime.engine import ApprovalDecision, TurnContext
from moonlight.storage.db import Storage

# ----------------------------------------------------------------------
# Mock Engines for Daemon / CLI Concurrency & Adversarial Tests
# ----------------------------------------------------------------------


class _SlowApprovalEngine:
    engine_id = "deepagents"

    def __init__(self, behavior: str = "slow") -> None:
        self.behavior = behavior

    async def run_turn(self, ctx: TurnContext):
        yield MoonlightEvent(
            session_id=ctx.session_id,
            turn_id=ctx.turn_id,
            type=EventType.TURN_STARTED,
            data={},
        )
        if self.behavior == "slow":
            await asyncio.sleep(0.25)
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.ASSISTANT_TEXT_DELTA,
                data={"delta": "done"},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TURN_COMPLETED,
                data={"text": "done"},
            )
        elif self.behavior == "approval":
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TOOL_APPROVAL_REQUIRED,
                data={
                    "approval_id": uuid.uuid4().hex,
                    "tool_name": "run_shell",
                    "args": {"command": "touch a"},
                    "command_preview": "touch a",
                },
            )
        elif self.behavior == "crash_secret":
            raise RuntimeError("Upstream failed with key sk-secretleak9876543210")

    async def resume_approval(self, ctx: TurnContext, approval_id: str, decision: ApprovalDecision):
        if decision.decision == "deny":
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TOOL_REJECTED,
                data={"approval_id": approval_id, "reason": decision.reason},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TURN_FAILED,
                data={"error": decision.reason},
            )
        else:
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TOOL_APPROVED,
                data={"approval_id": approval_id},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TURN_COMPLETED,
                data={"text": "approved"},
            )

    async def cancel(self, session_id: str, turn_id: str) -> None:
        return None


# ----------------------------------------------------------------------
# 1. Knowledge & Memory Adversarial / Boundary Probes
# ----------------------------------------------------------------------


def test_kb_path_traversal_and_symlink_blocked(tmp_path: Path, moonlight_paths: MoonlightPaths) -> None:
    vault = tmp_path / "vault"
    (vault / "research").mkdir(parents=True)
    (vault / "research" / "索引.md").write_text("# Index\n", encoding="utf-8")
    (vault / "research" / "note1.md").write_text("# Note 1\n\n## Sec\nHello\n", encoding="utf-8")

    outside = tmp_path / "outside.md"
    outside.write_text("SECRET_OUTSIDE", encoding="utf-8")
    (vault / "sym_outside.md").symlink_to(outside)

    cfg = MoonlightConfig(kb_mounts=[KBMountConfig(name="test", path=str(vault), is_default=True)])
    kb = KnowledgeEngine(config=cfg, paths=moonlight_paths)

    for bad_path in ("../outside.md", "research/../../outside.md", "sym_outside.md"):
        with pytest.raises(PermissionError):
            kb.read_section(bad_path)
        with pytest.raises(PermissionError):
            write_note(kb, bad_path, "evil", "cat", "body")
        with pytest.raises(PermissionError):
            rename_note(kb, "research/note1.md", bad_path, use_obsidian_cli=False)
        with pytest.raises(PermissionError):
            rename_note(kb, bad_path, "research/moved.md", use_obsidian_cli=False)


def test_kb_daily_append_preservation_missing_template_and_custom_frontmatter(
    tmp_path: Path, moonlight_paths: MoonlightPaths
) -> None:
    vault = tmp_path / "vault"
    (vault / "research").mkdir(parents=True)
    (vault / "research" / "索引.md").write_text("# Index\n", encoding="utf-8")

    cfg = MoonlightConfig(kb_mounts=[KBMountConfig(name="test", path=str(vault), is_default=True)])
    kb = KnowledgeEngine(config=cfg, paths=moonlight_paths)

    # Missing template -> uses fallback template and preserves all repeated appends
    append_daily(kb, "Done item 1", section="done", date="2026-12-31")
    append_daily(kb, "Done item 2", section="done", date="2026-12-31")
    append_daily(kb, "Insight 1", section="insights", date="2026-12-31")
    append_daily(kb, "Insight 2", section="insights", date="2026-12-31")
    append_daily(kb, "Next 1", section="next", date="2026-12-31")
    append_daily(kb, "Next 2", section="next", date="2026-12-31")
    append_daily(kb, "Log 1", section="log", date="2026-12-31")
    append_daily(kb, "Log 2", section="log", date="2026-12-31")

    txt = (vault / "daily/2026/2026-12/2026-12-31.md").read_text(encoding="utf-8")
    for expected in (
        "Done item 1",
        "Done item 2",
        "Insight 1",
        "Insight 2",
        "- [ ] Next 1",
        "- [ ] Next 2",
        "> - Log 1",
        "> - Log 2",
    ):
        assert expected in txt

    # Custom frontmatter preservation across repeated appends
    custom_day = vault / "daily/2026/2026-12/2026-12-30.md"
    custom_day.parent.mkdir(parents=True, exist_ok=True)
    custom_day.write_text(
        "---\n"
        'title: "Custom Title"\n'
        "author: Alice\n"
        "rating: 5\n"
        "custom_nested:\n"
        "  project: moonlight\n"
        "tags:\n"
        "  - 日记\n"
        "  - custom\n"
        "---\n\n"
        "# Custom Header\n\n"
        "## 今日完成（Done）\n"
        "- Existing done item\n",
        encoding="utf-8",
    )
    append_daily(kb, "Appended done item", section="done", date="2026-12-30")
    append_daily(kb, "Appended log item", section="log", date="2026-12-30")
    fm, body = parse_frontmatter(custom_day.read_text(encoding="utf-8"))
    assert fm["author"] == "Alice"
    assert fm["rating"] == 5
    assert fm["custom_nested"] == {"project": "moonlight"}
    assert "custom" in fm["tags"]
    assert "Existing done item" in body
    assert "Appended done item" in body
    assert "> - Appended log item" in body


def test_embedding_8104_500_and_timeout_fallback(
    tmp_path: Path, moonlight_paths: MoonlightPaths, storage: Storage
) -> None:
    vault = tmp_path / "vault"
    (vault / "research").mkdir(parents=True)
    (vault / "research" / "note1.md").write_text("# MLX\nApple Silicon inference.\n", encoding="utf-8")
    cfg = MoonlightConfig(kb_mounts=[KBMountConfig(name="test", path=str(vault), is_default=True)])

    t500 = httpx.MockTransport(lambda req: httpx.Response(500, text="boom"))

    def _timeout_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    t_hang = httpx.MockTransport(_timeout_handler)

    for transport in (t500, t_hang):
        client = HTTPEmbeddingClient(transport=transport)
        kb = KnowledgeEngine(config=cfg, paths=moonlight_paths, embed_client=client)
        assert kb.reindex()["mode"] == "keyword_fallback"
        res = kb.search("Apple Silicon")
        assert res["mode"] == "keyword_fallback"
        assert len(res["hits"]) >= 1

        mm = MemoryManager(storage, config=cfg, paths=moonlight_paths, embed_client=client)
        mm.add(title="MLX Rule", content="Use isolated venv for Apple Silicon")
        m_res = mm.search("Apple Silicon")
        assert m_res["mode"] == "keyword_fallback"
        assert len(m_res["items"]) >= 1


@pytest.mark.parametrize(
    "bad_body",
    [
        b"[]",
        b"null",
        b'{"data": "bad"}',
        b'{"data": [{"embedding": ["not-a-float"]}]}',
        b'{"data": [{"index": "bad-int", "embedding": [1.0]}]}',
    ],
)
def test_embedding_8104_malformed_200_json_degrades_gracefully(bad_body: bytes) -> None:
    """Confirmed Bug: malformed HTTP 200 JSON from :8104 should return None, not crash."""
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=bad_body))
    client = HTTPEmbeddingClient(transport=transport)
    assert client.embed(["hello"]) is None


def test_kb_api_routes_reject_null_bytes_and_unknown_mounts(
    tmp_path: Path, moonlight_paths: MoonlightPaths
) -> None:
    """Confirmed Bug: null-byte paths and unknown mounts on KB routes should return 4xx, not 500."""
    vault = tmp_path / "vault"
    (vault / "research").mkdir(parents=True)
    (vault / "research" / "索引.md").write_text("# Index\n", encoding="utf-8")
    outside = tmp_path / "secret.md"
    outside.write_text("SECRET", encoding="utf-8")
    (vault / "sym_secret.md").symlink_to(outside)

    cfg = MoonlightConfig(kb_mounts=[KBMountConfig(name="test", path=str(vault), is_default=True)])
    app = create_app(config=cfg, paths=moonlight_paths, manage_lifecycle=False, start_idle_reaper=False)

    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.get("/api/v1/kb/read", params={"path": "../secret.md"}).status_code == 403
        assert client.get("/api/v1/kb/read", params={"path": "sym_secret.md"}).status_code == 403

        r_null = client.get("/api/v1/kb/read", params={"path": "research/bad\x00.md"})
        assert r_null.status_code in {400, 403, 404, 422}

        r_daily_mount = client.post("/api/v1/kb/daily", json={"entry": "hi", "mount": "missing"})
        assert r_daily_mount.status_code == 404

        r_note_mount = client.post(
            "/api/v1/kb/notes",
            json={"rel_path": "research/x.md", "title": "x", "mount": "missing"},
        )
        assert r_note_mount.status_code == 404


# ----------------------------------------------------------------------
# 2. Evolution L2/L3 Guardrail & Rollback & RSI Isolation Probes
# ----------------------------------------------------------------------


def test_evolution_l3_ast_holdout_rollback_and_rsi_isolation(
    tmp_path: Path, moonlight_paths: MoonlightPaths, storage: Storage
) -> None:
    rc_root = tmp_path / "research_cli"
    rsi_root = tmp_path / "rsi_cli"
    (rc_root / "skills" / "demo-skill").mkdir(parents=True)
    (rc_root / "skills" / "demo-skill" / "SKILL.md").write_text(
        "---\nname: demo-skill\n---\n# Demo\n", encoding="utf-8"
    )
    rsi_root.mkdir(parents=True)

    cfg = MoonlightConfig(research_cli_root=rc_root, rsi_cli_root=rsi_root)
    evo = EvolutionManager(storage, config=cfg, paths=moonlight_paths)

    # AST safety violation blocked
    p_ast = evo.run_rsi(
        "proj_ast",
        runner_fn=lambda _: {
            "candidate_code": "import os\ndef solve(x):\n    return os.getpid()\n",
            "initial_holdout": 0.5,
            "best_holdout": 0.9,
        },
    )
    with pytest.raises(PermissionError, match="AST safety"):
        evo.approve_proposal(p_ast.id)

    # Holdout regression blocked
    p_hold = evo.run_rsi(
        "proj_hold",
        runner_fn=lambda _: {
            "candidate_code": "def solve(x):\n    return 1\n",
            "initial_holdout": 0.5,
            "best_holdout": 0.3,
        },
    )
    with pytest.raises(PermissionError, match="holdout"):
        evo.approve_proposal(p_hold.id)

    # Rollback restores target even after manual modification
    p_ok = evo.run_rsi(
        "proj_ok",
        runner_fn=lambda _: {
            "candidate_code": "def solve(x):\n    return 42\n",
            "initial_holdout": 0.2,
            "best_holdout": 0.9,
        },
    )
    approved = evo.approve_proposal(p_ok.id)
    target = Path(approved.target_path)
    target.write_text("# modified post-approval\n", encoding="utf-8")
    evo.rollback_proposal(approved.id)
    assert "return 0" in target.read_text(encoding="utf-8")

    # Double rollback blocked
    with pytest.raises(ValueError):
        evo.rollback_proposal(approved.id)

    # Missing snapshot blocked cleanly without altering status
    p_nosnap = evo.run_rsi(
        "proj_nosnap",
        runner_fn=lambda _: {
            "candidate_code": "def solve(x):\n    return 77\n",
            "initial_holdout": 0.2,
            "best_holdout": 0.9,
        },
    )
    approved2 = evo.approve_proposal(p_nosnap.id)
    Path(approved2.snapshot_path).unlink()
    with pytest.raises(FileNotFoundError):
        evo.rollback_proposal(approved2.id)
    assert evo.get_proposal(approved2.id).status == "approved"

    # RSIBridge path isolation vs RSI_CLI_ROOT & symlinks
    assert evo.rsi.project_dir("../../escape").is_relative_to(evo.rsi.workspace_base)
    evo.rsi.workspace_base.mkdir(parents=True, exist_ok=True)
    (evo.rsi.workspace_base / "sym_rsi").symlink_to(rsi_root)
    with pytest.raises(PermissionError):
        evo.rsi.project_dir("sym_rsi")


def test_evolution_l2_approve_must_block_failed_regression_and_outside_paths(
    tmp_path: Path, moonlight_paths: MoonlightPaths, storage: Storage
) -> None:
    """Confirmed Bug: L2 approve_proposal currently bypasses regression_passed=False and writes outside MOONLIGHT_HOME."""
    rc_root = tmp_path / "research_cli"
    (rc_root / "skills" / "demo-skill").mkdir(parents=True)
    (rc_root / "skills" / "demo-skill" / "SKILL.md").write_text(
        "---\nname: demo-skill\n---\n# Demo\n", encoding="utf-8"
    )
    cfg = MoonlightConfig(research_cli_root=rc_root)
    evo = EvolutionManager(storage, config=cfg, paths=moonlight_paths)
    evo.record_trace(skill_name="demo-skill", step_count=2, errors=[])

    p_fail = evo.propose_skill_optimization(
        "demo-skill",
        optimizer_fn=lambda s, cur, tr: "BROKEN NO FRONTMATTER",
        eval_runner=lambda s, cur, cand, tr: {
            "regression_passed": False,
            "frontmatter_valid": False,
            "pass_rate": 0.0,
        },
    )
    with pytest.raises(PermissionError):
        evo.approve_proposal(p_fail.id)

    outside_target = tmp_path / "outside_skill.md"
    staging = moonlight_paths.evolution_dir / "staging" / "l2_escape"
    staging.mkdir(parents=True, exist_ok=True)
    (staging / "SKILL.md").write_text("---\nname: x\n---\nescaped", encoding="utf-8")
    storage.create_proposal(
        proposal_id="l2_escape",
        tier="L2",
        target_type="skill",
        target_path=str(outside_target),
        summary="escape",
    )
    with pytest.raises(PermissionError):
        evo.approve_proposal("l2_escape")


def test_evolution_l3_approve_must_block_nan_holdout_fail_flags_and_unverified_lora(
    tmp_path: Path, moonlight_paths: MoonlightPaths, storage: Storage
) -> None:
    """Confirmed Bug: L3 approve_proposal bypasses NaN holdout, holdout_passed=False, and unverified lora_adapter."""
    cfg = MoonlightConfig(research_cli_root=tmp_path / "rc", rsi_cli_root=tmp_path / "rsi")
    evo = EvolutionManager(storage, config=cfg, paths=moonlight_paths)

    p_nan = evo.run_rsi(
        "proj_nan",
        runner_fn=lambda _: {
            "candidate_code": "def solve(x):\n    return 1\n",
            "metrics_before": {"holdout_score": 0.8},
            "metrics_after": {
                "holdout_score": float("nan"),
                "holdout_passed": False,
                "ast_passed": False,
            },
        },
    )
    with pytest.raises(PermissionError):
        evo.approve_proposal(p_nan.id)

    p_lora = evo.run_harness_rl(
        "proj_lora",
        runner_fn=lambda _: {
            "adapter_path": str(tmp_path / "outside_adapter"),
            "metrics_before": {"reward": 0.9},
            "metrics_after": {"reward": 0.1},
        },
    )
    with pytest.raises(PermissionError):
        evo.approve_proposal(p_lora.id)


# ----------------------------------------------------------------------
# 3. Daemon API & CLI Edge Cases
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_daemon_artifacts_traversal_and_concurrent_409_and_secrets(
    tmp_path: Path, moonlight_paths: MoonlightPaths
) -> None:
    outputs = tmp_path / "outputs"
    outputs.mkdir(parents=True)
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)

    outside = tmp_path / "outside_secret.txt"
    outside.write_text("TOP_SECRET", encoding="utf-8")
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir(parents=True)
    (outside_dir / "leak.txt").write_text("DIR_LEAK", encoding="utf-8")
    prefix_dir = tmp_path / "outputs_evil"
    prefix_dir.mkdir(parents=True)
    (prefix_dir / "evil.txt").write_text("PREFIX_BYPASS", encoding="utf-8")

    (outputs / "sym_file.txt").symlink_to(outside)
    (outputs / "sym_dir").symlink_to(outside_dir)
    (outputs / "valid.txt").write_text("VALID_ARTIFACT", encoding="utf-8")

    cfg = MoonlightConfig(outputs_root=outputs)
    state = create_daemon_state(
        config=cfg,
        paths=moonlight_paths,
        engines={"deepagents": _SlowApprovalEngine("slow"), "native": _SlowApprovalEngine("slow")},
        manage_lifecycle=False,
        start_idle_reaper=False,
    )
    app = create_app(state=state, manage_lifecycle=False, start_idle_reaper=False)
    sess = state.storage.create_session(title="sec", cwd=str(ws))

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # Artifact path traversal & symlink & prefix collision -> 403
            for bad_path in (
                str(outputs / ".." / "outside_secret.txt"),
                str(outputs / "sym_file.txt"),
                str(outputs / "sym_dir" / "leak.txt"),
                str(prefix_dir / "evil.txt"),
                "../../outside_secret.txt",
            ):
                art = state.storage.create_artifact(session_id=sess.id, path=bad_path, title="bad")
                resp = await client.get(f"/api/v1/artifacts/{art.id}/content")
                assert resp.status_code == 403

            ok_art = state.storage.create_artifact(
                session_id=sess.id, path=str(outputs / "valid.txt"), title="ok"
            )
            ok_resp = await client.get(f"/api/v1/artifacts/{ok_art.id}/content")
            assert ok_resp.status_code == 200
            assert ok_resp.text == "VALID_ARTIFACT"

            # Concurrent message POSTs -> [200, 409]
            r1, r2 = await asyncio.gather(
                client.post(f"/api/v1/sessions/{sess.id}/messages", json={"content": "m1"}),
                client.post(f"/api/v1/sessions/{sess.id}/messages", json={"content": "m2"}),
            )
            assert sorted([r1.status_code, r2.status_code]) == [200, 409]
            await asyncio.sleep(0.35)

            # Secret hygiene on POST /api/v1/providers and PUT /api/v1/config
            secret_val = "sk-supersecretkey987654321"
            r_prov = await client.post(
                "/api/v1/providers",
                json={
                    "id": "myprov",
                    "display_name": "My Prov",
                    "base_url": "https://api.example.com/v1",
                    "api_key": secret_val,
                    "default_model": "m1",
                },
            )
            assert r_prov.status_code == 200
            assert secret_val not in r_prov.text
            assert r_prov.json()["api_key_preview"] == "sk-****4321"

            r_cfg_put = await client.put(
                "/api/v1/config",
                json={
                    "api_key": secret_val,
                    "runtime": {"default_mode": "auto"},
                },
            )
            assert r_cfg_put.status_code == 200
            assert secret_val not in r_cfg_put.text
            assert secret_val not in (await client.get("/api/v1/config")).text
    finally:
        state.storage.close()


@pytest.mark.asyncio
async def test_daemon_provider_validation_and_approval_replay_and_openai_crash(
    tmp_path: Path, moonlight_paths: MoonlightPaths
) -> None:
    """Confirmed Bugs: 500 on provider validation, approval replay overwrite, and uncaught OpenAI crash."""
    cfg = MoonlightConfig()
    state = create_daemon_state(
        config=cfg,
        paths=moonlight_paths,
        engines={
            "deepagents": _SlowApprovalEngine("approval"),
            "native": _SlowApprovalEngine("crash_secret"),
        },
        manage_lifecycle=False,
        start_idle_reaper=False,
    )
    app = create_app(state=state, manage_lifecycle=False, start_idle_reaper=False)
    sess = state.storage.create_session(title="ap", cwd=str(tmp_path))

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # Provider validation errors must return 422, not 500
            r_nl = await client.post(
                "/api/v1/providers",
                json={"id": "badprov", "api_key": "sk-abc\nINJECT=1"},
            )
            assert r_nl.status_code == 422

            r_kind = await client.put(
                "/api/v1/providers/openai",
                json={"kind": "invalid_kind"},
            )
            assert r_kind.status_code == 422

            # Pending approval blocks new messages with 409, and resolved approvals cannot be replayed
            r_msg = await client.post(
                f"/api/v1/sessions/{sess.id}/messages", json={"content": "run"}
            )
            assert r_msg.status_code == 200
            await asyncio.sleep(0.05)

            assert (
                await client.post(
                    f"/api/v1/sessions/{sess.id}/messages", json={"content": "second"}
                )
            ).status_code == 409

            approvals = state.storage.list_approvals(sess.id, status="pending")
            assert len(approvals) == 1
            aid = approvals[0].id

            r_ok = await client.post(
                f"/api/v1/sessions/{sess.id}/approvals/{aid}",
                json={"decision": "allow_once"},
            )
            assert r_ok.status_code == 200
            await asyncio.sleep(0.05)

            # Replaying resolved approval must fail (409/400), not overwrite allow_once -> deny
            r_replay = await client.post(
                f"/api/v1/sessions/{sess.id}/approvals/{aid}",
                json={"decision": "deny", "reason": "replay"},
            )
            assert r_replay.status_code in {400, 409}

            # OpenAI /v1/chat/completions malformed payloads
            assert (
                await client.post(
                    "/v1/chat/completions",
                    json={"model": "moonlight/brain", "messages": "not-a-list"},
                )
            ).status_code == 422

            # OpenAI /v1/chat/completions unhandled engine exception must be caught and secret-redacted
            r_crash = await client.post(
                "/v1/chat/completions",
                json={"messages": [{"role": "user", "content": "hi"}], "engine": "native"},
            )
            assert r_crash.status_code in {200, 500}
            assert "sk-secretleak9876543210" not in r_crash.text
    finally:
        state.storage.close()


def test_cli_doctor_readonly_and_stream_json_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nonexistent_home = tmp_path / "never_created_home"
    monkeypatch.setenv("MOONLIGHT_HOME", str(nonexistent_home))
    set_env_secret_home = tmp_path / "env_home"
    runner = CliRunner()

    # Doctor must never create MOONLIGHT_HOME
    res_doc = runner.invoke(cli_app, ["doctor", "--json", "--no-probe-clis"])
    assert res_doc.exit_code == 0
    assert not nonexistent_home.exists()
    assert json.loads(res_doc.stdout)["moonlight_home_exists"] is False

    # Doctor redacts secrets from .env
    paths_sec = MoonlightPaths.from_env(set_env_secret_home)
    set_env_secret("OPENAI_API_KEY", "sk-secretdoctor123456789", paths=paths_sec)
    rep = run_doctor(paths=paths_sec, config=MoonlightConfig(), probe_clis=False)
    assert "sk-secretdoctor123456789" not in json.dumps(rep.model_dump(mode="json"))

    # stream-json edge cases: empty prompt, accept-edits approval deny, auto approval allow
    for sub, mode, cli_mode, expected_exit, expected_last in (
        ("h_empty", "normal", "accept-edits", 0, "turn.completed"),
        ("h_acc", "approval", "accept-edits", 1, "turn.failed"),
        ("h_auto", "approval", "auto", 0, "turn.completed"),
    ):
        home = tmp_path / sub
        monkeypatch.setenv("MOONLIGHT_HOME", str(home))
        st = create_daemon_state(
            config=MoonlightConfig(),
            paths=MoonlightPaths.from_env(home),
            engines={
                "deepagents": _SlowApprovalEngine(mode),
                "native": _SlowApprovalEngine(mode),
            },
            manage_lifecycle=False,
            start_idle_reaper=False,
        )
        app = create_app(state=st, manage_lifecycle=False, start_idle_reaper=False)
        set_test_overrides(fastapi_app=app)
        try:
            prompt_arg = "" if sub == "h_empty" else "run op"
            res = runner.invoke(
                cli_app,
                ["-p", prompt_arg, "--mode", cli_mode, "--output-format", "stream-json", "--local"],
            )
            assert res.exit_code == expected_exit
            lines = [json.loads(line) for line in res.stdout.strip().splitlines()]
            assert lines[-1]["type"] == expected_last
        finally:
            set_test_overrides()
