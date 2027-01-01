"""Unified AgentEngine protocol, TurnContext, and ApprovalDecision types."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from moonlight.events import MoonlightEvent
from moonlight.runtime.approval import ModeName

EngineId = Literal["deepagents", "native"]
ApprovalDecisionType = Literal["allow_once", "allow_session", "deny"]


@dataclass(slots=True)
class ApprovalDecision:
    """User or policy response to a pending tool approval."""

    decision: ApprovalDecisionType
    reason: str = ""


@dataclass(slots=True)
class TurnContext:
    """Execution context passed into AgentEngine.run_turn / resume_approval."""

    session_id: str
    turn_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    user_message: str = ""
    cwd: Path = field(default_factory=lambda: Path.cwd())
    mode: ModeName = "accept-edits"
    model_override: str | None = None
    role: str = "brain"
    system_prompt: str = ""
    history: list[dict[str, Any]] = field(default_factory=list)
    session_allowlist: set[str] = field(default_factory=set)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    explicit_cli_readonly: bool = False
    max_turns: int = 24
    skills: list[str] | None = None
    memory_paths: list[str] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class AgentEngine(Protocol):
    """Pluggable agent execution backend protocol (DeepAgents / Native)."""

    engine_id: EngineId

    async def run_turn(self, ctx: TurnContext) -> AsyncIterator[MoonlightEvent]:
        """Run an agent turn and yield standardized MoonlightEvent envelopes."""
        ...

    async def resume_approval(
        self,
        ctx: TurnContext,
        approval_id: str,
        decision: ApprovalDecision,
    ) -> AsyncIterator[MoonlightEvent]:
        """Resume a paused turn after human approval/rejection."""
        ...

    async def cancel(self, session_id: str, turn_id: str) -> None:
        """Request cancellation of an in-flight turn."""
        ...
