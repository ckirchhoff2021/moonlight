"""Rich terminal formatters for Moonlight CLI capabilities, services, tasks, KB, memory, and evolution."""

from __future__ import annotations

from io import StringIO
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from moonlight.capabilities.doctor import DoctorReport, format_doctor_report


def _render_to_str(render_fn: Any, *, width: int = 112) -> str:
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=width)
    render_fn(console)
    return buf.getvalue()


def format_doctor_dict(data: dict[str, Any]) -> str:
    report = DoctorReport(**data)
    return format_doctor_report(report)


def format_services_table(services: list[dict[str, Any]], memory: dict[str, Any] | None = None) -> str:
    def _draw(console: Console) -> None:
        if memory:
            console.print(
                Panel(
                    f"Host RAM: {memory.get('used_gb', 0):.1f} / {memory.get('total_gb', 32):.0f} GB "
                    f"({memory.get('percent', 0):.0f}%) | Local Model Budget: "
                    f"{memory.get('active_local_models_gb', 0):.1f} / "
                    f"{memory.get('local_models_budget_gb', 16):.1f} GB",
                    title="32GB Unified Memory & Service Supervisor",
                )
            )
        table = Table(title="Local Offline Inference Services")
        table.add_column("ID", style="bold cyan", no_wrap=True)
        table.add_column("Status", no_wrap=True)
        table.add_column("Port", justify="right")
        table.add_column("Venv")
        table.add_column("Model")
        table.add_column("Mem (GB)", justify="right")
        table.add_column("PID", justify="right")
        for s in services:
            st = str(s.get("status", "stopped"))
            color = "green" if st == "ready" else ("yellow" if st in {"starting", "unloaded"} else "dim")
            table.add_row(
                escape(str(s.get("id", ""))),
                f"[{color}]{escape(st)}[/{color}]",
                str(s.get("port", "")),
                escape(str(s.get("venv", ""))),
                escape(str(s.get("model_name", ""))),
                f"{float(s.get('est_memory_gb', 0)):.1f}",
                str(s.get("pid") or "-"),
            )
        console.print(table)

    return _render_to_str(_draw)


def format_clis_table(clis: list[dict[str, Any]]) -> str:
    def _draw(console: Console) -> None:
        table = Table(title="Registered External Local CLIs")
        table.add_column("CLI", style="bold cyan", no_wrap=True)
        table.add_column("Aliases")
        table.add_column("Status", no_wrap=True)
        table.add_column("Category")
        table.add_column("Description")
        for c in clis:
            avail = bool(c.get("available"))
            badge = "[green]Ready[/green]" if avail else "[yellow]Unavailable[/yellow]"
            aliases = ", ".join(c.get("aliases") or []) or "-"
            table.add_row(
                escape(str(c.get("name", ""))),
                escape(aliases),
                badge,
                escape(str(c.get("category", ""))),
                escape(str(c.get("description", ""))[:80]),
            )
        console.print(table)

    return _render_to_str(_draw)


def format_skills_table(skills: list[dict[str, Any]]) -> str:
    def _draw(console: Console) -> None:
        table = Table(title=f"Local Skills ({len(skills)})")
        table.add_column("Name", style="bold magenta", no_wrap=True)
        table.add_column("Category", no_wrap=True)
        table.add_column("Source", no_wrap=True)
        table.add_column("Ready", no_wrap=True)
        table.add_column("Description")
        for sk in skills:
            ready = bool(sk.get("ready", True))
            badge = "[green]Yes[/green]" if ready else f"[yellow]Missing: {escape(', '.join(sk.get('missing_deps') or []))}[/yellow]"
            table.add_row(
                escape(str(sk.get("name", ""))),
                escape(str(sk.get("category", ""))),
                escape(str(sk.get("source", ""))),
                badge,
                escape(str(sk.get("description", ""))[:72]),
            )
        console.print(table)

    return _render_to_str(_draw)


def format_studios_table(studios: list[dict[str, Any]]) -> str:
    def _draw(console: Console) -> None:
        table = Table(title=f"Web Studios ({len(studios)})")
        table.add_column("ID", style="bold blue", no_wrap=True)
        table.add_column("Group")
        table.add_column("Port", justify="right")
        table.add_column("Status", no_wrap=True)
        table.add_column("URL")
        for st in studios:
            status = str(st.get("status", "stopped"))
            badge = "[green]running[/green]" if status == "running" else "[dim]stopped[/dim]"
            table.add_row(
                escape(str(st.get("id", ""))),
                escape(str(st.get("group", ""))),
                str(st.get("port", "")),
                badge,
                escape(str(st.get("url", ""))),
            )
        console.print(table)

    return _render_to_str(_draw)


def format_capabilities_hub(
    *,
    services: list[dict[str, Any]],
    clis: list[dict[str, Any]],
    skills: list[dict[str, Any]],
    studios: list[dict[str, Any]],
    memory: dict[str, Any] | None = None,
) -> str:
    parts = [
        format_services_table(services, memory=memory),
        format_clis_table(clis),
        format_skills_table(skills),
        format_studios_table(studios),
    ]
    return "\n".join(parts)


def format_capability_test_results(report: dict[str, Any]) -> str:
    def _draw(console: Console) -> None:
        results = report.get("results") or []
        summary = report.get("summary") or {}
        table = Table(title=f"Capability Test Run: {report.get('run_id', '')}")
        table.add_column("Category", no_wrap=True)
        table.add_column("Target", style="bold")
        table.add_column("Result", no_wrap=True)
        table.add_column("Latency (ms)", justify="right")
        table.add_column("Details / Preview")
        for item in results:
            ok = bool(item.get("ok"))
            badge = "[green]PASS[/green]" if ok else "[red]FAIL[/red]"
            detail = item.get("preview") or item.get("error") or ""
            lat = item.get("latency_ms")
            lat_str = f"{float(lat):.1f}" if lat is not None else "-"
            table.add_row(
                escape(str(item.get("category", ""))),
                escape(str(item.get("id", ""))),
                badge,
                lat_str,
                escape(str(detail)[:90]),
            )
        console.print(table)
        if summary:
            console.print(
                f"Summary: passed={summary.get('passed', 0)} "
                f"failed={summary.get('failed', 0)} "
                f"total={summary.get('total', len(results))}"
            )

    return _render_to_str(_draw)


def format_tasks_table(tasks: list[dict[str, Any]]) -> str:
    def _draw(console: Console) -> None:
        table = Table(title=f"External CLI & Background Tasks ({len(tasks)})")
        table.add_column("ID", style="bold", no_wrap=True)
        table.add_column("CLI", style="cyan", no_wrap=True)
        table.add_column("Status", no_wrap=True)
        table.add_column("Exit", justify="right")
        table.add_column("Summary")
        for t in tasks:
            st = str(t.get("status", ""))
            color = (
                "green"
                if st == "succeeded"
                else ("red" if st == "failed" else ("yellow" if st == "running" else "dim"))
            )
            table.add_row(
                escape(str(t.get("id", ""))[:12]),
                escape(str(t.get("cli_name", ""))),
                f"[{color}]{escape(st)}[/{color}]",
                str(t.get("exit_code") if t.get("exit_code") is not None else "-"),
                escape(str(t.get("summary", ""))[:72]),
            )
        console.print(table)

    return _render_to_str(_draw)


def format_models_table(
    providers: list[dict[str, Any]],
    routing: dict[str, Any],
) -> str:
    def _draw(console: Console) -> None:
        ptable = Table(title="Configured API & Local Providers")
        ptable.add_column("ID", style="bold cyan", no_wrap=True)
        ptable.add_column("Kind", no_wrap=True)
        ptable.add_column("Key Status", no_wrap=True)
        ptable.add_column("Default Model")
        ptable.add_column("Base URL")
        for p in providers:
            if p.get("kind") == "local_mlx":
                key_badge = "[cyan]Local[/cyan]"
            elif p.get("has_key"):
                key_badge = f"[green]{escape(str(p.get('api_key_preview', 'configured')))}[/green]"
            else:
                key_badge = f"[yellow]Missing ({escape(str(p.get('api_key_env', '')))})[/yellow]"
            ptable.add_row(
                escape(str(p.get("id", ""))),
                escape(str(p.get("kind", ""))),
                key_badge,
                escape(str(p.get("default_model", ""))),
                escape(str(p.get("base_url", ""))),
            )
        console.print(ptable)

        rtable = Table(title="Role-Based Routing & Fallbacks")
        rtable.add_column("Role", style="bold magenta", no_wrap=True)
        rtable.add_column("Primary")
        rtable.add_column("Fallbacks")
        for role, route in routing.items():
            fbs = ", ".join(route.get("fallbacks") or []) or "-"
            rtable.add_row(
                escape(str(role)),
                escape(str(route.get("primary", ""))),
                escape(fbs),
            )
        console.print(rtable)

    return _render_to_str(_draw)


def format_kb_hits(hits: list[dict[str, Any]], mode: str = "") -> str:
    def _draw(console: Console) -> None:
        table = Table(title=f"Knowledge Base Search Results ({mode or 'hybrid'})")
        table.add_column("Title", style="bold cyan")
        table.add_column("Path / Section")
        table.add_column("Score", justify="right")
        table.add_column("Snippet")
        for h in hits:
            loc = str(h.get("path", ""))
            if h.get("heading"):
                loc += f" § {h['heading']}"
            table.add_row(
                escape(str(h.get("title", ""))),
                escape(loc),
                f"{float(h.get('score', 0)):.3f}",
                escape(str(h.get("snippet", ""))[:80]),
            )
        console.print(table)

    return _render_to_str(_draw)


def format_memories_table(memories: list[dict[str, Any]]) -> str:
    def _draw(console: Console) -> None:
        table = Table(title=f"Memories ({len(memories)})")
        table.add_column("ID", no_wrap=True)
        table.add_column("Layer", style="magenta", no_wrap=True)
        table.add_column("Pin", no_wrap=True)
        table.add_column("Title", style="bold")
        table.add_column("Content")
        for m in memories:
            table.add_row(
                escape(str(m.get("id", ""))[:12]),
                escape(str(m.get("layer", ""))),
                "*" if m.get("pinned") else "",
                escape(str(m.get("title", ""))[:36]),
                escape(str(m.get("content", ""))[:64]),
            )
        console.print(table)

    return _render_to_str(_draw)


def format_proposals_table(proposals: list[dict[str, Any]]) -> str:
    def _draw(console: Console) -> None:
        table = Table(title=f"Self-Evolution Proposals ({len(proposals)})")
        table.add_column("ID", no_wrap=True)
        table.add_column("Tier", style="bold cyan", no_wrap=True)
        table.add_column("Status", no_wrap=True)
        table.add_column("Target")
        table.add_column("Summary")
        for p in proposals:
            st = str(p.get("status", ""))
            color = (
                "green"
                if st == "approved"
                else ("yellow" if st == "pending" else "dim")
            )
            table.add_row(
                escape(str(p.get("id", ""))[:12]),
                escape(str(p.get("tier", ""))),
                f"[{color}]{escape(st)}[/{color}]",
                escape(str(p.get("target_type", ""))),
                escape(str(p.get("summary", ""))[:72]),
            )
        console.print(table)

    return _render_to_str(_draw)
