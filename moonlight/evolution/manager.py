"""Unified EvolutionManager coordinating L1 Reflection, L2 Skill-Opt, and L3 RSI/Harness-RL."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from moonlight.config import MoonlightConfig, MoonlightPaths, load_config
from moonlight.evolution.reflect import L1Reflector, SummarizerFn
from moonlight.evolution.rsi_bridge import HarnessRLBridge, RSIBridge
from moonlight.evolution.skill_opt import L2SkillOptimizer, SkillEvalFn, SkillOptimizerFn
from moonlight.memory.manager import MemoryManager
from moonlight.storage.db import (
    EvolutionProposalRecord,
    ProposalStatus,
    ProposalTier,
    Storage,
    TraceRecord,
)


class EvolutionManager:
    """Facade for L1/L2/L3 self-evolution with unified proposals, approvals, and rollbacks."""

    def __init__(
        self,
        storage: Storage,
        *,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
        memory_manager: MemoryManager | None = None,
        memory_checker: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.storage = storage
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self.memory = memory_manager or MemoryManager(
            storage, config=self.config, paths=self.paths
        )
        self.l1 = L1Reflector(
            storage, memory_manager=self.memory, config=self.config, paths=self.paths
        )
        self.l2 = L2SkillOptimizer(storage, config=self.config, paths=self.paths)
        self.rsi = RSIBridge(storage, config=self.config, paths=self.paths)
        self.harness_rl = HarnessRLBridge(
            storage, config=self.config, paths=self.paths, memory_checker=memory_checker
        )

    def list_proposals(
        self,
        *,
        tier: ProposalTier | None = None,
        status: ProposalStatus | None = None,
        limit: int = 200,
    ) -> list[EvolutionProposalRecord]:
        return self.storage.list_proposals(tier=tier, status=status, limit=limit)

    def get_proposal(self, proposal_id: str) -> EvolutionProposalRecord | None:
        return self.storage.get_proposal(proposal_id)

    def list_traces(
        self,
        *,
        session_id: str | None = None,
        skill_name: str | None = None,
        limit: int = 200,
    ) -> list[TraceRecord]:
        return self.storage.list_traces(
            session_id=session_id, skill_name=skill_name, limit=limit
        )

    def record_trace(self, **kwargs: Any) -> TraceRecord:
        return self.l2.record_trace(**kwargs)

    def reflect_session(
        self,
        session_id: str,
        *,
        summarizer: SummarizerFn | None = None,
    ) -> list[EvolutionProposalRecord]:
        return self.l1.reflect_session(session_id, summarizer=summarizer)

    def propose_skill_optimization(
        self,
        skill_name: str,
        *,
        optimizer_fn: SkillOptimizerFn | None = None,
        eval_runner: SkillEvalFn | None = None,
    ) -> EvolutionProposalRecord:
        return self.l2.propose_skill_optimization(
            skill_name, optimizer_fn=optimizer_fn, eval_runner=eval_runner
        )

    def run_rsi(
        self,
        project: str = "default",
        *,
        generations: int = 2,
        candidates: int = 2,
        provider: str = "mock",
        runner_fn: Callable[[Path], dict[str, Any]] | None = None,
    ) -> EvolutionProposalRecord:
        return self.rsi.run(
            project,
            generations=generations,
            candidates=candidates,
            provider=provider,
            runner_fn=runner_fn,
        )

    def run_harness_rl(
        self,
        project: str = "default",
        *,
        steps: int = 5,
        batch_size: int = 2,
        group_size: int = 4,
        runner_fn: Callable[[Path], dict[str, Any]] | None = None,
    ) -> EvolutionProposalRecord:
        return self.harness_rl.run_train(
            project,
            steps=steps,
            batch_size=batch_size,
            group_size=group_size,
            runner_fn=runner_fn,
        )

    def get_rsi_status(self, project: str | None = None) -> dict[str, Any]:
        rsi_stat = self.rsi.status(project=project)
        hrl_stat = self.harness_rl.get_status(project=project or "default")
        return {
            **rsi_stat,
            "harness_rl": hrl_stat,
        }

    def approve_proposal(self, proposal_id: str) -> EvolutionProposalRecord:
        prop = self.storage.get_proposal(proposal_id)
        if prop is None:
            raise KeyError(f"Proposal not found: {proposal_id}")
        if prop.status != "pending":
            raise ValueError(f"Proposal {proposal_id} is {prop.status}, expected pending")
        if prop.tier == "L1":
            return self.l1.apply_l1_proposal(proposal_id)
        if prop.tier == "L2":
            return self.l2.apply_l2_proposal(proposal_id)
        if prop.tier == "L3":
            if prop.target_type == "lora_adapter":
                return self.harness_rl.apply_lora_proposal(prop)
            return self.rsi.apply_rsi_proposal(prop)
        raise ValueError(f"Unknown proposal tier: {prop.tier}")

    def reject_proposal(self, proposal_id: str) -> EvolutionProposalRecord:
        prop = self.storage.get_proposal(proposal_id)
        if prop is None:
            raise KeyError(f"Proposal not found: {proposal_id}")
        if prop.status != "pending":
            raise ValueError(f"Proposal {proposal_id} is {prop.status}, expected pending")
        updated = self.storage.resolve_proposal(proposal_id, status="rejected")
        assert updated is not None
        return updated

    def rollback_proposal(self, proposal_id: str) -> EvolutionProposalRecord:
        prop = self.storage.get_proposal(proposal_id)
        if prop is None:
            raise KeyError(f"Proposal not found: {proposal_id}")
        if prop.status != "approved":
            raise ValueError(f"Proposal {proposal_id} is {prop.status}, expected approved")
        if prop.tier == "L1":
            return self.l1.rollback_l1_proposal(proposal_id)
        if prop.tier == "L2":
            return self.l2.rollback_l2_proposal(proposal_id)
        if prop.tier == "L3":
            if prop.target_type == "lora_adapter":
                return self.harness_rl.rollback_lora_proposal(prop)
            return self.rsi.rollback_rsi_proposal(prop)
        raise ValueError(f"Unknown proposal tier: {prop.tier}")
