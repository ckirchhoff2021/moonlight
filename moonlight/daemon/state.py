"""Shared DaemonState container, per-session locking, event ring buffer, and test run registry."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from moonlight.automations.scheduler import AutomationScheduler
from moonlight.capabilities.skills import SkillsScanner
from moonlight.capabilities.studios import StudiosManager
from moonlight.capabilities.tester import CapabilityTester
from moonlight.config import (
    MoonlightConfig,
    MoonlightPaths,
    load_config,
)
from moonlight.dispatch.adapters import CLIRegistry
from moonlight.dispatch.mcp_bridge import MCPBridge
from moonlight.dispatch.runner import TaskRunner
from moonlight.events import EventBus, EventType, MoonlightEvent
from moonlight.evolution.manager import EvolutionManager
from moonlight.knowledge.vault import KnowledgeEngine
from moonlight.memory.manager import MemoryManager
from moonlight.runtime.deepagents_engine import DeepAgentsEngine
from moonlight.runtime.engine import AgentEngine, TurnContext
from moonlight.runtime.native_engine import NativeEngine
from moonlight.runtime.router import ModelRouter
from moonlight.services.supervisor import ServiceSupervisor
from moonlight.storage.db import Storage
from moonlight.tools.registry import ToolRegistry, build_default_registry


@dataclass
class ActiveSessionTurn:
    """Tracks an in-flight or approval-paused turn for a session."""

    turn_id: str
    engine_id: str
    ctx: TurnContext
    task: asyncio.Task[Any] | None = None
    awaiting_approval_id: str | None = None
    cancel_requested: bool = False


@dataclass
class CapabilityTestRunState:
    """Tracks a live capability test run and buffers events for race-free WS replay."""

    run_id: str
    mode: str
    status: str = "running"
    events: list[dict[str, Any]] = field(default_factory=list)
    results: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] | None = None
    task: asyncio.Task[Any] | None = None
    subscribers: set[asyncio.Queue[dict[str, Any] | None]] = field(default_factory=set)

    def push_event(self, payload: dict[str, Any]) -> None:
        self.events.append(payload)
        for q in list(self.subscribers):
            q.put_nowait(payload)

    def finish(self, summary: dict[str, Any] | None = None) -> None:
        self.status = "completed"
        if summary is not None:
            self.summary = summary
        for q in list(self.subscribers):
            q.put_nowait(None)


class DaemonState:
    """Central dependency container owned by the FastAPI Daemon app."""

    def __init__(
        self,
        *,
        paths: MoonlightPaths,
        config: MoonlightConfig,
        storage: Storage,
        event_bus: EventBus,
        router: ModelRouter,
        tool_registry: ToolRegistry,
        engines: dict[str, AgentEngine],
        supervisor: ServiceSupervisor,
        cli_registry: CLIRegistry,
        task_runner: TaskRunner,
        mcp_bridge: MCPBridge,
        skills_scanner: SkillsScanner,
        studios_manager: StudiosManager,
        tester: CapabilityTester,
        kb_engine: KnowledgeEngine,
        memory_manager: MemoryManager,
        evolution_manager: EvolutionManager,
        owns_storage: bool = False,
        manage_lifecycle: bool = True,
        start_idle_reaper: bool = True,
    ) -> None:
        self.paths = paths
        self.config = config
        self.storage = storage
        self.event_bus = event_bus
        self.router = router
        self.tool_registry = tool_registry
        self.engines = engines
        self.supervisor = supervisor
        self.cli_registry = cli_registry
        self.task_runner = task_runner
        self.mcp_bridge = mcp_bridge
        self.skills_scanner = skills_scanner
        self.studios_manager = studios_manager
        self.tester = tester
        self.kb_engine = kb_engine
        self.memory_manager = memory_manager
        self.evolution_manager = evolution_manager
        self.owns_storage = owns_storage
        self.manage_lifecycle = manage_lifecycle
        self.start_idle_reaper = start_idle_reaper

        # Per-session execution state, locks, and short recent event ring buffer
        self.session_locks: dict[str, asyncio.Lock] = {}
        self.active_turns: dict[str, ActiveSessionTurn] = {}
        self.session_allowlists: dict[str, set[str]] = {}
        self.session_event_buffers: dict[str, deque[MoonlightEvent]] = {}

        # Live capability test run registry
        self.capability_test_runs: dict[str, CapabilityTestRunState] = {}

        # Scheduled automations engine
        self.automation_scheduler = AutomationScheduler(lambda: self)

        # Background idle reaper task
        self.idle_reaper_task: asyncio.Task[Any] | None = None

    def get_session_lock(self, session_id: str) -> asyncio.Lock:
        lock = self.session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self.session_locks[session_id] = lock
        return lock

    def get_session_allowlist(self, session_id: str) -> set[str]:
        allow = self.session_allowlists.get(session_id)
        if allow is None:
            allow = set()
            self.session_allowlists[session_id] = allow
        return allow

    def record_session_event(self, event: MoonlightEvent) -> None:
        if not event.session_id:
            return
        buf = self.session_event_buffers.get(event.session_id)
        if buf is None:
            buf = deque(maxlen=200)
            self.session_event_buffers[event.session_id] = buf
        buf.append(event)

    def get_recent_session_events(
        self,
        session_id: str,
        *,
        turn_id: str | None = None,
        recent_completed_window_sec: float = 5.0,
    ) -> list[MoonlightEvent]:
        buf = self.session_event_buffers.get(session_id)
        if not buf:
            return []
        events = list(buf)
        if turn_id is not None:
            return [ev for ev in events if ev.turn_id == turn_id]
        active = self.active_turns.get(session_id)
        if active is not None:
            target_turn = active.turn_id
            return [ev for ev in events if ev.turn_id == target_turn] if target_turn else events
        # No active turn: only replay a very recently finished turn (REST->WS attach race window)
        last_ev = events[-1]
        try:
            ts = datetime.fromisoformat(last_ev.timestamp)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            age_sec = (datetime.now(UTC) - ts).total_seconds()
        except Exception:  # noqa: BLE001
            age_sec = 0.0
        if age_sec > recent_completed_window_sec:
            return []
        target_turn = last_ev.turn_id
        return [ev for ev in events if ev.turn_id == target_turn] if target_turn else events

    def is_session_busy(self, session_id: str) -> bool:
        turn = self.active_turns.get(session_id)
        if turn is None:
            return False
        if turn.awaiting_approval_id is not None:
            return True
        return bool(turn.task is not None and not turn.task.done())

    def get_engine(self, engine_id: str | None = None) -> AgentEngine:
        chosen = engine_id or self.config.runtime.default_engine
        engine = self.engines.get(chosen)
        if engine is not None:
            return engine
        if self.engines:
            return next(iter(self.engines.values()))
        raise KeyError(f"No engine available for {chosen!r}")


def create_daemon_state(
    *,
    config: MoonlightConfig | None = None,
    paths: MoonlightPaths | None = None,
    storage: Storage | None = None,
    event_bus: EventBus | None = None,
    router: ModelRouter | None = None,
    tool_registry: ToolRegistry | None = None,
    engines: dict[str, AgentEngine] | None = None,
    supervisor: ServiceSupervisor | None = None,
    cli_registry: CLIRegistry | None = None,
    task_runner: TaskRunner | None = None,
    mcp_bridge: MCPBridge | None = None,
    skills_scanner: SkillsScanner | None = None,
    studios_manager: StudiosManager | None = None,
    tester: CapabilityTester | None = None,
    kb_engine: KnowledgeEngine | None = None,
    memory_manager: MemoryManager | None = None,
    evolution_manager: EvolutionManager | None = None,
    manage_lifecycle: bool = True,
    start_idle_reaper: bool = True,
) -> DaemonState:
    """Wire together all Moonlight subsystems into a DaemonState with full DI support."""
    resolved_paths = paths or MoonlightPaths.from_env()
    resolved_config = config or load_config(paths=resolved_paths, readonly=True)
    state_ref: list[DaemonState | None] = [None]

    def _dynamic_secrets() -> list[str]:
        active_cfg = state_ref[0].config if state_ref[0] is not None else resolved_config
        return active_cfg.get_secret_values(paths=resolved_paths)

    owns_storage = storage is None
    if storage is None:
        resolved_paths.home.mkdir(parents=True, exist_ok=True)
        resolved_storage = Storage(
            resolved_paths.db_path,
            secret_values_provider=_dynamic_secrets,
        )
    else:
        resolved_storage = storage

    resolved_bus = event_bus or EventBus()
    resolved_router = router or ModelRouter(resolved_config, paths=resolved_paths)
    resolved_supervisor = supervisor or ServiceSupervisor(
        resolved_config,
        paths=resolved_paths,
        event_bus=resolved_bus,
    )
    resolved_cli_registry = cli_registry or CLIRegistry(paths=resolved_paths)
    resolved_task_runner = task_runner or TaskRunner(
        resolved_storage,
        resolved_bus,
        config=resolved_config,
        paths=resolved_paths,
        adapters=resolved_cli_registry,
    )
    resolved_mcp = mcp_bridge or MCPBridge(
        adapters=resolved_cli_registry,
        paths=resolved_paths,
        config=resolved_config,
    )
    resolved_skills = skills_scanner or SkillsScanner(
        config=resolved_config,
        paths=resolved_paths,
    )
    resolved_studios = studios_manager or StudiosManager(
        config=resolved_config,
        paths=resolved_paths,
    )
    resolved_kb = kb_engine or KnowledgeEngine(
        config=resolved_config,
        paths=resolved_paths,
    )
    resolved_memory = memory_manager or MemoryManager(
        resolved_storage,
        config=resolved_config,
        paths=resolved_paths,
        kb_engine=resolved_kb,
    )

    def _harness_memory_checker() -> dict[str, Any]:
        mem = resolved_supervisor.get_memory_status()
        active_services = [
            svc.id
            for svc in resolved_supervisor.list_services()
            if svc.loaded or svc.status == "starting"
        ]
        return {
            "active_services": active_services,
            "active_local_models_gb": mem.active_loaded_gb,
            "local_models_budget_gb": mem.budget_gb,
        }

    resolved_evolution = evolution_manager or EvolutionManager(
        resolved_storage,
        config=resolved_config,
        paths=resolved_paths,
        memory_manager=resolved_memory,
        memory_checker=_harness_memory_checker,
    )
    resolved_tester = tester or CapabilityTester(
        config=resolved_config,
        paths=resolved_paths,
        supervisor=resolved_supervisor,
        cli_registry=resolved_cli_registry,
        skills_scanner=resolved_skills,
        studios_manager=resolved_studios,
        model_router=resolved_router,
        knowledge_engine=resolved_kb,
        event_bus=resolved_bus,
    )

    async def _subagent_runner(role: str, prompt: str, cwd: str) -> str:
        """Execute a focused read-only subagent turn using NativeEngine."""
        sub_state = state_ref[0]
        if sub_state is None:
            return f"[subagent:{role}] Daemon state not initialized."
        sub_engine = sub_state.engines.get("native") or next(iter(sub_state.engines.values()), None)
        if sub_engine is None:
            return f"[subagent:{role}] No runtime engine available."

        sub_ctx = TurnContext(
            session_id=f"subagent_{role}_{id(prompt) & 0xFFFF:x}",
            user_message=prompt,
            cwd=Path(cwd).expanduser().resolve() if cwd else Path.cwd(),
            mode="plan",
            system_prompt=(
                f"You are a focused Moonlight subagent acting as '{role}'. "
                "Operate strictly in read-only mode, verify facts directly from files/tools, "
                "and return a concise structured report."
            ),
            max_turns=8,
        )
        chunks: list[str] = []
        err_text = ""
        async for ev in sub_engine.run_turn(sub_ctx):
            if ev.type == EventType.ASSISTANT_TEXT_DELTA and ev.data.get("delta"):
                chunks.append(str(ev.data["delta"]))
            elif ev.type == EventType.TURN_FAILED and ev.data.get("error"):
                err_text = str(ev.data["error"])
        if err_text:
            return f"[subagent:{role}] Failed: {err_text}"
        out = "".join(chunks).strip()
        return f"[subagent:{role}]\n{out}" if out else f"[subagent:{role}] Completed with no text output."

    resolved_registry = tool_registry or build_default_registry(
        supervisor=resolved_supervisor,
        config=resolved_config,
        paths=resolved_paths,
        task_runner=resolved_task_runner,
        runner=resolved_task_runner,
        adapters=resolved_cli_registry,
        cli_registry=resolved_cli_registry,
        storage=resolved_storage,
        kb_engine=resolved_kb,
        memory_manager=resolved_memory,
        evolution_manager=resolved_evolution,
        skills_scanner=resolved_skills,
        studios_manager=resolved_studios,
        subagent_runner=_subagent_runner,
    )

    if engines is not None:
        resolved_engines = dict(engines)
    else:
        # Pass event_bus=None so sessions._consume_turn_stream is the sole publisher
        # and guarantees persistence before terminal turn events are emitted.
        resolved_engines = {
            "deepagents": DeepAgentsEngine(
                resolved_config,
                paths=resolved_paths,
                router=resolved_router,
                registry=resolved_registry,
                storage=resolved_storage,
                event_bus=None,
            ),
            "native": NativeEngine(
                resolved_config,
                paths=resolved_paths,
                router=resolved_router,
                registry=resolved_registry,
                storage=resolved_storage,
                event_bus=None,
            ),
        }

    state = DaemonState(
        paths=resolved_paths,
        config=resolved_config,
        storage=resolved_storage,
        event_bus=resolved_bus,
        router=resolved_router,
        tool_registry=resolved_registry,
        engines=resolved_engines,
        supervisor=resolved_supervisor,
        cli_registry=resolved_cli_registry,
        task_runner=resolved_task_runner,
        mcp_bridge=resolved_mcp,
        skills_scanner=resolved_skills,
        studios_manager=resolved_studios,
        tester=resolved_tester,
        kb_engine=resolved_kb,
        memory_manager=resolved_memory,
        evolution_manager=resolved_evolution,
        owns_storage=owns_storage,
        manage_lifecycle=manage_lifecycle,
        start_idle_reaper=start_idle_reaper,
    )
    state_ref[0] = state
    return state
