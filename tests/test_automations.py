"""Unit and API integration tests for Moonlight Scheduled Automations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from moonlight.automations.cron import (
    compute_next_run_iso,
    describe_schedule,
    parse_cron,
    preview_next_runs,
)
from moonlight.config import MoonlightConfig, MoonlightPaths
from moonlight.daemon.app import create_app


def test_cron_parser_next_and_describe() -> None:
    sched = parse_cron("30 9 * * 1-5")
    assert 30 in sched.minutes
    assert 9 in sched.hours
    assert sched.weekdays == frozenset({1, 2, 3, 4, 5})

    # Friday 2027-01-01 10:00 -> next weekday 09:30 is Monday 2027-01-04 09:30
    local_tz = datetime.now().astimezone().tzinfo
    after = datetime(2027, 1, 1, 10, 0, tzinfo=local_tz)
    nxt = sched.next_after(after)
    assert (nxt.year, nxt.month, nxt.day, nxt.hour, nxt.minute) == (2027, 1, 4, 9, 30)

    assert describe_schedule(schedule_kind="cron", cron_expr="0 9 * * *") == "Daily at 09:00"
    assert describe_schedule(schedule_kind="cron", cron_expr="0 18 * * 1-5") == "Weekdays at 18:00"
    assert describe_schedule(schedule_kind="interval", interval_minutes=60) == "Every hour"
    assert describe_schedule(schedule_kind="interval", interval_minutes=15) == "Every 15 min"

    preview = preview_next_runs(schedule_kind="cron", cron_expr="*/15 * * * *", count=3, after=after)
    assert len(preview) == 3

    with pytest.raises(ValueError):
        parse_cron("bad cron")

    with pytest.raises(ValueError):
        compute_next_run_iso(schedule_kind="interval", interval_minutes=0)


def test_automations_rest_crud_preview_run_and_scheduler_tick(tmp_path: Path) -> None:
    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(
        research_cli_root=tmp_path / "rc",
        outputs_root=tmp_path / "outputs",
    )
    app = create_app(config=cfg, paths=paths, manage_lifecycle=False, start_idle_reaper=False)

    with TestClient(app) as tc:
        # 1. Presets & preview
        presets = tc.get("/api/v1/automations/presets").json()
        assert len(presets["presets"]) >= 4

        prev = tc.post(
            "/api/v1/automations/preview",
            json={"schedule_kind": "cron", "cron_expr": "0 9 * * 1-5", "count": 3},
        )
        assert prev.status_code == 200
        assert len(prev.json()["next_runs"]) == 3
        assert prev.json()["schedule_label"] == "Weekdays at 09:00"

        bad_prev = tc.post(
            "/api/v1/automations/preview",
            json={"schedule_kind": "cron", "cron_expr": "99 99 * * *"},
        )
        assert bad_prev.status_code == 400

        # 2. Create capability_check automation
        created = tc.post(
            "/api/v1/automations",
            json={
                "name": "Quick Health Automation",
                "description": "Verify local checks",
                "schedule_kind": "interval",
                "interval_minutes": 30,
                "action_kind": "capability_check",
                "prompt": "quick",
                "cwd": str(tmp_path),
            },
        )
        assert created.status_code == 200, created.text
        auto = created.json()
        aid = auto["id"]
        assert auto["enabled"] is True
        assert auto["next_run_at"] is not None
        assert auto["schedule_label"] == "Every 30 min"

        # 3. Manual synchronous Run Now
        run_resp = tc.post(f"/api/v1/automations/{aid}/run", json={"wait": True})
        assert run_resp.status_code == 200, run_resp.text
        run = run_resp.json()["run"]
        assert run["status"] == "succeeded"
        assert run["trigger"] == "manual"
        assert "Quick Check" in run["summary"]

        # History & list updated
        runs = tc.get(f"/api/v1/automations/{aid}/runs").json()
        assert len(runs) == 1
        listing = tc.get("/api/v1/automations").json()
        assert len(listing["automations"]) == 1
        assert listing["automations"][0]["run_count"] == 1
        assert listing["automations"][0]["last_status"] == "succeeded"

        # 4. Pause & re-enable via PATCH
        paused = tc.patch(f"/api/v1/automations/{aid}", json={"enabled": False}).json()
        assert paused["enabled"] is False
        assert paused["next_run_at"] is None

        resumed = tc.patch(
            f"/api/v1/automations/{aid}",
            json={"enabled": True, "schedule_kind": "once", "run_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()},
        ).json()
        assert resumed["enabled"] is True
        assert resumed["next_run_at"] is not None

        # 5. Scheduler tick_once triggers due one-shot automation and auto-disables it after run
        import asyncio

        async def _tick_and_drain() -> list[str]:
            sched = app.state.daemon.automation_scheduler
            launched = await sched.tick_once()
            if sched._bg_tasks:
                await asyncio.gather(*list(sched._bg_tasks))
            return launched

        launched_ids = asyncio.run(_tick_and_drain())
        assert aid in launched_ids

        detail = tc.get(f"/api/v1/automations/{aid}").json()
        assert detail["automation"]["run_count"] == 2
        assert detail["automation"]["enabled"] is False  # one-shot auto-disabled after scheduled run
        assert detail["automation"]["next_run_at"] is None
        assert len(detail["runs"]) == 2

        # 6. Delete automation
        del_resp = tc.delete(f"/api/v1/automations/{aid}")
        assert del_resp.status_code == 200
        assert tc.get(f"/api/v1/automations/{aid}").status_code == 404


def test_automation_agent_prompt_action_with_mock_engine(tmp_path: Path) -> None:
    from collections.abc import AsyncIterator

    from moonlight.events import EventType, MoonlightEvent
    from moonlight.runtime.engine import AgentEngine, ApprovalDecision, TurnContext

    class _StubEngine(AgentEngine):
        engine_id = "stub"

        async def run_turn(self, ctx: TurnContext) -> AsyncIterator[MoonlightEvent]:
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TURN_STARTED,
                data={"engine": "stub"},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.ASSISTANT_TEXT_DELTA,
                data={"delta": f"Automated reply for: {ctx.user_message}"},
            )
            yield MoonlightEvent(
                session_id=ctx.session_id,
                turn_id=ctx.turn_id,
                type=EventType.TURN_COMPLETED,
                data={"text": f"Automated reply for: {ctx.user_message}"},
            )

        async def resume_approval(
            self,
            ctx: TurnContext,
            approval_id: str,
            decision: ApprovalDecision,
        ) -> AsyncIterator[MoonlightEvent]:
            if False:
                yield MoonlightEvent(session_id=ctx.session_id, turn_id=ctx.turn_id, type=EventType.TURN_COMPLETED)

        async def cancel(self, session_id: str, turn_id: str) -> None:
            return None

    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(research_cli_root=tmp_path / "rc", outputs_root=tmp_path / "outputs")
    stub = _StubEngine()
    app = create_app(
        config=cfg,
        paths=paths,
        engines={"deepagents": stub, "native": stub},
        manage_lifecycle=False,
        start_idle_reaper=False,
    )

    with TestClient(app) as tc:
        auto = tc.post(
            "/api/v1/automations",
            json={
                "name": "Daily Digest Agent",
                "schedule_kind": "cron",
                "cron_expr": "0 9 * * *",
                "action_kind": "agent_prompt",
                "prompt": "Summarize today status",
                "cwd": str(tmp_path),
                "reuse_session": True,
            },
        ).json()
        aid = auto["id"]

        run1 = tc.post(f"/api/v1/automations/{aid}/run", json={"wait": True}).json()["run"]
        assert run1["status"] == "succeeded"
        assert run1["session_id"] is not None
        assert "Automated reply for: Summarize today status" in run1["summary"]

        # Second run reuses the exact same session_id because reuse_session=True
        run2 = tc.post(f"/api/v1/automations/{aid}/run", json={"wait": True}).json()["run"]
        assert run2["status"] == "succeeded"
        assert run2["session_id"] == run1["session_id"]
