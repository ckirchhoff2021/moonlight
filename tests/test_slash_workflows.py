"""Unit & integration tests for Antigravity-style workflow slash commands (/goal, /teamwork, /plan, /grill-me, /boost, /review)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

from fastapi.testclient import TestClient

from moonlight.cli.tui import REPLState, handle_slash_command
from moonlight.config import MoonlightConfig, MoonlightPaths
from moonlight.daemon.app import create_app
from moonlight.events import EventType, MoonlightEvent
from moonlight.runtime.engine import TurnContext
from moonlight.runtime.slash_workflows import (
    expand_slash_workflow,
    list_slash_workflows,
    lookup_slash_workflow,
)


def test_slash_workflow_expansion_and_runtime_overrides() -> None:
    workflows = list_slash_workflows()
    names = [w["name"] for w in workflows]
    assert names == ["goal", "teamwork", "plan", "grill-me", "boost", "review"]

    # /plan forces read-only plan mode even when session is accept-edits
    plan_exp = expand_slash_workflow(
        "/plan Design a plugin loader",
        current_mode="accept-edits",
        default_max_turns=12,
    )
    assert plan_exp is not None
    assert plan_exp.spec.name == "plan"
    assert plan_exp.effective_mode == "plan"
    assert "Structured Planning Mode" in plan_exp.effective_prompt
    assert "Design a plugin loader" in plan_exp.effective_prompt

    # /grill-me and alias /grill force read-only interview mode
    grill_exp = expand_slash_workflow(
        "/grill-me Build a local RAG pipeline",
        current_mode="auto",
        default_max_turns=12,
    )
    assert grill_exp is not None
    assert grill_exp.effective_mode == "plan"
    assert "Interactive Design Interview Mode" in grill_exp.effective_prompt
    assert lookup_slash_workflow("grill") is not None

    # /goal boosts max_turns without downgrading accept-edits
    goal_exp = expand_slash_workflow(
        "/goal Ship M6 end-to-end with tests",
        current_mode="accept-edits",
        default_max_turns=12,
    )
    assert goal_exp is not None
    assert goal_exp.effective_mode == "accept-edits"
    assert goal_exp.effective_max_turns >= 40
    assert "Autonomous Goal Mode" in goal_exp.effective_prompt

    # /teamwork (and alias /swarm) boosts max_turns, includes hermes, and omits mas
    tw_exp = expand_slash_workflow(
        "/swarm Refactor backend & frontend in parallel",
        current_mode="accept-edits",
        default_max_turns=12,
    )
    assert tw_exp is not None
    assert tw_exp.spec.name == "teamwork"
    assert tw_exp.effective_max_turns >= 32
    assert "Teamwork Coordinator" in tw_exp.effective_prompt
    assert "hermes" in tw_exp.effective_prompt
    assert "`mas`" not in tw_exp.effective_prompt

    # /review with no args defaults to uncommitted workspace diff review in read-only mode
    rev_exp = expand_slash_workflow(
        "/review",
        current_mode="accept-edits",
        default_max_turns=12,
    )
    assert rev_exp is not None
    assert rev_exp.effective_mode == "plan"
    assert "git diff" in rev_exp.effective_prompt

    # Regular messages are untouched
    assert (
        expand_slash_workflow("hello world", current_mode="accept-edits", default_max_turns=12)
        is None
    )


def test_daemon_session_turn_applies_slash_workflow_context(tmp_path: Path) -> None:
    rc_root = tmp_path / "research-cli"
    (rc_root / "outputs").mkdir(parents=True)
    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=rc_root / "outputs")
    app = create_app(config=cfg, paths=paths, manage_lifecycle=False, start_idle_reaper=False)

    captured: list[TurnContext] = []

    class _CapturingEngine:
        engine_id = "native"
        event_bus = None

        async def run_turn(self, ctx: TurnContext) -> AsyncIterator[MoonlightEvent]:
            captured.append(ctx)
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.ASSISTANT_TEXT_DELTA,
                data={"delta": f"ok:{ctx.mode}:{ctx.max_turns}"},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TURN_COMPLETED,
                data={"text": f"ok:{ctx.mode}:{ctx.max_turns}"},
            )

        async def cancel(self, session_id: str, turn_id: str) -> None:
            return None

    with TestClient(app) as tc:
        app.state.daemon.engines["native"] = _CapturingEngine()

        # Metadata endpoint lists all 6 workflow commands
        wf_resp = tc.get("/api/v1/workflows/slash")
        assert wf_resp.status_code == 200
        assert len(wf_resp.json()["workflows"]) == 6

        sess = tc.post(
            "/api/v1/sessions",
            json={"title": "Workflow Test", "cwd": str(tmp_path), "engine": "native", "mode": "accept-edits"},
        ).json()
        sid = sess["id"]

        # 1. /plan runs with read-only mode override while storing raw user message cleanly
        r1 = tc.post(f"/api/v1/sessions/{sid}/messages", json={"content": "/plan Build cache layer"})
        assert r1.status_code == 200
        assert len(captured) == 1
        assert captured[0].mode == "plan"
        assert "Structured Planning Mode" in captured[0].user_message
        assert "Build cache layer" in captured[0].user_message

        # Session itself remains in accept-edits
        detail1 = tc.get(f"/api/v1/sessions/{sid}").json()
        assert detail1["session"]["mode"] == "accept-edits"
        assert detail1["messages"][0]["content"] == "/plan Build cache layer"

        # 2. /goal runs with elevated max_turns in accept-edits mode
        r2 = tc.post(f"/api/v1/sessions/{sid}/messages", json={"content": "/goal Finish all tests"})
        assert r2.status_code == 200
        assert len(captured) == 2
        assert captured[1].mode == "accept-edits"
        assert captured[1].max_turns >= 40
        assert "Autonomous Goal Mode" in captured[1].user_message


def test_tui_passes_workflow_slash_commands_through() -> None:
    state = REPLState(session_id="s1", cwd="/tmp")
    handled, prompt = handle_slash_command(
        "/grill-me Design a local sync engine",
        client=None,  # type: ignore[arg-type]
        state=state,
    )
    assert handled is True
    assert prompt == "/grill-me Design a local sync engine"

    handled2, prompt2 = handle_slash_command(
        "/teamwork Build docs and tests",
        client=None,  # type: ignore[arg-type]
        state=state,
    )
    assert handled2 is True
    assert prompt2 == "/teamwork Build docs and tests"


def test_kb_asset_image_resolution_and_security(tmp_path: Path) -> None:
    """Verify /api/v1/kb/asset serves relative, vault-root, and Obsidian wikilink images safely."""
    from moonlight.config import KBMountConfig

    vault = tmp_path / "vault"
    note_dir = vault / "research" / "03_RL_Survey"
    media_dir = note_dir / "assets" / "media"
    media_dir.mkdir(parents=True)
    (note_dir / "survey.md").write_text("![diagram](assets/media/图1.png)\n", encoding="utf-8")
    (media_dir / "图1.png").write_bytes(b"\x89PNG\r\n\x1a\nchart-bytes")
    (vault / ".env").write_text("SECRET=1\n", encoding="utf-8")

    rc_root = tmp_path / "research-cli"
    (rc_root / "outputs").mkdir(parents=True)
    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(
        research_cli_root=rc_root,
        outputs_root=rc_root / "outputs",
        kb_mounts=[KBMountConfig(name="test-vault", path=str(vault), is_default=True)],
    )
    app = create_app(config=cfg, paths=paths, manage_lifecycle=False, start_idle_reaper=False)

    with TestClient(app) as tc:
        # 1. Note-relative path with Chinese filename
        r1 = tc.get(
            "/api/v1/kb/asset",
            params={
                "path": "assets/media/图1.png",
                "note_path": "research/03_RL_Survey/survey.md",
                "mount": "test-vault",
            },
        )
        assert r1.status_code == 200
        assert r1.headers["content-type"].startswith("image/png")
        assert r1.content == b"\x89PNG\r\n\x1a\nchart-bytes"

        # 2. Obsidian wikilink basename fallback (`![[图1.png]]`)
        r2 = tc.get(
            "/api/v1/kb/asset",
            params={
                "path": "图1.png",
                "note_path": "research/03_RL_Survey/survey.md",
                "mount": "test-vault",
            },
        )
        assert r2.status_code == 200
        assert r2.content == b"\x89PNG\r\n\x1a\nchart-bytes"

        # 3. Path traversal and .env strictly blocked with 403
        r3 = tc.get("/api/v1/kb/asset", params={"path": "../../etc/passwd", "mount": "test-vault"})
        assert r3.status_code == 403

        r4 = tc.get("/api/v1/kb/asset", params={"path": ".env", "mount": "test-vault"})
        assert r4.status_code == 403
