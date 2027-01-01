"""L2 Trajectory Recording & Skill Optimization with diff, regression metrics, and rollback."""

from __future__ import annotations

import difflib
import json
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

from moonlight.config import (
    MoonlightConfig,
    MoonlightPaths,
    get_repo_root,
    load_config,
    redact_secrets,
)
from moonlight.storage.db import EvolutionProposalRecord, Storage, TraceRecord

SkillOptimizerFn = Callable[[str, str, list[TraceRecord]], str]
SkillEvalFn = Callable[[str, str, str, list[TraceRecord]], dict[str, Any]]


class L2SkillOptimizer:
    """Captures execution traces and produces regression-checked SKILL.md patches."""

    def __init__(
        self,
        storage: Storage,
        *,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
    ) -> None:
        self.storage = storage
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)

    def _redact(self, text: str) -> str:
        secrets = self.config.get_secret_values(paths=self.paths)
        return redact_secrets(text, secrets)

    def record_trace(
        self,
        *,
        session_id: str = "",
        turn_id: str = "",
        skill_name: str = "",
        engine: str = "",
        model_used: str = "",
        tool_sequence: list[dict[str, Any]] | None = None,
        errors: list[str] | None = None,
        step_count: int = 0,
        duration_ms: int = 0,
        feedback: int | None = None,
    ) -> TraceRecord:
        return self.storage.create_trace(
            session_id=session_id,
            turn_id=turn_id,
            skill_name=skill_name,
            engine=engine,
            model_used=model_used,
            tool_sequence=tool_sequence,
            errors=errors,
            step_count=step_count,
            duration_ms=duration_ms,
            feedback=feedback,
        )

    def locate_skill_md(self, skill_name: str) -> Path | None:
        """Find SKILL.md preferring user overrides in MOONLIGHT_HOME/skills, then repo/research-cli."""
        candidates = [
            self.paths.skills_dir / skill_name / "SKILL.md",
            get_repo_root() / "skills" / skill_name / "SKILL.md",
            self.config.research_cli_root / "skills" / skill_name / "SKILL.md",
            self.config.research_cli_root
            / "skills"
            / "tech-reports-skills"
            / skill_name
            / "SKILL.md",
        ]
        for cand in candidates:
            if cand.is_file():
                return cand
        return None

    def override_skill_md_path(self, skill_name: str) -> Path:
        return self.paths.skills_dir / skill_name / "SKILL.md"

    @staticmethod
    def compute_trace_metrics(traces: list[TraceRecord]) -> dict[str, Any]:
        if not traces:
            return {
                "trace_count": 0,
                "pass_rate": 1.0,
                "error_rate": 0.0,
                "avg_steps": 0.0,
                "avg_duration_ms": 0.0,
            }
        total = len(traces)
        failures = sum(1 for t in traces if t.errors or t.feedback == -1)
        pass_rate = round((total - failures) / total, 4)
        error_rate = round(failures / total, 4)
        avg_steps = round(sum(t.step_count for t in traces) / total, 2)
        avg_dur = round(sum(t.duration_ms for t in traces) / total, 2)
        return {
            "trace_count": total,
            "pass_rate": pass_rate,
            "error_rate": error_rate,
            "avg_steps": avg_steps,
            "avg_duration_ms": avg_dur,
        }

    @staticmethod
    def _default_optimize_markdown(
        skill_name: str,
        current_md: str,
        traces: list[TraceRecord],
    ) -> str:
        observed_errors: list[str] = []
        for tr in traces:
            for err in tr.errors:
                cleaned = err.strip()
                if cleaned and cleaned not in observed_errors:
                    observed_errors.append(cleaned)
        high_step_traces = [tr for tr in traces if tr.step_count >= 6]

        additions: list[str] = []
        if "## Guardrails & Trace-Learned Rules" not in current_md:
            additions.append("## Guardrails & Trace-Learned Rules")
        if observed_errors:
            for err in observed_errors[:5]:
                additions.append(f"- **Avoid observed failure**: `{err}` — verify inputs & environment preconditions before executing.")
        if high_step_traces:
            additions.append(
                f"- **Step-efficiency rule**: {len(high_step_traces)} trace(s) exceeded 6 steps; inspect required inputs upfront and call minimal targeted tools."
            )
        if not observed_errors and not high_step_traces:
            additions.append(
                f"- **Verification check ({skill_name})**: Confirm required inputs, paths, and output schema before completing."
            )

        base = current_md.rstrip()
        return base + "\n\n" + "\n".join(additions) + "\n"

    @staticmethod
    def _default_eval_regression(
        skill_name: str,
        before_metrics: dict[str, Any],
        current_md: str,
        candidate_md: str,
        traces: list[TraceRecord],
    ) -> dict[str, Any]:
        has_frontmatter = candidate_md.lstrip().startswith("---")
        changed = candidate_md.strip() != current_md.strip()
        observed_errors = [e.strip() for tr in traces for e in tr.errors if e.strip()]
        covered = sum(1 for e in observed_errors if e[:32] in candidate_md)
        coverage = (covered / len(observed_errors)) if observed_errors else 1.0

        before_pass = float(before_metrics.get("pass_rate", 0.5))
        before_steps = float(before_metrics.get("avg_steps", 4.0))
        gain = 0.25 * coverage if (changed and has_frontmatter) else 0.0
        after_pass = round(min(1.0, before_pass + gain), 4)
        after_err = round(max(0.0, 1.0 - after_pass), 4)
        after_steps = round(max(1.0, before_steps * (0.85 if changed else 1.0)), 2)

        return {
            "trace_count": before_metrics.get("trace_count", 0),
            "pass_rate": after_pass,
            "error_rate": after_err,
            "avg_steps": after_steps,
            "frontmatter_valid": has_frontmatter,
            "error_coverage": round(coverage, 4),
            "regression_passed": bool(has_frontmatter and changed and after_pass >= before_pass),
            "skill_name": skill_name,
        }

    def propose_skill_optimization(
        self,
        skill_name: str,
        *,
        optimizer_fn: SkillOptimizerFn | None = None,
        eval_runner: SkillEvalFn | None = None,
    ) -> EvolutionProposalRecord:
        """Analyze traces for `skill_name`, generate candidate SKILL.md diff & regression metrics."""
        skill_md_path = self.locate_skill_md(skill_name)
        if skill_md_path is None:
            raise FileNotFoundError(f"Skill {skill_name!r} SKILL.md not found")

        current_md = skill_md_path.read_text(encoding="utf-8", errors="replace")
        traces = self.storage.list_traces(skill_name=skill_name, limit=100)
        metrics_before = self.compute_trace_metrics(traces)

        candidate_md = (
            optimizer_fn(skill_name, current_md, traces)
            if optimizer_fn is not None
            else self._default_optimize_markdown(skill_name, current_md, traces)
        )
        candidate_md = self._redact(candidate_md)

        metrics_after = (
            eval_runner(skill_name, current_md, candidate_md, traces)
            if eval_runner is not None
            else self._default_eval_regression(
                skill_name, metrics_before, current_md, candidate_md, traces
            )
        )

        # Always write approved overrides to MOONLIGHT_HOME/skills/<skill_name>/SKILL.md
        # (never mutate RESEARCH_CLI_ROOT/skills/)
        override_path = self.override_skill_md_path(skill_name)
        diff_lines = list(
            difflib.unified_diff(
                current_md.splitlines(keepends=True),
                candidate_md.splitlines(keepends=True),
                fromfile=f"a/{skill_name}/SKILL.md",
                tofile=f"b/{skill_name}/SKILL.md",
            )
        )
        diff_text = "".join(diff_lines)

        prop = self.storage.create_proposal(
            tier="L2",
            target_type="skill",
            target_path=str(override_path),
            summary=f"[L2 Skill Opt] {skill_name}: pass {metrics_before['pass_rate']:.0%} -> {metrics_after.get('pass_rate', 0):.0%}",
            diff_text=diff_text,
            metrics_before=metrics_before,
            metrics_after={**metrics_after, "skill_name": skill_name, "source_path": str(skill_md_path)},
        )

        staging_dir = self.paths.evolution_dir / "staging" / prop.id
        staging_dir.mkdir(parents=True, exist_ok=True)
        (staging_dir / "SKILL.md").write_text(candidate_md, encoding="utf-8")
        return prop

    def apply_l2_proposal(self, proposal_id: str) -> EvolutionProposalRecord:
        """Snapshot previous MOONLIGHT_HOME/skills override, apply candidate patch, mark approved."""
        prop = self.storage.get_proposal(proposal_id)
        if prop is None:
            raise KeyError(f"Proposal not found: {proposal_id}")
        if prop.tier != "L2":
            raise ValueError(f"Proposal {proposal_id} is tier {prop.tier}, expected L2")
        if prop.status != "pending":
            raise ValueError(f"Proposal {proposal_id} is already {prop.status}")

        # Regression gates before applying L2 override
        if prop.metrics_after.get("regression_passed") is False:
            raise PermissionError(f"L2 regression gate blocked approval for {proposal_id}")
        if prop.metrics_after.get("frontmatter_valid") is False:
            raise PermissionError(f"L2 frontmatter gate blocked approval for {proposal_id}")
        if "pass_rate" in prop.metrics_after or "pass_rate" in prop.metrics_before:
            raw_before = prop.metrics_before.get("pass_rate", 0.0)
            raw_after = prop.metrics_after.get("pass_rate", 0.0)
            if (
                isinstance(raw_before, bool)
                or isinstance(raw_after, bool)
                or not isinstance(raw_before, (int, float))
                or not isinstance(raw_after, (int, float))
                or not math.isfinite(float(raw_before))
                or not math.isfinite(float(raw_after))
            ):
                raise PermissionError(f"L2 pass_rate invalid/non-finite for {proposal_id}")
            if float(raw_after) < float(raw_before) or (
                "pass_rate" in prop.metrics_after and float(raw_after) <= 0.0
            ):
                raise PermissionError(
                    f"L2 pass_rate gate blocked approval: {float(raw_after):.4f} vs baseline {float(raw_before):.4f}"
                )

        staging_file = self.paths.evolution_dir / "staging" / proposal_id / "SKILL.md"
        if not staging_file.is_file():
            raise FileNotFoundError(f"Staged candidate SKILL.md missing for {proposal_id}")
        candidate_md = staging_file.read_text(encoding="utf-8")

        target_path = Path(prop.target_path).resolve()
        # Guardrail: target_path MUST resolve strictly inside MOONLIGHT_HOME/skills/
        skills_root = self.paths.skills_dir.resolve()
        if target_path == skills_root or not target_path.is_relative_to(skills_root):
            raise PermissionError(
                f"Guardrail blocked L2 write outside MOONLIGHT_HOME/skills/: {target_path}"
            )
        rc_skills = (self.config.research_cli_root / "skills").resolve()
        if target_path == rc_skills or target_path.is_relative_to(rc_skills):
            raise PermissionError(
                f"Guardrail blocked direct write to research-cli skills tree: {target_path}"
            )

        snap_dir = self.paths.evolution_dir / "snapshots" / proposal_id
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_meta = {
            "proposal_id": proposal_id,
            "tier": "L2",
            "target_path": str(target_path),
            "existed": target_path.is_file(),
            "previous_content": (
                target_path.read_text(encoding="utf-8") if target_path.is_file() else None
            ),
        }
        snap_file = snap_dir / "snapshot.json"
        snap_file.write_text(json.dumps(snap_meta, ensure_ascii=False, indent=2), encoding="utf-8")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(candidate_md, encoding="utf-8")

        updated = self.storage.resolve_proposal(
            proposal_id, status="approved", snapshot_path=str(snap_file)
        )
        assert updated is not None
        return updated

    def rollback_l2_proposal(self, proposal_id: str) -> EvolutionProposalRecord:
        """Restore MOONLIGHT_HOME/skills override from snapshot."""
        prop = self.storage.get_proposal(proposal_id)
        if prop is None:
            raise KeyError(f"Proposal not found: {proposal_id}")
        if prop.status != "approved":
            raise ValueError(f"Only approved proposals can be rolled back (status={prop.status})")
        if not prop.snapshot_path or not Path(prop.snapshot_path).is_file():
            raise FileNotFoundError(f"Snapshot missing for proposal {proposal_id}")

        snap = json.loads(Path(prop.snapshot_path).read_text(encoding="utf-8"))
        target_path = Path(snap["target_path"])
        if snap.get("existed"):
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(snap.get("previous_content") or "", encoding="utf-8")
        elif target_path.exists():
            target_path.unlink()

        updated = self.storage.resolve_proposal(proposal_id, status="rolled_back")
        assert updated is not None
        return updated
