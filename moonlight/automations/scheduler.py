"""Background Automation Scheduler executing Agent prompts, CLI dispatches, and Capability checks."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from moonlight.automations.cron import compute_next_run_iso, describe_schedule
from moonlight.config import DEFAULT_OBSIDIAN_VAULT_ROOT, get_repo_root
from moonlight.events import EventType, MoonlightEvent
from moonlight.storage.db import AutomationRecord, AutomationRunRecord

if TYPE_CHECKING:
    from moonlight.daemon.state import DaemonState

logger = logging.getLogger(__name__)

AUTOMATION_PRESETS: list[dict[str, Any]] = [
    {
        "id": "morning_obsidian_digest",
        "name": "Morning Obsidian Digest",
        "description": "Summarize recent Obsidian daily journal notes and highlight open follow-ups every morning.",
        "schedule_kind": "cron",
        "cron_expr": "0 9 * * *",
        "action_kind": "agent_prompt",
        "prompt": (
            "Check my recent Obsidian daily journal entries from the past 3 days, summarize completed progress, "
            "and list the top 3 priorities for today."
        ),
        "cwd": str(DEFAULT_OBSIDIAN_VAULT_ROOT),
        "engine": "deepagents",
        "mode": "plan",
        "reuse_session": True,
    },
    {
        "id": "weekday_git_recap",
        "name": "Weekday Workspace Git Recap",
        "description": "Inspect uncommitted changes and recent commits in the workspace every weekday at 18:00.",
        "schedule_kind": "cron",
        "cron_expr": "0 18 * * 1-5",
        "action_kind": "agent_prompt",
        "prompt": (
            "/plan Inspect `git status` and recent commits in this workspace, summarize today's progress, "
            "and flag any uncommitted risks or missing tests."
        ),
        "cwd": str(get_repo_root()),
        "engine": "deepagents",
        "mode": "plan",
        "reuse_session": False,
    },
    {
        "id": "nightly_capability_check",
        "name": "Nightly Capability Health Check",
        "description": "Run a zero-GPU Quick Check across local services, external CLIs, Obsidian vault, and providers.",
        "schedule_kind": "cron",
        "cron_expr": "0 23 * * *",
        "action_kind": "capability_check",
        "prompt": "quick",
        "cwd": str(get_repo_root()),
        "engine": "deepagents",
        "mode": "plan",
        "reuse_session": False,
    },
    {
        "id": "weekly_codex_review",
        "name": "Weekly Codex Code Review",
        "description": "Dispatch local Codex CLI for a read-only workspace audit every Monday at 10:00.",
        "schedule_kind": "cron",
        "cron_expr": "0 10 * * 1",
        "action_kind": "cli_dispatch",
        "cli_name": "codex",
        "prompt": "Review recent changes in this repository and list potential bugs or test gaps.",
        "cwd": str(get_repo_root()),
        "engine": "deepagents",
        "mode": "plan",
        "reuse_session": False,
    },
    {
        "id": "interval_research_check",
        "name": "Periodic Workspace Monitor",
        "description": "Run a lightweight check every 60 minutes (great for long-running background monitoring).",
        "schedule_kind": "interval",
        "interval_minutes": 60,
        "action_kind": "agent_prompt",
        "prompt": "Check workspace status, recent logs, and report whether any action is required.",
        "cwd": str(get_repo_root()),
        "engine": "deepagents",
        "mode": "plan",
        "reuse_session": True,
    },
]


def _parse_utc_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class AutomationScheduler:
    """Async background scheduler driving persistent Moonlight Automations."""

    def __init__(self, state_getter: Any, *, poll_interval: float = 10.0) -> None:
        self._state_getter = state_getter
        self.poll_interval = max(1.0, float(poll_interval))
        self._running_ids: set[str] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._loop_task: asyncio.Task[Any] | None = None
        self._started_at: str | None = None

    @property
    def state(self) -> DaemonState:
        return self._state_getter()

    def is_running(self) -> bool:
        return self._loop_task is not None and not self._loop_task.done()

    def active_automation_ids(self) -> list[str]:
        return sorted(self._running_ids)

    def start(self) -> None:
        if self.is_running():
            return
        self._started_at = datetime.now(UTC).isoformat()
        self._loop_task = asyncio.create_task(
            self.scheduler_loop(),
            name="moonlight-automation-scheduler",
        )

    async def stop(self) -> None:
        if self._loop_task is not None:
            self._loop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop_task
            self._loop_task = None
        for task in list(self._bg_tasks):
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._bg_tasks.clear()
        self._running_ids.clear()

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "running": self.is_running(),
            "poll_interval_sec": self.poll_interval,
            "started_at": self._started_at,
            "active_run_ids": sorted(self._running_ids),
        }

    def to_dto(self, rec: AutomationRecord) -> dict[str, Any]:
        data = rec.model_dump(mode="json")
        data["schedule_label"] = describe_schedule(
            schedule_kind=rec.schedule_kind,
            cron_expr=rec.cron_expr,
            interval_minutes=rec.interval_minutes,
            run_at=rec.run_at,
        )
        data["is_running_now"] = rec.id in self._running_ids
        return data

    async def scheduler_loop(self) -> None:
        """Continuously poll SQLite for due enabled automations and launch them without overlap."""
        while True:
            try:
                await self.tick_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Automation scheduler tick error: %s", exc)
            await asyncio.sleep(self.poll_interval)

    async def tick_once(self, *, now: datetime | None = None) -> list[str]:
        """Check all enabled automations and trigger any that are due. Returns launched automation IDs."""
        current = (now or datetime.now(UTC)).astimezone(UTC)
        launched: list[str] = []
        automations = self.state.storage.list_automations(enabled_only=True)

        for auto in automations:
            if auto.id in self._running_ids:
                continue
            if auto.max_runs is not None and auto.run_count >= auto.max_runs:
                self.state.storage.update_automation(auto.id, enabled=False, next_run_at=None)
                continue

            due_dt = _parse_utc_iso(auto.next_run_at)
            if due_dt is None:
                try:
                    computed = compute_next_run_iso(
                        schedule_kind=auto.schedule_kind,
                        cron_expr=auto.cron_expr,
                        interval_minutes=auto.interval_minutes,
                        run_at=auto.run_at,
                        after=current.astimezone(),
                        enabled=True,
                    )
                    self.state.storage.update_automation(auto.id, next_run_at=computed)
                except ValueError:
                    self.state.storage.update_automation(auto.id, enabled=False, next_run_at=None)
                continue

            if due_dt <= current:
                self._launch_background(auto.id, trigger="schedule")
                launched.append(auto.id)
        return launched

    def _launch_background(
        self,
        automation_id: str,
        *,
        trigger: Literal["schedule", "manual"] = "schedule",
    ) -> asyncio.Task[AutomationRunRecord]:
        task = asyncio.create_task(
            self.execute_automation(automation_id, trigger=trigger),
            name=f"moonlight-automation-{automation_id[:8]}",
        )
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def trigger_now(
        self,
        automation_id: str,
        *,
        wait: bool = False,
    ) -> AutomationRunRecord:
        """Manually trigger an automation immediately."""
        auto = self.state.storage.get_automation(automation_id)
        if auto is None:
            raise KeyError(f"Automation not found: {automation_id}")
        if automation_id in self._running_ids:
            raise RuntimeError(f"Automation '{auto.name}' is already running")

        if wait:
            return await self.execute_automation(automation_id, trigger="manual")

        run = self.state.storage.create_automation_run(
            automation_id=automation_id,
            trigger="manual",
        )
        self._running_ids.add(automation_id)
        self.state.storage.update_automation(
            automation_id,
            last_status="running",
            last_run_at=run.started_at,
        )
        task = asyncio.create_task(
            self._execute_with_existing_run(auto, run, trigger="manual"),
            name=f"moonlight-automation-manual-{automation_id[:8]}",
        )
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        await asyncio.sleep(0)
        return run

    async def execute_automation(
        self,
        automation_id: str,
        *,
        trigger: Literal["schedule", "manual"] = "schedule",
    ) -> AutomationRunRecord:
        auto = self.state.storage.get_automation(automation_id)
        if auto is None:
            raise KeyError(f"Automation not found: {automation_id}")
        if automation_id in self._running_ids:
            raise RuntimeError(f"Automation '{auto.name}' is already running")

        self._running_ids.add(automation_id)
        run = self.state.storage.create_automation_run(
            automation_id=automation_id,
            trigger=trigger,
        )
        self.state.storage.update_automation(
            automation_id,
            last_status="running",
            last_run_at=run.started_at,
        )
        return await self._execute_with_existing_run(auto, run, trigger=trigger)

    async def _execute_with_existing_run(
        self,
        auto: AutomationRecord,
        run: AutomationRunRecord,
        *,
        trigger: Literal["schedule", "manual"],
    ) -> AutomationRunRecord:
        t0 = time.monotonic()
        st = self.state
        session_id: str | None = None
        task_id: str | None = None
        summary = ""
        error = ""
        status: Literal["succeeded", "failed"] = "succeeded"

        await st.event_bus.publish(
            MoonlightEvent(
                session_id="",
                turn_id=run.id,
                type=EventType.AUTOMATION_RUN_STARTED,
                data={
                    "automation_id": auto.id,
                    "run_id": run.id,
                    "name": auto.name,
                    "trigger": trigger,
                },
            )
        )

        try:
            if auto.action_kind == "capability_check":
                summary = await self._run_capability_check(auto)
            elif auto.action_kind == "cli_dispatch":
                task_id, summary = await self._run_cli_dispatch(auto)
            else:
                session_id, summary = await self._run_agent_prompt(auto)
        except Exception as exc:  # noqa: BLE001
            status = "failed"
            error = str(exc)
            summary = f"Failed: {error[:240]}"
            logger.warning("Automation '%s' (%s) failed: %s", auto.name, auto.id, exc)
        finally:
            self._running_ids.discard(auto.id)

        duration_ms = int((time.monotonic() - t0) * 1000)
        finished_run = st.storage.finish_automation_run(
            run.id,
            status=status,
            summary=summary,
            error=error,
            duration_ms=duration_ms,
            session_id=session_id,
            task_id=task_id,
        )

        # Compute updated run_count, enabled state, and next_run_at
        latest = st.storage.get_automation(auto.id)
        if latest is not None:
            new_run_count = latest.run_count + 1
            still_enabled = latest.enabled
            if latest.schedule_kind == "once" and trigger == "schedule":
                still_enabled = False
            if latest.max_runs is not None and new_run_count >= latest.max_runs:
                still_enabled = False

            next_run_iso: str | None = latest.next_run_at
            if not still_enabled:
                next_run_iso = None
            elif trigger == "schedule" or not latest.next_run_at:
                try:
                    next_run_iso = compute_next_run_iso(
                        schedule_kind=latest.schedule_kind,
                        cron_expr=latest.cron_expr,
                        interval_minutes=latest.interval_minutes,
                        run_at=latest.run_at,
                        after=datetime.now().astimezone(),
                        enabled=still_enabled,
                    )
                except ValueError:
                    next_run_iso = None
                    still_enabled = False

            update_fields: dict[str, Any] = {
                "run_count": new_run_count,
                "enabled": still_enabled,
                "last_run_at": run.started_at,
                "last_status": status,
                "last_summary": summary[:600],
                "next_run_at": next_run_iso,
            }
            if session_id:
                update_fields["session_id"] = session_id
            st.storage.update_automation(auto.id, **update_fields)

        await st.event_bus.publish(
            MoonlightEvent(
                session_id=session_id or "",
                turn_id=run.id,
                type=(
                    EventType.AUTOMATION_RUN_COMPLETED
                    if status == "succeeded"
                    else EventType.AUTOMATION_RUN_FAILED
                ),
                data={
                    "automation_id": auto.id,
                    "run_id": run.id,
                    "name": auto.name,
                    "status": status,
                    "summary": summary[:300],
                    "error": error[:300],
                    "session_id": session_id,
                    "task_id": task_id,
                    "duration_ms": duration_ms,
                },
            )
        )
        return finished_run or run

    async def _run_capability_check(self, auto: AutomationRecord) -> str:
        mode = (auto.prompt or "quick").strip().lower()
        if mode == "full":
            passed = 0
            failed = 0
            async for ev in self.state.tester.run_full_live_test():
                if ev.type == "test.item" and ev.status == "completed":
                    if ev.ok:
                        passed += 1
                    else:
                        failed += 1
            return f"Full Live Test completed: {passed} passed, {failed} failed."

        report = await self.state.tester.run_quick_check()
        return (
            f"Quick Check ({report.status}): "
            f"{report.passed}/{report.total} passed, {report.failed} failed."
        )

    async def _run_cli_dispatch(self, auto: AutomationRecord) -> tuple[str, str]:
        cli_name = (auto.cli_name or "").strip()
        if not cli_name:
            raise ValueError("cli_name is required for cli_dispatch automation")
        cwd_path = Path(auto.cwd or ".").expanduser()
        task = await self.state.task_runner.dispatch(
            cli_name,
            prompt=auto.prompt,
            args=list(auto.cli_args or []),
            cwd=cwd_path,
            source="automation",
            background=False,
        )
        if task.status != "succeeded":
            raise RuntimeError(task.summary or f"CLI '{cli_name}' exited with status {task.status}")
        return task.id, task.summary or f"CLI '{cli_name}' succeeded"

    async def _run_agent_prompt(self, auto: AutomationRecord) -> tuple[str, str]:
        from moonlight.daemon.routes.sessions import SendMessageReq, _start_session_turn

        prompt = (auto.prompt or "").strip()
        if not prompt:
            raise ValueError("prompt is required for agent_prompt automation")

        st = self.state
        session = None
        if auto.reuse_session and auto.session_id:
            session = st.storage.get_session(auto.session_id)

        if session is None:
            stamp = datetime.now().astimezone().strftime("%m-%d %H:%M")
            session = st.storage.create_session(
                title=f"[Auto] {auto.name} · {stamp}",
                cwd=auto.cwd or str(get_repo_root()),
                engine=auto.engine or st.config.runtime.default_engine,
                mode=auto.mode or st.config.runtime.default_mode,
                model_override=auto.model_override,
            )

        req = SendMessageReq(
            content=prompt,
            mode=auto.mode,  # type: ignore[arg-type]
            engine=auto.engine,  # type: ignore[arg-type]
            model_override=auto.model_override,
        )
        start_info = await _start_session_turn(st, session, req)
        turn_id = str(start_info.get("turn_id") or "")

        active_turn = st.active_turns.get(session.id)
        if active_turn is not None and active_turn.task is not None:
            await active_turn.task

        # Inspect persisted messages for the assistant output of this turn
        msgs = st.storage.list_messages(session.id)
        reply = ""
        for m in reversed(msgs):
            if m.role == "assistant" and (not turn_id or m.turn_id == turn_id):
                reply = (m.content or "").strip()
                break
        if not reply:
            # Check if paused awaiting approval
            pending = st.storage.list_approvals(session.id, status="pending")
            if pending:
                reply = f"Paused awaiting user approval for {pending[0].tool_name} in session."
            else:
                reply = "Agent turn completed."
        return session.id, reply[:500]
