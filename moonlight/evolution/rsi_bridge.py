"""L3 Bridges: RSI-CLI (sandboxed under MOONLIGHT_HOME/evolution/rsi/) and Harness-RL (.venv-optiq)."""

from __future__ import annotations

import ast
import difflib
import json
import logging
import math
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from moonlight.config import MoonlightConfig, MoonlightPaths, load_config, redact_secrets
from moonlight.storage.db import EvolutionProposalRecord, Storage

logger = logging.getLogger(__name__)


class MemoryBudgetError(RuntimeError):
    """Raised when launching Harness-RL would violate the 32GB unified memory budget."""


_FALLBACK_BLOCKED_IMPORTS = frozenset(
    {"os", "subprocess", "sys", "socket", "shutil", "ctypes", "importlib", "pty", "multiprocessing"}
)
_FALLBACK_BLOCKED_CALLS = frozenset({"eval", "exec", "compile", "__import__", "open"})
_FALLBACK_DANGEROUS_ATTRS = frozenset(
    {
        "__subclasses__",
        "__globals__",
        "__builtins__",
        "__import__",
        "__loader__",
        "__spec__",
        "system",
        "popen",
        "remove",
        "unlink",
        "rmdir",
        "rmtree",
    }
)


def _parse_finite_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PermissionError(f"Invalid non-numeric metric {label}: {value!r}")
    num = float(value)
    if not math.isfinite(num):
        raise PermissionError(f"Non-finite metric {label}: {value!r}")
    return num


def fallback_ast_audit(code: str, entry_function: str = "solve") -> dict[str, Any]:
    """Pure-Python AST static safety check aligning with rsi_cli.safety.guardrails.SafetyGuard."""
    violations: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return {
            "passed": False,
            "violations": [f"SyntaxError at line {exc.lineno}: {exc.msg}"],
            "ast_complexity": 0,
        }

    has_entry = False
    complexity = 0
    for node in ast.walk(tree):
        if isinstance(
            node,
            (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.BoolOp, ast.IfExp, ast.comprehension),
        ):
            complexity += 1
        if isinstance(node, ast.FunctionDef) and node.name == entry_function:
            has_entry = True
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in _FALLBACK_BLOCKED_IMPORTS:
                    violations.append(f"Blocked import: '{alias.name}'")
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in _FALLBACK_BLOCKED_IMPORTS:
                violations.append(f"Blocked import from: '{node.module}'")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FALLBACK_BLOCKED_CALLS:
                violations.append(f"Blocked builtin call: '{node.func.id}()'")
            elif isinstance(node.func, ast.Attribute) and node.func.attr in _FALLBACK_DANGEROUS_ATTRS:
                violations.append(f"Blocked attribute call: '.{node.func.attr}()'")
        elif isinstance(node, ast.Attribute) and node.attr in _FALLBACK_DANGEROUS_ATTRS:
            violations.append(f"Blocked dunder/system attribute access: '.{node.attr}'")

    if not has_entry:
        violations.append(f"Missing required entry function: 'def {entry_function}(...)'")

    deduped = list(dict.fromkeys(violations))
    return {"passed": len(deduped) == 0, "violations": deduped, "ast_complexity": complexity}


class RSIBridge:
    """Isolated bridge to `/Users/chenxiang/Downloads/Git/deep-mind/rsi-cli`.

    All RSI project files, configs, and `.rsi_workspace` archives are strictly created
    under `MOONLIGHT_HOME/evolution/rsi/<project>/` — NEVER inside `RSI_CLI_ROOT`.
    """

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

    @property
    def rsi_root(self) -> Path:
        return self.config.rsi_cli_root.expanduser().resolve()

    @property
    def rsi_src(self) -> Path:
        return self.rsi_root / "src"

    @property
    def workspace_base(self) -> Path:
        return (self.paths.evolution_dir / "rsi").resolve()

    def project_dir(self, project: str) -> Path:
        safe_name = "".join(c if c.isalnum() or c in "-_." else "_" for c in project).strip("._") or "default"
        candidate = (self.workspace_base / safe_name).resolve()
        if not candidate.is_relative_to(self.workspace_base):
            raise PermissionError(f"RSI project escapes Moonlight evolution workspace: {project}")
        if self.rsi_root.exists() and candidate.is_relative_to(self.rsi_root):
            raise PermissionError(f"RSI workspace must never live inside RSI_CLI_ROOT: {candidate}")
        return candidate

    def is_available(self) -> bool:
        return (self.rsi_src / "rsi_cli").is_dir()

    def _run_rsi_cli(self, args: list[str], *, timeout_sec: float = 60.0) -> subprocess.CompletedProcess[str]:
        if not self.is_available():
            raise FileNotFoundError(f"rsi-cli source not found at {self.rsi_src}")
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{self.rsi_src}:{existing_pp}" if existing_pp else str(self.rsi_src)
        return subprocess.run(
            [sys.executable, "-m", "rsi_cli", *args],
            env=env,
            cwd=str(self.workspace_base),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )

    def audit_code(self, code: str, *, entry_function: str = "solve") -> dict[str, Any]:
        """Run AST safety audit using rsi_cli SafetyGuard when available, else built-in AST guard."""
        if self.is_available():
            src_str = str(self.rsi_src)
            added = False
            if src_str not in sys.path:
                sys.path.insert(0, src_str)
                added = True
            try:
                from rsi_cli.config import SafetyConfig  # type: ignore[import-not-found]
                from rsi_cli.safety.guardrails import SafetyGuard  # type: ignore[import-not-found]

                guard = SafetyGuard(SafetyConfig(), entry_function=entry_function)
                res = guard.audit_code(code)
                return {
                    "passed": bool(res.passed),
                    "violations": list(res.violations),
                    "ast_complexity": int(res.ast_complexity),
                    "code_lines": int(res.code_lines),
                    "engine": "rsi_cli.SafetyGuard",
                }
            except (ImportError, AttributeError, TypeError, ValueError) as exc:
                logger.debug("rsi_cli.SafetyGuard unavailable, falling back to AST audit: %s", exc)
            finally:
                if added and src_str in sys.path:
                    sys.path.remove(src_str)
        res_fb = fallback_ast_audit(code, entry_function=entry_function)
        res_fb["engine"] = "moonlight.fallback_ast_audit"
        return res_fb

    def init_project(
        self,
        project: str,
        *,
        provider: str = "mock",
    ) -> Path:
        """Initialize an isolated RSI project under MOONLIGHT_HOME/evolution/rsi/<project>/."""
        proj_dir = self.project_dir(project)
        proj_dir.mkdir(parents=True, exist_ok=True)
        cfg_path = proj_dir / "rsi.config.json"

        if self.is_available() and not cfg_path.is_file():
            self.workspace_base.mkdir(parents=True, exist_ok=True)
            proc = self._run_rsi_cli(["init", str(proj_dir), "--provider", provider])
            if proc.returncode != 0 and not cfg_path.is_file():
                raise RuntimeError(f"rsi init failed: {proc.stderr or proc.stdout}")

        if cfg_path.is_file():
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            raw.setdefault("safety", {})["require_human_approval"] = True
            cfg_path.write_text(json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")
        else:
            # Minimal isolated project files when rsi-cli is mocked/unavailable
            cfg = {
                "project_name": project,
                "target_file": "target_solver.py",
                "benchmark_file": "benchmark.py",
                "entry_function": "solve",
                "workspace_dir": ".rsi_workspace",
                "safety": {"require_human_approval": True},
                "llm": {"provider": provider},
            }
            cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
            (proj_dir / "target_solver.py").write_text(
                "def solve(problem: dict) -> int:\n    return 0\n",
                encoding="utf-8",
            )
            (proj_dir / "benchmark.py").write_text(
                "def get_benchmark_cases():\n    return []\n",
                encoding="utf-8",
            )
        return proj_dir

    def status(self, project: str | None = None) -> dict[str, Any]:
        """Inspect isolated RSI projects, Pareto frontier & lineage without touching RSI_CLI_ROOT."""
        projects: list[dict[str, Any]] = []
        if self.workspace_base.is_dir():
            targets = (
                [self.project_dir(project)]
                if project
                else sorted(p for p in self.workspace_base.iterdir() if p.is_dir())
            )
            for proj_dir in targets:
                if not proj_dir.is_dir():
                    continue
                archive_db = proj_dir / ".rsi_workspace" / "archive.db"
                proj_info: dict[str, Any] = {
                    "name": proj_dir.name,
                    "path": str(proj_dir),
                    "generations": 0,
                    "best_score": 0.0,
                    "pareto_count": 0,
                    "lineage": [],
                }
                if archive_db.is_file() and self.is_available():
                    proj_info.update(self._read_archive_stats(proj_dir))
                projects.append(proj_info)

        return {
            "available": self.is_available(),
            "rsi_cli_root": str(self.rsi_root),
            "workspace_base": str(self.workspace_base),
            "projects": projects,
        }

    def _read_archive_stats(self, proj_dir: Path) -> dict[str, Any]:
        src_str = str(self.rsi_src)
        added = False
        if src_str not in sys.path:
            sys.path.insert(0, src_str)
            added = True
        try:
            from rsi_cli.storage.archive import EvolutionaryArchive  # type: ignore[import-not-found]

            archive = EvolutionaryArchive(proj_dir / ".rsi_workspace" / "archive.db")
            genomes = archive.list_all()
            frontier = archive.get_pareto_frontier()
            incumbent = archive.get_incumbent()
            lineage_list: list[dict[str, Any]] = []
            if incumbent:
                for g in archive.get_lineage(incumbent.genome_id):
                    ev = g.eval_summary
                    lineage_list.append(
                        {
                            "genome_id": g.genome_id,
                            "generation": g.generation,
                            "strategy": g.strategy,
                            "promoted": g.promoted,
                            "val_score": ev.val_score if ev else 0.0,
                            "holdout_score": ev.holdout_score if ev else 0.0,
                            "mutation_summary": g.mutation_summary,
                        }
                    )
            return {
                "generations": max((g.generation for g in genomes), default=0),
                "best_score": incumbent.eval_summary.holdout_score
                if incumbent and incumbent.eval_summary
                else 0.0,
                "pareto_count": len(frontier),
                "lineage": lineage_list,
            }
        except (ImportError, sqlite3.Error, OSError, ValueError) as exc:
            logger.debug("Failed reading rsi-cli archive stats for %s: %s", proj_dir, exc)
            return {}
        finally:
            if added and src_str in sys.path:
                sys.path.remove(src_str)

    def lineage(self, project: str, *, genome_id: str | None = None) -> list[dict[str, Any]]:
        proj_dir = self.project_dir(project)
        if not (proj_dir / ".rsi_workspace" / "archive.db").is_file():
            return []
        stats = self._read_archive_stats(proj_dir)
        chain = stats.get("lineage", [])
        if genome_id:
            return [item for item in chain if item.get("genome_id") == genome_id]
        return chain

    def run(
        self,
        project: str = "default",
        *,
        generations: int = 2,
        candidates: int = 2,
        provider: str = "mock",
        runner_fn: Callable[[Path], dict[str, Any]] | None = None,
    ) -> EvolutionProposalRecord:
        """Run isolated RSI evolution with HITL + holdout + AST gates -> L3 pending proposal."""
        proj_dir = self.init_project(project, provider=provider)
        target_file = proj_dir / "target_solver.py"
        before_code = target_file.read_text(encoding="utf-8") if target_file.is_file() else ""

        if runner_fn is not None:
            result = runner_fn(proj_dir)
        elif self.is_available():
            result = self._run_orchestrator_sandbox(
                proj_dir, generations=generations, candidates=candidates, provider=provider
            )
        else:
            raise FileNotFoundError(f"rsi-cli not found at {self.rsi_src} and no runner_fn supplied")

        candidate_code = str(result.get("candidate_code") or before_code)
        entry_fn = str(result.get("entry_function") or "solve")
        audit = self.audit_code(candidate_code, entry_function=entry_fn)

        metrics_before = dict(
            result.get("metrics_before")
            or {"holdout_score": float(result.get("initial_holdout", 0.0)), "val_score": 0.0}
        )
        metrics_after = dict(
            result.get("metrics_after")
            or {
                "holdout_score": float(result.get("best_holdout", 0.0)),
                "val_score": float(result.get("best_val", result.get("best_holdout", 0.0))),
                "train_score": float(result.get("best_train", result.get("best_holdout", 0.0))),
                "ast_passed": audit["passed"],
                "ast_violations": audit["violations"],
                "holdout_passed": float(result.get("best_holdout", 0.0))
                >= float(metrics_before.get("holdout_score", 0.0)),
                "require_human_approval": True,
            }
        )

        diff_text = "".join(
            difflib.unified_diff(
                before_code.splitlines(keepends=True),
                candidate_code.splitlines(keepends=True),
                fromfile=f"a/{project}/target_solver.py",
                tofile=f"b/{project}/target_solver.py",
            )
        )
        secrets = self.config.get_secret_values(paths=self.paths)
        diff_text = redact_secrets(diff_text, secrets)

        prop = self.storage.create_proposal(
            tier="L3",
            target_type="rsi_code",
            target_path=str(target_file),
            summary=f"[L3 RSI {project}] holdout {metrics_before.get('holdout_score', 0):.3f} -> {metrics_after.get('holdout_score', 0):.3f}",
            diff_text=diff_text,
            metrics_before=metrics_before,
            metrics_after=metrics_after,
        )

        staging_dir = self.paths.evolution_dir / "staging" / prop.id
        staging_dir.mkdir(parents=True, exist_ok=True)
        (staging_dir / "candidate.py").write_text(candidate_code, encoding="utf-8")
        return prop

    def _run_orchestrator_sandbox(
        self,
        proj_dir: Path,
        *,
        generations: int,
        candidates: int,
        provider: str,
    ) -> dict[str, Any]:
        """Run rsi-cli's RSIOrchestrator in-process with HITL intercept blocking auto-overwrite."""
        src_str = str(self.rsi_src)
        added = False
        if src_str not in sys.path:
            sys.path.insert(0, src_str)
            added = True
        try:
            from rsi_cli.config import RSIConfig  # type: ignore[import-not-found]
            from rsi_cli.engine.orchestrator import RSIOrchestrator  # type: ignore[import-not-found]

            cfg = RSIConfig.load(proj_dir / "rsi.config.json")
            cfg.budget.max_generations = generations
            cfg.budget.candidates_per_generation = candidates
            cfg.llm.provider = provider
            cfg.safety.require_human_approval = True

            # Capture proposed promotions without mutating target_solver.py directly
            captured: list[tuple[str, str]] = []

            def hitl_capture(genome_id: str, summary: str, diff_preview: str) -> bool:
                captured.append((genome_id, summary))
                return False  # Block auto-promotion; Moonlight creates L3 proposal instead

            orch = RSIOrchestrator(
                project_dir=proj_dir,
                config=cfg,
                approval_hook=hitl_capture,
                logger=lambda _msg: None,
            )
            report = orch.run()
            best_genome = orch.archive.get(report.best_genome_id)
            if not best_genome:
                # Pick highest holdout passing safety from archive
                all_g = [
                    g for g in orch.archive.list_all()
                    if g.eval_summary and g.eval_summary.safety_passed
                ]
                best_genome = max(
                    all_g,
                    key=lambda g: g.eval_summary.holdout_score if g.eval_summary else -1.0,
                    default=None,
                )
            ev = best_genome.eval_summary if best_genome else None
            return {
                "candidate_code": best_genome.code if best_genome else (proj_dir / "target_solver.py").read_text(encoding="utf-8"),
                "entry_function": cfg.entry_function,
                "initial_holdout": report.initial_holdout,
                "best_holdout": ev.holdout_score if ev else report.best_holdout,
                "best_val": ev.val_score if ev else 0.0,
                "best_train": ev.train_score if ev else 0.0,
                "captured_hitl": captured,
            }
        finally:
            if added and src_str in sys.path:
                sys.path.remove(src_str)

    def apply_rsi_proposal(self, proposal: EvolutionProposalRecord) -> EvolutionProposalRecord:
        """Verify AST safety & holdout gate, snapshot target_solver.py, apply candidate, mark approved."""
        staging_file = self.paths.evolution_dir / "staging" / proposal.id / "candidate.py"
        if not staging_file.is_file():
            raise FileNotFoundError(f"Staged RSI candidate missing for {proposal.id}")
        candidate_code = staging_file.read_text(encoding="utf-8")

        if proposal.metrics_after.get("ast_passed") is False:
            raise PermissionError("L3 AST safety gate blocked approval: metrics_after.ast_passed is False")
        if proposal.metrics_after.get("holdout_passed") is False:
            raise PermissionError(
                "L3 holdout gate blocked approval: metrics_after.holdout_passed is False"
            )

        audit = self.audit_code(candidate_code)
        if not audit["passed"]:
            raise PermissionError(f"L3 AST safety gate blocked approval: {audit['violations']}")

        holdout_before = _parse_finite_float(
            proposal.metrics_before.get("holdout_score", 0.0), "metrics_before.holdout_score"
        )
        holdout_after = _parse_finite_float(
            proposal.metrics_after.get("holdout_score", 0.0), "metrics_after.holdout_score"
        )
        if holdout_after < holdout_before:
            raise PermissionError(
                f"L3 holdout gate blocked approval: {holdout_after:.4f} < baseline {holdout_before:.4f}"
            )

        target_path = Path(proposal.target_path).resolve()
        if not target_path.is_relative_to(self.workspace_base):
            raise PermissionError(f"L3 RSI write outside isolated workspace blocked: {target_path}")

        snap_dir = self.paths.evolution_dir / "snapshots" / proposal.id
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_meta = {
            "proposal_id": proposal.id,
            "tier": "L3",
            "target_type": "rsi_code",
            "target_path": str(target_path),
            "existed": target_path.is_file(),
            "previous_content": target_path.read_text(encoding="utf-8") if target_path.is_file() else None,
        }
        snap_file = snap_dir / "snapshot.json"
        snap_file.write_text(json.dumps(snap_meta, ensure_ascii=False, indent=2), encoding="utf-8")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(candidate_code, encoding="utf-8")
        updated = self.storage.resolve_proposal(
            proposal.id, status="approved", snapshot_path=str(snap_file)
        )
        assert updated is not None
        return updated

    def rollback_rsi_proposal(self, proposal: EvolutionProposalRecord) -> EvolutionProposalRecord:
        if not proposal.snapshot_path or not Path(proposal.snapshot_path).is_file():
            raise FileNotFoundError(f"Snapshot missing for proposal {proposal.id}")
        snap = json.loads(Path(proposal.snapshot_path).read_text(encoding="utf-8"))
        target_path = Path(snap["target_path"])
        if snap.get("existed"):
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(snap.get("previous_content") or "", encoding="utf-8")
        elif target_path.exists():
            target_path.unlink()
        updated = self.storage.resolve_proposal(proposal.id, status="rolled_back")
        assert updated is not None
        return updated


class HarnessRLBridge:
    """Bridge to `RESEARCH_CLI_ROOT/harness_rl` running under `.venv-optiq` with 32GB memory guard."""

    def __init__(
        self,
        storage: Storage,
        *,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
        memory_checker: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.storage = storage
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self._memory_checker = memory_checker

    @property
    def harness_dir(self) -> Path:
        return (self.config.research_cli_root / "harness_rl").resolve()

    @property
    def optiq_python(self) -> Path:
        return (self.config.research_cli_root / ".venv-optiq" / "bin" / "python").resolve()

    @property
    def output_base(self) -> Path:
        return (self.paths.evolution_dir / "harness_rl").resolve()

    @property
    def lora_binding_path(self) -> Path:
        return (self.paths.evolution_dir / "lora_binding.json").resolve()

    def is_available(self) -> bool:
        return self.harness_dir.is_dir() and self.optiq_python.is_file()

    def check_memory_budget(self, *, required_gb: float = 7.0) -> None:
        """Ensure heavy models (`qwen35-9b`, `mflux-image`) are not concurrently loaded."""
        if self._memory_checker is None:
            return
        state = self._memory_checker()
        active_services = set(state.get("active_services") or [])
        heavy_conflicts = active_services & {"qwen35-9b", "mflux-image"}
        if heavy_conflicts:
            raise MemoryBudgetError(
                f"Cannot run Harness-RL while heavy service(s) {sorted(heavy_conflicts)} are active; unload them first."
            )
        active_gb = float(state.get("active_local_models_gb", 0.0))
        budget_gb = float(
            state.get("local_models_budget_gb", self.config.memory_budget.local_models_memory_budget_gb)
        )
        if active_gb + required_gb > budget_gb:
            raise MemoryBudgetError(
                f"Harness-RL needs ~{required_gb:.1f}GB, but {active_gb:.1f}GB/{budget_gb:.1f}GB local budget is already used."
            )

    def _run_harness_cmd(self, args: list[str], *, timeout_sec: float = 30.0) -> subprocess.CompletedProcess[str]:
        if not self.is_available():
            raise FileNotFoundError(
                f"harness_rl or .venv-optiq missing ({self.harness_dir}, {self.optiq_python})"
            )
        return subprocess.run(
            [str(self.optiq_python), "-m", "harness_rl", *args],
            cwd=str(self.config.research_cli_root),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )

    def inspect_tasks(self) -> dict[str, Any]:
        proc = self._run_harness_cmd(["inspect-tasks"])
        return {"ok": proc.returncode == 0, "output": proc.stdout, "error": proc.stderr}

    def verify_demo(self) -> dict[str, Any]:
        proc = self._run_harness_cmd(["verify-demo"])
        return {"ok": proc.returncode == 0, "output": proc.stdout, "error": proc.stderr}

    def get_status(self, project: str = "default") -> dict[str, Any]:
        run_dir = self.output_base / project
        metrics: list[dict[str, Any]] = []
        metrics_file = run_dir / "metrics.jsonl"
        if metrics_file.is_file():
            for line in metrics_file.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip():
                    try:
                        metrics.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        state_data: dict[str, Any] = {}
        state_file = run_dir / "harness_state.json"
        if state_file.is_file():
            try:
                state_data = json.loads(state_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
        binding: dict[str, Any] = {}
        if self.lora_binding_path.is_file():
            try:
                binding = json.loads(self.lora_binding_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass

        return {
            "available": self.is_available(),
            "status": "trained" if metrics else "idle",
            "checkpoint": "Qwen3.5-4B-OptiQ-4bit",
            "metrics": metrics,
            "state": state_data,
            "active_binding": binding,
        }

    def run_train(
        self,
        project: str = "default",
        *,
        steps: int = 5,
        batch_size: int = 2,
        group_size: int = 4,
        runner_fn: Callable[[Path], dict[str, Any]] | None = None,
    ) -> EvolutionProposalRecord:
        """Execute Harness-RL GRPO training (with 32GB memory check) -> L3 LoRA binding proposal."""
        self.check_memory_budget(required_gb=7.0)
        run_dir = self.output_base / project
        run_dir.mkdir(parents=True, exist_ok=True)
        adapter_dir = run_dir / "adapters" / "final"

        if runner_fn is not None:
            result = runner_fn(run_dir)
            adapter_dir = Path(result.get("adapter_path") or adapter_dir)
            metrics_after = dict(result.get("metrics_after") or {"reward": 0.85, "steps": steps})
            metrics_before = dict(result.get("metrics_before") or {"reward": 0.50, "steps": 0})
        else:
            proc = self._run_harness_cmd(
                [
                    "train",
                    "--steps",
                    str(steps),
                    "--batch-size",
                    str(batch_size),
                    "--group-size",
                    str(group_size),
                    "--output-dir",
                    str(run_dir),
                ],
                timeout_sec=1800.0,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"harness_rl train failed: {proc.stderr or proc.stdout}")
            status_data = self.get_status(project)
            metrics_list = status_data.get("metrics", [])
            last_m = metrics_list[-1] if metrics_list else {}
            first_m = metrics_list[0] if metrics_list else {}
            metrics_before = {"reward": float(first_m.get("reward", 0.0)), "steps": 0}
            metrics_after = {"reward": float(last_m.get("reward", 0.0)), "steps": steps}

        prev_binding = {}
        if self.lora_binding_path.is_file():
            try:
                prev_binding = json.loads(self.lora_binding_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
        new_binding = {
            "service_id": "qwen35-4b",
            "adapter_path": str(adapter_dir),
            "project": project,
        }
        diff_text = "".join(
            difflib.unified_diff(
                json.dumps(prev_binding, indent=2).splitlines(keepends=True),
                json.dumps(new_binding, indent=2).splitlines(keepends=True),
                fromfile="a/lora_binding.json",
                tofile="b/lora_binding.json",
            )
        )

        prop = self.storage.create_proposal(
            tier="L3",
            target_type="lora_adapter",
            target_path=str(adapter_dir),
            summary=f"[L3 Harness-RL {project}] bind LoRA adapter to qwen35-4b",
            diff_text=diff_text,
            metrics_before=metrics_before,
            metrics_after={**metrics_after, "binding": new_binding},
        )
        return prop

    def apply_lora_proposal(self, proposal: EvolutionProposalRecord) -> EvolutionProposalRecord:
        if proposal.metrics_after.get("passed") is False or proposal.metrics_after.get("eval_passed") is False:
            raise PermissionError("L3 Harness-RL evaluation gate blocked approval")

        reward_before = _parse_finite_float(
            proposal.metrics_before.get("reward", 0.0), "metrics_before.reward"
        )
        reward_after = _parse_finite_float(
            proposal.metrics_after.get("reward", 0.0), "metrics_after.reward"
        )
        if reward_after < reward_before:
            raise PermissionError(
                f"L3 reward gate blocked approval: {reward_after:.4f} < baseline {reward_before:.4f}"
            )

        binding = dict(proposal.metrics_after.get("binding") or {})
        if not binding:
            binding = {"service_id": "qwen35-4b", "adapter_path": proposal.target_path}

        raw_adapter_path = str(binding.get("adapter_path") or proposal.target_path)
        adapter_path = Path(raw_adapter_path).expanduser().resolve()
        target_path = Path(proposal.target_path).expanduser().resolve()
        harness_base = self.output_base.resolve()
        if (
            adapter_path == harness_base
            or not adapter_path.is_relative_to(harness_base)
            or target_path == harness_base
            or not target_path.is_relative_to(harness_base)
        ):
            raise PermissionError(
                f"L3 LoRA adapter path must resolve inside {harness_base}: {adapter_path}"
            )
        binding["adapter_path"] = str(adapter_path)

        snap_dir = self.paths.evolution_dir / "snapshots" / proposal.id
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_meta = {
            "proposal_id": proposal.id,
            "tier": "L3",
            "target_type": "lora_adapter",
            "binding_path": str(self.lora_binding_path),
            "existed": self.lora_binding_path.is_file(),
            "previous_content": (
                self.lora_binding_path.read_text(encoding="utf-8")
                if self.lora_binding_path.is_file()
                else None
            ),
        }
        snap_file = snap_dir / "snapshot.json"
        snap_file.write_text(json.dumps(snap_meta, ensure_ascii=False, indent=2), encoding="utf-8")

        self.lora_binding_path.parent.mkdir(parents=True, exist_ok=True)
        self.lora_binding_path.write_text(
            json.dumps(binding, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        updated = self.storage.resolve_proposal(
            proposal.id, status="approved", snapshot_path=str(snap_file)
        )
        assert updated is not None
        return updated

    def rollback_lora_proposal(self, proposal: EvolutionProposalRecord) -> EvolutionProposalRecord:
        if not proposal.snapshot_path or not Path(proposal.snapshot_path).is_file():
            raise FileNotFoundError(f"Snapshot missing for proposal {proposal.id}")
        snap = json.loads(Path(proposal.snapshot_path).read_text(encoding="utf-8"))
        b_path = Path(snap["binding_path"])
        if snap.get("existed"):
            b_path.parent.mkdir(parents=True, exist_ok=True)
            b_path.write_text(snap.get("previous_content") or "", encoding="utf-8")
        elif b_path.exists():
            b_path.unlink()
        updated = self.storage.resolve_proposal(proposal.id, status="rolled_back")
        assert updated is not None
        return updated
