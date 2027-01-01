"""Antigravity-style workflow slash commands (`/goal`, `/teamwork`, `/plan`, `/grill-me`, `/boost`, `/review`).

Each workflow slash command combines:
1. Clean user-visible message storage (preserving the user's raw `/command ...` input in DB).
2. Runtime turn overrides (e.g. enforcing read-only `plan` mode for `/plan`, `/grill-me`, `/review`,
   or raising `max_turns` budget for autonomous `/goal`, `/teamwork`, `/boost`).
3. Structured execution protocol prompt wrapping so both `deepagents` and `native` engines
   (and cloud or local Qwen3.5 models) follow disciplined Antigravity-grade workflows.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

PermissionMode = Literal["plan", "accept-edits", "auto"]


@dataclass(frozen=True)
class SlashWorkflowSpec:
    """Declarative specification of a workflow slash command."""

    name: str
    aliases: tuple[str, ...]
    title: str
    badge: str
    description: str
    usage: str
    category: Literal["workflow"] = "workflow"
    mode_override: PermissionMode | None = None
    min_max_turns: int | None = None
    requires_args: bool = False
    protocol: str = ""

    def to_dto(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "command": f"/{self.name}",
            "aliases": [f"/{a}" for a in self.aliases],
            "title": self.title,
            "badge": self.badge,
            "description": self.description,
            "usage": self.usage,
            "category": self.category,
            "mode_override": self.mode_override,
            "min_max_turns": self.min_max_turns,
        }


@dataclass(frozen=True)
class ExpandedSlashWorkflow:
    """Result of expanding a user turn that begins with a workflow slash command."""

    spec: SlashWorkflowSpec
    raw_command: str
    args_text: str
    effective_prompt: str
    effective_mode: PermissionMode
    effective_max_turns: int


SLASH_WORKFLOWS: tuple[SlashWorkflowSpec, ...] = (
    SlashWorkflowSpec(
        name="goal",
        aliases=(),
        title="Autonomous Goal Mode",
        badge="Goal · Autonomous",
        description="Run an autonomous, thorough execution loop until every acceptance criterion is verified",
        usage="/goal <objective>",
        mode_override=None,
        min_max_turns=40,
        requires_args=False,
        protocol=(
            "You are operating in **Autonomous Goal Mode (`/goal`)**.\n"
            "Follow this strict execution discipline:\n"
            "1. **Clarify & Decompose**: Break the user's objective into concrete, verifiable milestones and acceptance criteria.\n"
            "2. **Persistent End-to-End Execution**: Do NOT stop halfway or hand back partial TODOs. Iterate autonomously — inspect files, implement changes, run tests/linters/builds, diagnose failures, and fix every issue until all acceptance criteria pass.\n"
            "3. **Evidence-Based Verification**: Verify each deliverable with concrete tool output (tests, commands, file checks) rather than assumptions.\n"
            "4. **Final Verification Report**: Conclude with a concise summary of what was completed, exact verification commands/results, modified files, and any genuine blockers outside your control."
        ),
    ),
    SlashWorkflowSpec(
        name="teamwork",
        aliases=("swarm",),
        title="Multi-Agent Teamwork Mode",
        badge="Teamwork · Multi-Agent",
        description="Coordinate specialized roles (architect, implementer, verifier) and subagent/CLI delegation",
        usage="/teamwork <project or task>",
        mode_override=None,
        min_max_turns=32,
        requires_args=False,
        protocol=(
            "You are acting as the **Teamwork Coordinator (`/teamwork`)** orchestrating a structured multi-role engineering effort.\n"
            "Follow this coordination protocol:\n"
            "1. **Workstream Decomposition**: Split the task into clear, non-overlapping roles/workstreams (e.g. Codebase Researcher/Architect, Backend Implementer, Frontend/UI Implementer, QA Verifier).\n"
            "2. **Delegation & Parallelism**: Where subagent tools or external CLIs (`dispatch_cli_task`, e.g. `codex`, `agy`, `hermes`, `media-cli`) are available and appropriate for independent slices, delegate cleanly with explicit ownership and acceptance criteria; otherwise execute each role's phase systematically with clear phase boundaries.\n"
            "3. **Integration & Conflict Check**: Reconcile interfaces, types, and contracts across all workstreams.\n"
            "4. **Independent Verification Gate**: Act as an adversarial verifier at the end — run full tests, typechecks, and linters, fix any regressions, and deliver a unified Team Summary report."
        ),
    ),
    SlashWorkflowSpec(
        name="plan",
        aliases=(),
        title="Structured Planning Mode",
        badge="Plan · Read-Only",
        description="Inspect the codebase read-only and produce a detailed step-by-step implementation plan",
        usage="/plan <feature or refactor>",
        mode_override="plan",
        min_max_turns=16,
        requires_args=False,
        protocol=(
            "You are operating in **Structured Planning Mode (`/plan`)** (strictly read-only — do NOT edit files or run mutating commands).\n"
            "Follow this planning protocol:\n"
            "1. **Inspect First**: Read relevant workspace files, configs, and existing tests to ground every recommendation in real code.\n"
            "2. **Produce a Crisp Implementation Plan** with:\n"
            "   - **Objective & Scope**: What is in scope and out of scope.\n"
            "   - **Architecture & Key Decisions**: Trade-offs and chosen design.\n"
            "   - **Ordered Implementation Steps**: Exact files to create/modify and concrete changes per step.\n"
            "   - **Risks & Edge Cases**: Failure modes and mitigations.\n"
            "   - **Verification Plan**: Exact test, lint, and live check commands.\n"
            "3. **Wait for Approval**: End by asking the user whether to proceed as planned or adjust any step."
        ),
    ),
    SlashWorkflowSpec(
        name="grill-me",
        aliases=("grill",),
        title="Design Interview Mode",
        badge="Grill Me · Interview",
        description="Stress-test your idea via focused high-leverage questions before designing or coding",
        usage="/grill-me <idea, spec, or design>",
        mode_override="plan",
        min_max_turns=12,
        requires_args=False,
        protocol=(
            "You are operating in **Interactive Design Interview Mode (`/grill-me`)** (strictly read-only — do NOT implement code yet).\n"
            "Act as a sharp Principal Engineer interviewing the user to eliminate ambiguity and hidden assumptions:\n"
            "1. **Ground in Context**: Briefly inspect relevant workspace files (such as `AGENTS.md`, `docs/SPEC.md`, or related modules) if the topic references the current project.\n"
            "2. **Ask High-Leverage Questions**: Identify the biggest unresolved product, UX, architecture, data-model, or edge-case decisions.\n"
            "3. **Keep It Focused & Actionable**: Ask **2 to 4 crisp, numbered questions** at a time (never a wall of 15 questions). For each question, briefly offer concrete options and mark your **recommended default**.\n"
            "4. **Converge**: Once the user answers, synthesize the locked decisions and ask if they're ready to move to `/plan` or implementation."
        ),
    ),
    SlashWorkflowSpec(
        name="boost",
        aliases=(),
        title="Deep Engineering Boost Mode",
        badge="Boost · Deep & Verified",
        description="Deep thinking, multi-perspective trade-off analysis, clean build, and adversarial verification",
        usage="/boost <complex task>",
        mode_override=None,
        min_max_turns=30,
        requires_args=False,
        protocol=(
            "You are operating in **Deep Engineering Boost Mode (`/boost`)**.\n"
            "Apply maximum rigor across four phases:\n"
            "1. **Deep Audit**: Inspect existing code paths, invariants, dependencies, and subtle edge cases before changing anything.\n"
            "2. **Multi-Perspective Design**: Consider correctness, performance, security, UX polish, and maintainability; pick the cleanest minimal architecture.\n"
            "3. **Precision Implementation**: Write clean, idiomatic, well-typed code following all project conventions.\n"
            "4. **Adversarial Verification**: Write or expand targeted tests covering happy paths and edge cases, run lint/typecheck/tests, and verify live behavior before concluding."
        ),
    ),
    SlashWorkflowSpec(
        name="review",
        aliases=(),
        title="Code & Diff Review Mode",
        badge="Review · Read-Only",
        description="Inspect workspace git diff or target files and report prioritized findings",
        usage="/review [file or scope]",
        mode_override="plan",
        min_max_turns=16,
        requires_args=False,
        protocol=(
            "You are operating in **Code & Diff Review Mode (`/review`)** (strictly read-only — do NOT edit files).\n"
            "1. Inspect `git status` and `git diff` (or the specific files/scope named by the user).\n"
            "2. Audit for correctness bugs, security/path/secret leaks, race conditions, error handling gaps, UX regressions, and missing tests.\n"
            "3. Present findings ordered by severity (**Critical**, **Warning**, **Suggestion**) with exact file paths, line references, root cause, and minimal concrete fix recommendations. If no major issues are found, state that clearly along with test coverage observations."
        ),
    ),
)

_WORKFLOW_LOOKUP: dict[str, SlashWorkflowSpec] = {}
for _wf in SLASH_WORKFLOWS:
    _WORKFLOW_LOOKUP[_wf.name] = _wf
    for _alias in _wf.aliases:
        _WORKFLOW_LOOKUP[_alias] = _wf


def list_slash_workflows() -> list[dict[str, Any]]:
    """Return UI/API-friendly list of all registered workflow slash commands."""
    return [wf.to_dto() for wf in SLASH_WORKFLOWS]


def lookup_slash_workflow(command_name: str) -> SlashWorkflowSpec | None:
    """Look up a workflow slash command by canonical name or alias (without leading '/')."""
    cleaned = command_name.strip().lstrip("/").lower()
    return _WORKFLOW_LOOKUP.get(cleaned)


def expand_slash_workflow(
    raw_content: str,
    *,
    current_mode: PermissionMode,
    default_max_turns: int,
) -> ExpandedSlashWorkflow | None:
    """Detect and expand a leading workflow slash command in `raw_content`.

    Returns `None` if `raw_content` does not start with a registered workflow slash command.
    """
    stripped = raw_content.strip()
    if not stripped.startswith("/"):
        return None

    body = stripped[1:]
    if not body:
        return None

    # Split first whitespace-delimited token as command name
    parts = body.split(None, 1)
    cmd_token = parts[0].strip().lower()
    args_text = parts[1].strip() if len(parts) > 1 else ""

    spec = _WORKFLOW_LOOKUP.get(cmd_token)
    if spec is None:
        return None

    effective_mode: PermissionMode = spec.mode_override or current_mode
    effective_max_turns = default_max_turns
    if spec.min_max_turns is not None:
        effective_max_turns = max(default_max_turns, spec.min_max_turns)

    if args_text:
        user_body = args_text
    elif spec.name == "review":
        user_body = "Review the current uncommitted workspace changes (git status & git diff)."
    elif spec.name == "grill-me":
        user_body = (
            "Interview me to clarify requirements and lock down design decisions based on "
            "the current conversation and workspace context."
        )
    else:
        user_body = (
            "Proceed based on the current conversation context and workspace. "
            "If the objective is still unspecified, ask a concise clarifying question first."
        )

    effective_prompt = (
        f"[Moonlight Workflow Mode: /{spec.name} — {spec.title}]\n"
        f"{spec.protocol}\n\n"
        f"User Request:\n{user_body}"
    )

    return ExpandedSlashWorkflow(
        spec=spec,
        raw_command=f"/{cmd_token}",
        args_text=args_text,
        effective_prompt=effective_prompt,
        effective_mode=effective_mode,
        effective_max_turns=effective_max_turns,
    )
