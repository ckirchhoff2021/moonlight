"""Interactive Moonlight REPL / TUI with slash commands, @cli mentions, and inline approvals."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from moonlight.cli.client import DaemonClient
from moonlight.cli.formatters import (
    format_kb_hits,
    format_proposals_table,
    format_services_table,
    format_tasks_table,
)
from moonlight.dispatch.adapters import CLIMention, parse_cli_mention
from moonlight.runtime.slash_workflows import lookup_slash_workflow


@dataclass
class SlashCommand:
    name: str
    args: list[str]
    raw_args: str


@dataclass
class REPLState:
    session_id: str
    cwd: str
    engine: str = "deepagents"
    mode: str = "accept-edits"
    model_override: str | None = None
    should_quit: bool = False


def parse_slash_command(text: str) -> SlashCommand | None:
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    body = stripped[1:].strip()
    if not body:
        return None
    parts = body.split(None, 1)
    cmd = parts[0].lower()
    raw_args = parts[1].strip() if len(parts) > 1 else ""
    try:
        args = shlex.split(raw_args) if raw_args else []
    except ValueError:
        args = raw_args.split()
    return SlashCommand(name=cmd, args=args, raw_args=raw_args)


def parse_mention(text: str) -> CLIMention | None:
    return parse_cli_mention(text)


def handle_slash_command(
    line: str,
    *,
    client: DaemonClient,
    state: REPLState,
    console: Console | None = None,
) -> tuple[bool, str | None]:
    """Execute a slash command against DaemonClient.

    Returns (handled, chat_prompt_to_send_if_any).
    """
    out = console or Console()
    cmd = parse_slash_command(line)
    if cmd is None:
        return False, None

    if cmd.name in {"quit", "exit", "q"}:
        state.should_quit = True
        out.print("[dim]Goodbye.[/dim]")
        return True, None

    if cmd.name == "help":
        out.print(
            Panel(
                "Workflow Slash Commands (Antigravity-style):\n"
                "  /goal <objective>          Autonomous loop until all criteria are verified\n"
                "  /teamwork <task>           Multi-agent role coordination & verification\n"
                "  /plan <task>               Read-only structured implementation plan\n"
                "  /grill-me <idea>           Read-only interactive design interview\n"
                "  /boost <task>              Deep audit, design & adversarial verification\n"
                "  /review [scope]            Read-only code & git diff review\n\n"
                "Session & Platform Commands:\n"
                "  /mode plan|accept-edits|auto\n"
                "  /model <provider/model|default>\n"
                "  /engine deepagents|native\n"
                "  /dispatch <cli> <prompt>\n"
                "  /skill <name> [prompt]\n"
                "  /service list|start|stop|preload|unload [id]\n"
                "  /kb <query>  |  /daily <entry>  |  /learn  |  /evolve\n"
                "  /compact | /clear | /quit\n"
                "Mention CLIs inline with @codex, @media-cli, @agy, @hermes, @mas, @obsidian",
                title="Moonlight Interactive Commands",
            )
        )
        return True, None

    wf = lookup_slash_workflow(cmd.name)
    if wf is not None:
        out.print(f"[cyan]Workflow activated:[/cyan] [bold]/{wf.name}[/bold] ({wf.badge})")
        return True, line.strip()

    if cmd.name == "mode":
        if not cmd.args or cmd.args[0] not in {"plan", "accept-edits", "auto"}:
            out.print(f"Current mode: {state.mode}. Usage: /mode plan|accept-edits|auto")
            return True, None
        state.mode = cmd.args[0]
        client.update_session(state.session_id, mode=state.mode)
        out.print(f"[green]Mode switched to {state.mode}[/green]")
        return True, None

    if cmd.name == "engine":
        if not cmd.args or cmd.args[0] not in {"deepagents", "native"}:
            out.print(f"Current engine: {state.engine}. Usage: /engine deepagents|native")
            return True, None
        state.engine = cmd.args[0]
        client.update_session(state.session_id, engine=state.engine)
        out.print(f"[green]Engine switched to {state.engine}[/green]")
        return True, None

    if cmd.name == "model":
        if not cmd.raw_args:
            out.print(f"Current model override: {state.model_override or '(default brain route)'}")
            return True, None
        override = None if cmd.raw_args.strip() in {"default", "clear", "none"} else cmd.raw_args.strip()
        state.model_override = override
        client.update_session(state.session_id, model_override=override)
        out.print(f"[green]Model set to {override or 'default brain route'}[/green]")
        return True, None

    if cmd.name == "clear":
        created = client.create_session(
            title="New Session",
            cwd=state.cwd,
            engine=state.engine,
            mode=state.mode,
            model_override=state.model_override,
        )
        state.session_id = created["id"]
        out.print(f"[green]Started fresh session {state.session_id[:12]}[/green]")
        return True, None

    if cmd.name == "compact":
        res = client.compact_session(state.session_id)
        out.print(
            Panel(
                escape(str(res.get("summary") or "Session compacted.")),
                title=f"Compacted ({res.get('compacted_count', 0)} messages)",
            )
        )
        return True, None

    if cmd.name == "dispatch":
        if len(cmd.args) < 2:
            out.print("[yellow]Usage: /dispatch <cli> <prompt>[/yellow]")
            return True, None
        cli_name = cmd.args[0]
        prompt = cmd.raw_args.split(None, 1)[1].strip()
        res = client.dispatch(
            cli_name,
            prompt,
            cwd=state.cwd,
            session_id=state.session_id,
            background=True,
        )
        tasks = [client.get_task(res["task_id"])]
        out.print(format_tasks_table(tasks), markup=False)
        return True, None

    if cmd.name == "skill":
        if not cmd.args:
            out.print("[yellow]Usage: /skill <name> [prompt][/yellow]")
            return True, None
        skill_name = cmd.args[0]
        rest = cmd.raw_args.split(None, 1)[1].strip() if len(cmd.args) > 1 else ""
        prompt = f"Use skill `{skill_name}`{(': ' + rest) if rest else '.'}"
        return True, prompt

    if cmd.name == "service":
        if not cmd.args or cmd.args[0] == "list":
            svcs = client.list_services()
            mem = client.system_memory()
            out.print(format_services_table(svcs, memory=mem), markup=False)
            return True, None
        action = cmd.args[0]
        if action not in {"start", "stop", "preload", "unload"} or len(cmd.args) < 2:
            out.print("[yellow]Usage: /service list|start|stop|preload|unload <service_id>[/yellow]")
            return True, None
        dto = client.service_action(cmd.args[1], action)
        out.print(f"[green]{dto['id']}: {dto['status']}[/green]")
        return True, None

    if cmd.name == "kb":
        if not cmd.raw_args:
            out.print("[yellow]Usage: /kb <search query>[/yellow]")
            return True, None
        res = client.search_kb(cmd.raw_args)
        out.print(format_kb_hits(res.get("hits", []), mode=str(res.get("mode", ""))), markup=False)
        return True, None

    if cmd.name == "daily":
        if not cmd.raw_args:
            out.print("[yellow]Usage: /daily <journal entry>[/yellow]")
            return True, None
        res = client.append_kb_daily(cmd.raw_args)
        out.print(f"[green]Appended to {res.get('path', 'daily journal')}[/green]")
        return True, None

    if cmd.name == "learn":
        res = client.trigger_reflect(state.session_id)
        props = res.get("proposals") or []
        out.print(format_proposals_table(props), markup=False)
        return True, None

    if cmd.name == "evolve":
        sub = cmd.args[0] if cmd.args else "list"
        if sub == "reflect":
            res = client.trigger_reflect(state.session_id)
            out.print(format_proposals_table(res.get("proposals") or []), markup=False)
        elif sub == "skill" and len(cmd.args) >= 2:
            res = client.trigger_skill_opt(cmd.args[1])
            prop = res.get("proposal")
            if prop:
                out.print(format_proposals_table([prop]), markup=False)
        elif sub == "rsi":
            proj = cmd.args[1] if len(cmd.args) >= 2 else "default"
            res = client.trigger_rsi(proj)
            prop = res.get("proposal")
            if prop:
                out.print(format_proposals_table([prop]), markup=False)
        else:
            props = client.list_proposals()
            out.print(format_proposals_table(props), markup=False)
        return True, None

    out.print(f"[yellow]Unknown command: /{cmd.name}. Type /help for options.[/yellow]")
    return True, None


def _prompt_approval_cli(ev: dict[str, Any], console: Console) -> tuple[str, str]:
    data = ev.get("data") or {}
    tool_name = str(data.get("tool_name") or "tool")
    preview = str(data.get("command_preview") or data.get("args") or "")
    console.print(
        Panel(
            f"Tool: {escape(tool_name)}\nCommand: {escape(preview)}",
            title="[yellow]Approval Required[/yellow]",
        )
    )
    try:
        ans = input("Decision ([y] allow_once / [a] allow_session / [n] deny): ").strip().lower()
    except EOFError:
        return "deny", "EOF"
    if ans in {"y", "yes", "allow", "allow_once"}:
        return "allow_once", ""
    if ans in {"a", "all", "session", "allow_session"}:
        return "allow_session", ""
    return "deny", "Denied by user"


def run_interactive_tui(
    client: DaemonClient,
    *,
    session: dict[str, Any],
    console: Console | None = None,
) -> None:
    """Run the interactive Moonlight terminal REPL connected to DaemonClient."""
    out = console or Console()
    state = REPLState(
        session_id=session["id"],
        cwd=session.get("cwd", "."),
        engine=session.get("engine", "deepagents"),
        mode=session.get("mode", "accept-edits"),
        model_override=session.get("model_override"),
    )

    out.print(
        Panel(
            f"Session: {state.session_id[:12]} | CWD: {escape(state.cwd)}\n"
            f"Engine: {state.engine} | Mode: {state.mode} | Model: {state.model_override or 'default'}\n"
            "Type /help for commands, @codex / @media-cli / @agy to mention external CLIs, or /quit to exit.",
            title="Moonlight Interactive CLI",
        )
    )

    while not state.should_quit:
        try:
            raw = input(f"moonlight [{state.mode}]> ")
        except (EOFError, KeyboardInterrupt):
            out.print("\n[dim]Exiting.[/dim]")
            break

        line = raw.strip()
        if not line:
            continue

        prompt_to_send: str | None = line
        if line.startswith("/"):
            handled, next_prompt = handle_slash_command(
                line,
                client=client,
                state=state,
                console=out,
            )
            if handled:
                if not next_prompt:
                    continue
                prompt_to_send = next_prompt

        mention = parse_mention(prompt_to_send or "")
        if mention is not None:
            out.print(
                f"[dim]Detected CLI mention @{mention.canonical_name} "
                f"(readonly={mention.readonly_hint})[/dim]"
            )

        assert prompt_to_send is not None
        for ev in client.run_turn_and_stream(
            state.session_id,
            prompt_to_send,
            mode=state.mode,
            engine=state.engine,
            model_override=state.model_override,
            approval_callback=lambda e: _prompt_approval_cli(e, out),
        ):
            ev_type = ev.get("type")
            data = ev.get("data") or {}
            if ev_type == "assistant.thinking.delta":
                out.print(escape(str(data.get("delta") or "")), style="dim", end="")
            elif ev_type == "assistant.text.delta":
                out.print(escape(str(data.get("delta") or "")), end="")
            elif ev_type == "tool.started":
                out.print(f"\n[cyan]▶ {escape(str(data.get('tool_name', 'tool')))}[/cyan]")
            elif ev_type == "tool.completed":
                out.print(
                    f"[green]✓ {escape(str(data.get('tool_name', 'tool')))}[/green]"
                    if data.get("ok", True)
                    else f"[red]✗ {escape(str(data.get('tool_name', 'tool')))}: {escape(str(data.get('output', ''))[:120])}[/red]"
                )
            elif ev_type == "turn.failed":
                out.print(f"\n[red]Error: {escape(str(data.get('error', 'unknown error')))}[/red]")
        out.print()
