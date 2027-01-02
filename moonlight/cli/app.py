"""Moonlight Typer CLI entrypoint (`moonlight`)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import signal
import sys
import time
import webbrowser
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import typer
from fastapi import FastAPI
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from moonlight.capabilities.doctor import format_doctor_report, run_doctor
from moonlight.capabilities.skills import SkillsScanner
from moonlight.capabilities.studios import StudiosManager
from moonlight.capabilities.tester import CapabilityTester
from moonlight.cli.client import DaemonClient, DaemonClientError, is_inprocess_env
from moonlight.cli.formatters import (
    format_capabilities_hub,
    format_capability_test_results,
    format_kb_hits,
    format_memories_table,
    format_models_table,
    format_proposals_table,
    format_services_table,
    format_studios_table,
    format_tasks_table,
)
from moonlight.cli.tui import run_interactive_tui
from moonlight.config import (
    ALL_ROLES,
    MoonlightPaths,
    RoleRouteConfig,
    load_config,
    save_config,
)
from moonlight.dispatch.adapters import CLIRegistry
from moonlight.services.memory_guard import MemoryGuard
from moonlight.services.supervisor import ServiceSupervisor

app = typer.Typer(
    name="moonlight",
    help="Moonlight — Unified local AI agent platform for Apple Silicon",
    no_args_is_help=False,
)
daemon_app = typer.Typer(help="Manage Moonlight Daemon lifecycle")
test_app = typer.Typer(help="Run capability checks and live smoke tests")
service_app = typer.Typer(help="Manage local offline MLX/OptiQ/mflux inference services")
studio_app = typer.Typer(help="Discover and control research-cli Web Studios")
tasks_app = typer.Typer(help="Inspect and control dispatched external CLI tasks")
models_app = typer.Typer(help="Manage LLM/media providers and role-based routing")
config_app = typer.Typer(help="Inspect and update Moonlight configuration")
kb_app = typer.Typer(help="Query and update mounted Obsidian knowledge bases")
memory_app = typer.Typer(help="Inspect and manage multi-layer memories")
evolve_app = typer.Typer(help="Trigger and govern L1/L2/L3 self-evolution proposals")
automation_app = typer.Typer(help="Create, schedule, and run recurring or one-shot Automations")

app.add_typer(daemon_app, name="daemon")
app.add_typer(test_app, name="test")
app.add_typer(service_app, name="service")
app.add_typer(studio_app, name="studio")
app.add_typer(tasks_app, name="tasks")
app.add_typer(models_app, name="models")
app.add_typer(config_app, name="config")
app.add_typer(kb_app, name="kb")
app.add_typer(memory_app, name="memory")
app.add_typer(evolve_app, name="evolve")
app.add_typer(automation_app, name="automation")

# Optional test injection hooks
_TEST_APP_OVERRIDE: FastAPI | None = None
_TEST_CLIENT_FACTORY: Callable[[bool], DaemonClient] | None = None


def set_test_overrides(
    *,
    fastapi_app: FastAPI | None = None,
    client_factory: Callable[[bool], DaemonClient] | None = None,
) -> None:
    """Allow tests to inject an in-process FastAPI app or DaemonClient factory."""
    global _TEST_APP_OVERRIDE, _TEST_CLIENT_FACTORY
    _TEST_APP_OVERRIDE = fastapi_app
    _TEST_CLIENT_FACTORY = client_factory


def _build_client(local: bool = False) -> DaemonClient:
    if _TEST_CLIENT_FACTORY is not None:
        return _TEST_CLIENT_FACTORY(local)
    use_inprocess = local or is_inprocess_env() or (_TEST_APP_OVERRIDE is not None)
    return DaemonClient(
        app=_TEST_APP_OVERRIDE,
        inprocess=use_inprocess,
        auto_start=not use_inprocess,
    )


def _run_coro_sync[T](coro: Coroutine[Any, Any, T]) -> T:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _echo_json(data: Any) -> None:
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _print_rich(text: str) -> None:
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")
    sys.stdout.flush()


# ------------------------------------------------------------------
# Root Callback (TUI / -c / -r / -p)
# ------------------------------------------------------------------


@app.callback(invoke_without_command=True)
def root_callback(
    ctx: typer.Context,
    continue_last: bool = typer.Option(False, "-c", "--continue", help="Continue most recent session"),
    resume: str | None = typer.Option(None, "-r", "--resume", help="Resume specific session ID"),
    model: str | None = typer.Option(None, "--model", help="Override model (e.g. local_qwen/qwen35-9b)"),
    engine: str | None = typer.Option(None, "--engine", help="Runtime engine: deepagents | native"),
    mode: str | None = typer.Option(None, "--mode", help="Permission mode: plan | accept-edits | auto"),
    print_prompt: str | None = typer.Option(None, "-p", "--print", help="Non-interactive prompt mode"),
    output_format: str = typer.Option("text", "--output-format", help="text | json | stream-json"),
    local: bool = typer.Option(False, "--local", help="Run in-process ASGI without spawning daemon"),
    cwd: str | None = typer.Option(None, "--cwd", help="Workspace directory"),
) -> None:
    """Launch Moonlight interactive TUI or execute a non-interactive `-p` prompt."""
    if ctx.invoked_subcommand is not None:
        return

    if output_format not in {"text", "json", "stream-json"}:
        raise typer.BadParameter("output-format must be text, json, or stream-json")
    if engine is not None and engine not in {"deepagents", "native"}:
        raise typer.BadParameter("engine must be deepagents or native")
    if mode is not None and mode not in {"plan", "accept-edits", "auto"}:
        raise typer.BadParameter("mode must be plan, accept-edits, or auto")

    work_dir = str(Path(cwd or ".").expanduser().resolve())
    with _build_client(local=local) as client:
        session: dict[str, Any] | None = None
        if resume:
            detail = client.get_session(resume)
            session = detail.get("session", detail)
        elif continue_last:
            sessions = client.list_sessions()
            if sessions:
                session = sessions[0]

        if session is None:
            session = client.create_session(
                title=(print_prompt[:48] if print_prompt else "Interactive Session"),
                cwd=work_dir,
                engine=engine,
                mode=mode,
                model_override=model,
            )
        else:
            patch: dict[str, Any] = {}
            if engine is not None:
                patch["engine"] = engine
            if mode is not None:
                patch["mode"] = mode
            if model is not None:
                patch["model_override"] = model
            if patch:
                session = client.update_session(session["id"], **patch)

        if print_prompt is not None:
            _run_print_mode(
                client,
                session_id=session["id"],
                prompt=print_prompt,
                output_format=output_format,
                mode=mode or session.get("mode"),
                engine=engine or session.get("engine"),
                model_override=model or session.get("model_override"),
            )
            return

        run_interactive_tui(client, session=session, console=Console())


def _run_print_mode(
    client: DaemonClient,
    *,
    session_id: str,
    prompt: str,
    output_format: str,
    mode: str | None,
    engine: str | None,
    model_override: str | None,
) -> None:
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    tools: list[dict[str, Any]] = []
    artifacts: list[dict[str, Any]] = []
    turn_id = ""
    status = "completed"
    error_msg: str | None = None

    def _non_interactive_approval(ev: dict[str, Any]) -> tuple[str, str]:
        if mode == "auto":
            return "allow_once", ""
        return "deny", "Non-interactive -p mode denied approval"

    for ev in client.run_turn_and_stream(
        session_id,
        prompt,
        mode=mode,
        engine=engine,
        model_override=model_override,
        approval_callback=_non_interactive_approval,
    ):
        if not turn_id and ev.get("turn_id"):
            turn_id = str(ev["turn_id"])

        if output_format == "stream-json":
            sys.stdout.write(json.dumps(ev, ensure_ascii=False) + "\n")
            sys.stdout.flush()

        ev_type = ev.get("type")
        data = ev.get("data") or {}
        if ev_type == "assistant.text.delta":
            delta = str(data.get("delta") or data.get("text") or "")
            if delta:
                text_parts.append(delta)
        elif ev_type == "assistant.thinking.delta":
            delta = str(data.get("delta") or data.get("text") or "")
            if delta:
                thinking_parts.append(delta)
        elif ev_type == "tool.completed":
            tools.append(dict(data))
        elif ev_type == "artifact.created":
            art = data.get("artifact")
            if isinstance(art, dict):
                artifacts.append(art)
        elif ev_type == "turn.completed":
            if not text_parts and data.get("text"):
                text_parts.append(str(data["text"]))
        elif ev_type == "turn.failed":
            status = "failed"
            error_msg = str(data.get("error") or "Turn failed")
        elif ev_type == "turn.cancelled":
            status = "cancelled"

    if output_format == "json":
        _echo_json(
            {
                "session_id": session_id,
                "turn_id": turn_id,
                "status": status,
                "text": "".join(text_parts),
                "thinking": "".join(thinking_parts),
                "tools": tools,
                "artifacts": artifacts,
                "error": error_msg,
            }
        )
    elif output_format == "text":
        final_txt = "".join(text_parts)
        if error_msg:
            typer.echo(f"Error: {error_msg}", err=True)
            raise typer.Exit(code=1)
        typer.echo(final_txt)

    if status == "failed" and output_format != "text":
        raise typer.Exit(code=1)


# ------------------------------------------------------------------
# Hub & Daemon Lifecycle
# ------------------------------------------------------------------


@app.command("hub")
def cmd_hub(
    port: int = typer.Option(4800, "--port", help="Daemon HTTP port"),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open Web Chat UI in browser"),
) -> None:
    """Start Moonlight Daemon and open the Web Chat UI in the browser."""
    cfg = load_config(readonly=True)
    host = cfg.daemon.host
    url = f"http://{host}:{port}/"
    client = DaemonClient(base_url=f"http://{host}:{port}", config=cfg, inprocess=False, auto_start=False)
    if not client.is_daemon_healthy(timeout=1.0):
        client.port = port
        client.base_url = f"http://{host}:{port}"
        client.auto_start = True
        client.ensure_daemon_running()
    typer.echo(f"Moonlight Hub ready at {url}")
    if open_browser:
        webbrowser.open(url)


@daemon_app.command("start")
def daemon_start(
    host: str = typer.Option("127.0.0.1", "--host"),
    port: int = typer.Option(4800, "--port"),
    foreground: bool = typer.Option(False, "--foreground", help="Run uvicorn in foreground"),
) -> None:
    """Start the Moonlight Daemon."""
    if foreground:
        import uvicorn

        uvicorn.run(
            "moonlight.daemon.app:create_app",
            factory=True,
            host=host,
            port=port,
        )
        return

    client = DaemonClient(base_url=f"http://{host}:{port}", inprocess=False, auto_start=True)
    client.host = host
    client.port = port
    client.ensure_daemon_running()
    typer.echo(f"Moonlight Daemon running at http://{host}:{port}")


@daemon_app.command("stop")
def daemon_stop() -> None:
    """Stop the running Moonlight Daemon via MOONLIGHT_HOME/daemon.pid."""
    paths = MoonlightPaths.from_env()
    if not paths.daemon_pid.is_file():
        typer.echo("Moonlight Daemon is not running (no daemon.pid).")
        return
    try:
        pid = int(paths.daemon_pid.read_text(encoding="utf-8").strip())
    except ValueError:
        typer.echo("Invalid daemon.pid file.")
        raise typer.Exit(code=1) from None

    try:
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
                time.sleep(0.15)
            except ProcessLookupError:
                break
        typer.echo(f"Stopped Moonlight Daemon (PID {pid}).")
    except ProcessLookupError:
        paths.daemon_pid.unlink(missing_ok=True)
        typer.echo("Removed stale daemon.pid (process not found).")


@daemon_app.command("status")
def daemon_status() -> None:
    """Show Moonlight Daemon health & PID status."""
    paths = MoonlightPaths.from_env()
    cfg = load_config(paths=paths, readonly=True)
    pid_txt = paths.daemon_pid.read_text(encoding="utf-8").strip() if paths.daemon_pid.is_file() else None
    client = DaemonClient(config=cfg, paths=paths, inprocess=False, auto_start=False)
    healthy = client.is_daemon_healthy(timeout=1.0)
    typer.echo(
        json.dumps(
            {
                "healthy": healthy,
                "url": f"http://{cfg.daemon.host}:{cfg.daemon.port}",
                "pid": int(pid_txt) if pid_txt and pid_txt.isdigit() else None,
            },
            indent=2,
        )
    )


@daemon_app.command("logs")
def daemon_logs(lines: int = typer.Option(100, "--lines", "-n")) -> None:
    """Print tail of MOONLIGHT_HOME/logs/daemon.log."""
    paths = MoonlightPaths.from_env()
    log_path = paths.logs_dir / "daemon.log"
    if not log_path.is_file():
        typer.echo("No daemon.log found.")
        return
    content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    typer.echo("\n".join(content[-lines:]))


# ------------------------------------------------------------------
# Doctor & Capabilities & Live Tests
# ------------------------------------------------------------------


@app.command("doctor")
def cmd_doctor(
    json_out: bool = typer.Option(False, "--json", help="Output JSON report"),
    no_probe_clis: bool = typer.Option(False, "--no-probe-clis", help="Skip external CLI version probes"),
) -> None:
    """Run strictly read-only environment and capability diagnostics."""
    report = run_doctor(probe_clis=not no_probe_clis)
    if json_out:
        _echo_json(report.model_dump(mode="json"))
    else:
        _print_rich(format_doctor_report(report))
    if not report.ok:
        raise typer.Exit(code=1)


def _readonly_capabilities_payload() -> dict[str, Any]:
    if _TEST_APP_OVERRIDE is not None and hasattr(_TEST_APP_OVERRIDE.state, "daemon"):
        st = _TEST_APP_OVERRIDE.state.daemon
        mem = st.supervisor.get_memory_status()
        svcs = st.supervisor.list_services()
        return {
            "memory": {
                "total_gb": mem.total_gb,
                "used_gb": mem.used_gb,
                "available_gb": mem.available_gb,
                "percent": mem.percent,
                "local_models_budget_gb": mem.budget_gb,
                "active_local_models_gb": mem.active_loaded_gb,
                "active_services": [s.id for s in svcs if s.loaded or s.status == "starting"],
            },
            "services": [s.model_dump(mode="json") for s in svcs],
            "clis": [p.to_dto() for p in st.cli_registry.probe_all(probe_version=False)],
            "skills": [
                s.model_dump(mode="json")
                for s in st.skills_scanner.list_skills(include_content=False)
            ],
            "studios": [s.model_dump(mode="json") for s in st.studios_manager.list_studios()],
        }

    paths = MoonlightPaths.from_env()
    cfg = load_config(paths=paths, readonly=True)
    supervisor = ServiceSupervisor(cfg, paths=paths)
    mem = MemoryGuard(budget_gb=cfg.memory_budget.local_models_memory_budget_gb).get_system_memory()
    svcs = supervisor.list_services()
    clis = CLIRegistry(paths=paths).probe_all(probe_version=False)
    skills = SkillsScanner(config=cfg, paths=paths).list_skills(include_content=False)
    studios = StudiosManager(config=cfg, paths=paths).list_studios()
    return {
        "memory": {
            "total_gb": mem.total_gb,
            "used_gb": mem.used_gb,
            "available_gb": mem.available_gb,
            "percent": mem.percent,
            "local_models_budget_gb": mem.budget_gb,
            "active_local_models_gb": mem.active_loaded_gb,
            "active_services": [],
        },
        "services": [s.model_dump(mode="json") for s in svcs],
        "clis": [p.to_dto() for p in clis],
        "skills": [s.model_dump(mode="json") for s in skills],
        "studios": [s.model_dump(mode="json") for s in studios],
    }


@app.command("capabilities")
def cmd_capabilities(
    json_out: bool = typer.Option(False, "--json", help="Output JSON payload"),
    local: bool = typer.Option(False, "--local", help="Use in-process read-only mode"),
) -> None:
    """Display all 4 capability sections (Services, CLIs, Skills, Studios) read-only."""
    if _TEST_CLIENT_FACTORY is not None:
        with _build_client(local=local) as client:
            payload = {
                "memory": client.system_memory(),
                "services": client.list_services(),
                "clis": client.list_clis(),
                "skills": client.list_skills(include_content=False),
                "studios": client.list_studios(),
            }
    else:
        payload = _readonly_capabilities_payload()

    if json_out:
        _echo_json(payload)
    else:
        _print_rich(
            format_capabilities_hub(
                services=payload["services"],
                clis=payload["clis"],
                skills=payload["skills"],
                studios=payload["studios"],
                memory=payload["memory"],
            )
        )


@test_app.command("capabilities")
def cmd_test_capabilities(
    quick: bool = typer.Option(False, "--quick", help="Fast <5s zero-GPU verification"),
    full: bool = typer.Option(False, "--full", help="Sequential 32GB-safe full live test"),
    target: str | None = typer.Option(None, "--target", help="Single card target ID"),
    category: str | None = typer.Option(None, "--category", help="Card category for --target"),
    json_out: bool = typer.Option(False, "--json", help="Output JSON report"),
    local: bool = typer.Option(False, "--local", help="Use in-process ASGI mode"),
) -> None:
    """Run Quick Check, Full Live Test, or single-card Smoke Test."""
    if full:
        mode = "full"
    elif target:
        mode = "single"
    else:
        mode = "quick"

    if mode == "quick" and _TEST_CLIENT_FACTORY is None:
        if _TEST_APP_OVERRIDE is not None and hasattr(_TEST_APP_OVERRIDE.state, "daemon"):
            tester = _TEST_APP_OVERRIDE.state.daemon.tester
        else:
            paths = MoonlightPaths.from_env()
            cfg = load_config(paths=paths, readonly=True)
            tester = CapabilityTester(config=cfg, paths=paths)
        report = _run_coro_sync(tester.run_quick_check())
        resp: dict[str, Any] = {
            "run_id": report.run_id,
            "status": "completed",
            "results": [r.model_dump(mode="json") for r in report.results],
            "summary": {
                "status": report.status,
                "total": report.total,
                "passed": report.passed,
                "failed": report.failed,
                "duration_ms": report.duration_ms,
            },
        }
    else:
        with _build_client(local=local) as client:
            if mode == "single":
                cat = category or _infer_target_category(client, target or "")
                resp = client.run_capability_test(mode="single", category=cat, target_id=target)
            elif mode == "quick":
                resp = client.run_capability_test(mode="quick")
            else:
                start_resp = client.run_capability_test(mode="full")
                run_id = start_resp["run_id"]
                events = client.collect_full_capability_test(run_id)
                items = [
                    e
                    for e in events
                    if e.get("type") == "test.item" and e.get("status") == "completed"
                ]
                summary = next(
                    (
                        e.get("summary")
                        for e in reversed(events)
                        if e.get("type") == "test.completed"
                    ),
                    {},
                )
                resp = {
                    "run_id": run_id,
                    "status": "completed",
                    "results": items,
                    "summary": summary,
                }

    if json_out:
        _echo_json(resp)
    else:
        _print_rich(format_capability_test_results(resp))


def _infer_target_category(client: DaemonClient, target_id: str) -> str:
    if any(s["id"] == target_id for s in client.list_services()):
        return "service"
    if any(c["name"] == target_id or target_id in c.get("aliases", []) for c in client.list_clis()):
        return "cli"
    if any(s["id"] == target_id for s in client.list_studios()):
        return "studio"
    if any(p["id"] == target_id for p in client.list_providers()):
        return "provider"
    if target_id in {"kb", "obsidian", "obsidian-personal"}:
        return "kb"
    if target_id in {"rsi-cli", "harness_rl", "skill-optimizer", "evolution"}:
        return "evolution"
    return "skill"


# ------------------------------------------------------------------
# Services & Studios
# ------------------------------------------------------------------


@service_app.command("list")
def service_list(
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        services = client.list_services()
        mem = client.system_memory()
    if json_out:
        _echo_json({"memory": mem, "services": services})
    else:
        _print_rich(format_services_table(services, memory=mem))


def _service_op(service_id: str, action: str, local: bool) -> None:
    with _build_client(local=local) as client:
        try:
            dto = client.service_action(service_id, action)
        except DaemonClientError as exc:
            typer.echo(f"Error ({exc.status_code}): {exc.detail}", err=True)
            raise typer.Exit(code=1) from None
    _echo_json(dto)


@service_app.command("start")
def service_start(service_id: str, local: bool = typer.Option(False, "--local")) -> None:
    _service_op(service_id, "start", local)


@service_app.command("stop")
def service_stop(service_id: str, local: bool = typer.Option(False, "--local")) -> None:
    _service_op(service_id, "stop", local)


@service_app.command("preload")
def service_preload(service_id: str, local: bool = typer.Option(False, "--local")) -> None:
    _service_op(service_id, "preload", local)


@service_app.command("unload")
def service_unload(service_id: str, local: bool = typer.Option(False, "--local")) -> None:
    _service_op(service_id, "unload", local)


@service_app.command("logs")
def service_logs(
    service_id: str,
    lines: int = typer.Option(200, "--lines", "-n"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        res = client.get_service_logs(service_id, lines=lines)
    typer.echo(res.get("logs", ""))


@service_app.command("invoke")
def service_invoke(
    service_id: str = typer.Argument(..., help="Offline service ID (qwen35-9b, mflux-image, stt, tts, embedding, timeseries)"),
    instruction: str = typer.Argument("", help="Direct instruction / prompt / audio path / numeric series"),
    params_json: str = typer.Option("{}", "--params", help="Optional JSON object of service-specific parameters"),
    mode: str = typer.Option("code", "--mode", help="Execution mode: code (zero-deploy one-shot) | auto | service"),
    json_out: bool = typer.Option(False, "--json", help="Output raw JSON response"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    """Directly invoke an offline inference model via Python code (zero-deploy) or resident service."""
    if mode not in {"code", "auto", "service"}:
        typer.echo(f"Invalid --mode {mode!r}; choose from: code, auto, service", err=True)
        raise typer.Exit(code=2)
    try:
        parsed_params = json.loads(params_json) if params_json.strip() else {}
        if not isinstance(parsed_params, dict):
            raise TypeError("--params must be a JSON object")
    except (TypeError, ValueError) as exc:
        typer.echo(f"Invalid --params JSON: {exc}", err=True)
        raise typer.Exit(code=2) from None

    with _build_client(local=local) as client:
        try:
            res = client.invoke_service(
                service_id,
                instruction=instruction,
                params=parsed_params,
                execution_mode=mode,
            )
        except DaemonClientError as exc:
            typer.echo(f"Error ({exc.status_code}): {exc.detail}", err=True)
            raise typer.Exit(code=1) from None

    if json_out:
        _echo_json(res)
    else:
        if not res.get("ok"):
            typer.echo(f"Failed ({res.get('latency_ms', 0)} ms): {res.get('error')}", err=True)
            raise typer.Exit(code=1)
        typer.echo(res.get("output_text") or "")
        if res.get("output_path"):
            typer.echo(f"Output: {res['output_path']}")
        typer.echo(f"Latency: {res.get('latency_ms', 0)} ms | Metrics: {json.dumps(res.get('metrics') or {}, ensure_ascii=False)}")


@studio_app.command("list")
def studio_list(
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        studios = client.list_studios()
    if json_out:
        _echo_json(studios)
    else:
        _print_rich(format_studios_table(studios))


@studio_app.command("start")
def studio_start(studio_id: str, local: bool = typer.Option(False, "--local")) -> None:
    with _build_client(local=local) as client:
        _echo_json(client.studio_action(studio_id, "start"))


@studio_app.command("stop")
def studio_stop(studio_id: str, local: bool = typer.Option(False, "--local")) -> None:
    with _build_client(local=local) as client:
        _echo_json(client.studio_action(studio_id, "stop"))


# ------------------------------------------------------------------
# Dispatch & Tasks
# ------------------------------------------------------------------


@app.command("dispatch")
def cmd_dispatch(
    cli: str = typer.Argument(..., help="Target CLI name or alias"),
    prompt: str = typer.Argument(..., help="Prompt or subcommand args"),
    cwd: str = typer.Option(".", "--cwd", help="Working directory"),
    bg: bool = typer.Option(False, "--bg", help="Run in background and return immediately"),
    json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    """Dispatch a task to an external CLI (media-cli, codex, agy, hermes, mas, obsidian)."""
    resolved_cwd = str(Path(cwd).expanduser().resolve())
    with _build_client(local=local) as client:
        resp = client.dispatch(cli, prompt, cwd=resolved_cwd, background=bg)
        task = client.get_task(resp["task_id"])
    if json_out:
        _echo_json(task)
    else:
        _print_rich(format_tasks_table([task]))


@tasks_app.command("list")
def tasks_list(
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        tasks = client.list_tasks()
    if json_out:
        _echo_json(tasks)
    else:
        _print_rich(format_tasks_table(tasks))


@tasks_app.command("logs")
def tasks_logs(task_id: str, local: bool = typer.Option(False, "--local")) -> None:
    with _build_client(local=local) as client:
        task = client.get_task(task_id)
    typer.echo(task.get("logs", ""))


@tasks_app.command("cancel")
def tasks_cancel(task_id: str, local: bool = typer.Option(False, "--local")) -> None:
    with _build_client(local=local) as client:
        res = client.cancel_task(task_id)
    _echo_json(res)


# ------------------------------------------------------------------
# Models & Config
# ------------------------------------------------------------------


@models_app.command("list")
def models_list(
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        providers = client.list_providers()
        routing = client.get_routing()
    if json_out:
        _echo_json({"providers": providers, "routing": routing})
    else:
        _print_rich(format_models_table(providers, routing))


@models_app.command("test")
def models_test(
    provider_id: str,
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        res = client.test_provider(provider_id)
    _echo_json(res)
    if not res.get("ok"):
        raise typer.Exit(code=1)


@models_app.command("set-role")
def models_set_role(
    role: str,
    target: str,
    local: bool = typer.Option(False, "--local"),
) -> None:
    if role not in ALL_ROLES:
        raise typer.BadParameter(f"Unknown role {role!r}. Valid: {', '.join(ALL_ROLES)}")
    with _build_client(local=local) as client:
        routing = client.get_routing()
        existing = routing.get(role) or {"primary": target, "fallbacks": []}
        routing[role] = RoleRouteConfig(
            primary=target,
            fallbacks=list(existing.get("fallbacks") or []),
        ).model_dump(mode="json")
        updated = client.update_routing(routing)
    _echo_json(updated)


@config_app.command("show")
def config_show(
    json_out: bool = typer.Option(True, "--json/--pretty"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        cfg = client.get_config()
    if json_out:
        _echo_json(cfg)
    else:
        Console().print(Panel(escape(json.dumps(cfg, indent=2, ensure_ascii=False)), title="Config"))


@config_app.command("set")
def config_set(key: str, value: str) -> None:
    """Set a dotted config value in MOONLIGHT_HOME/config.toml (e.g. runtime.default_mode auto)."""
    paths = MoonlightPaths.from_env()
    cfg = load_config(paths=paths, readonly=False)
    data = cfg.model_dump(mode="json")
    parts = key.split(".")
    cursor: Any = data
    for part in parts[:-1]:
        if not isinstance(cursor, dict) or part not in cursor:
            raise typer.BadParameter(f"Unknown config key path: {key}")
        cursor = cursor[part]
    leaf = parts[-1]
    if not isinstance(cursor, dict) or leaf not in cursor:
        raise typer.BadParameter(f"Unknown config key: {key}")

    parsed_val: Any = value
    if value.lower() in {"true", "false"}:
        parsed_val = value.lower() == "true"
    else:
        try:
            parsed_val = int(value)
        except ValueError:
            try:
                parsed_val = float(value)
            except ValueError:
                parsed_val = value
    cursor[leaf] = parsed_val
    updated = type(cfg)(**data)
    save_config(updated, paths=paths)
    _echo_json({key: parsed_val, "saved": True})


@config_app.command("import-env")
def config_import_env(local: bool = typer.Option(False, "--local")) -> None:
    with _build_client(local=local) as client:
        res = client.import_env_providers()
    _echo_json(res)


# ------------------------------------------------------------------
# Knowledge Base & Memory & Self-Evolution
# ------------------------------------------------------------------


@kb_app.command("list")
def kb_list(
    mount: str | None = typer.Option(None, "--mount"),
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        mounts = client.list_kb_mounts()
        idx = client.get_kb_index(mount=mount)
    if json_out:
        _echo_json({"mounts": mounts, **idx})
    else:
        notes = idx.get("notes", [])
        typer.echo(f"Mount: {idx.get('mount')} ({len(notes)} notes)")
        for n in notes[:40]:
            typer.echo(f"- {n.get('path')} :: {n.get('title')}")


@kb_app.command("search")
def kb_search(
    query: str,
    mount: str | None = typer.Option(None, "--mount"),
    top_k: int = typer.Option(10, "--top-k"),
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        res = client.search_kb(query, mount=mount, top_k=top_k)
    if json_out:
        _echo_json(res)
    else:
        _print_rich(format_kb_hits(res.get("hits", []), mode=str(res.get("mode", ""))))


@kb_app.command("reindex")
def kb_reindex(
    mount: str | None = typer.Option(None, "--mount"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        res = client.reindex_kb(mount=mount)
    _echo_json(res)


@kb_app.command("daily")
def kb_daily(
    entry: str,
    section: str = typer.Option("done", "--section"),
    date: str | None = typer.Option(None, "--date"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        res = client.append_kb_daily(entry, section=section, date=date)
    _echo_json(res)


@memory_app.command("list")
def memory_list(
    layer: str | None = typer.Option(None, "--layer"),
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        mems = client.list_memories(layer=layer)
    if json_out:
        _echo_json(mems)
    else:
        _print_rich(format_memories_table(mems))


@memory_app.command("search")
def memory_search(
    query: str,
    layer: str | None = typer.Option(None, "--layer"),
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        mems = client.list_memories(layer=layer, query=query)
    if json_out:
        _echo_json(mems)
    else:
        _print_rich(format_memories_table(mems))


@memory_app.command("add")
def memory_add(
    title: str,
    content: str,
    layer: str = typer.Option("episodic", "--layer"),
    cwd: str = typer.Option("", "--cwd"),
    pin: bool = typer.Option(False, "--pin"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        rec = client.add_memory(
            title=title,
            content=content,
            layer=layer,
            scope_cwd=cwd,
            pinned=pin,
        )
    _echo_json(rec)


@memory_app.command("edit")
def memory_edit(
    memory_id: str,
    title: str | None = typer.Option(None, "--title"),
    content: str | None = typer.Option(None, "--content"),
    layer: str | None = typer.Option(None, "--layer"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    patch: dict[str, Any] = {}
    if title is not None:
        patch["title"] = title
    if content is not None:
        patch["content"] = content
    if layer is not None:
        patch["layer"] = layer
    with _build_client(local=local) as client:
        rec = client.update_memory(memory_id, **patch)
    _echo_json(rec)


@memory_app.command("pin")
def memory_pin(
    memory_id: str,
    unpin: bool = typer.Option(False, "--unpin"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        rec = client.update_memory(memory_id, pinned=not unpin)
    _echo_json(rec)


@memory_app.command("delete")
def memory_delete(memory_id: str, local: bool = typer.Option(False, "--local")) -> None:
    with _build_client(local=local) as client:
        res = client.delete_memory(memory_id)
    _echo_json(res)


@evolve_app.command("reflect")
def evolve_reflect(
    session_id: str,
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        res = client.trigger_reflect(session_id)
    if json_out:
        _echo_json(res)
    else:
        _print_rich(format_proposals_table(res.get("proposals") or []))


@evolve_app.command("skill")
def evolve_skill(
    skill_name: str,
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        res = client.trigger_skill_opt(skill_name)
    if json_out:
        _echo_json(res)
    else:
        prop = res.get("proposal")
        _print_rich(format_proposals_table([prop] if prop else []))


@evolve_app.command("rsi")
def evolve_rsi(
    project: str = typer.Argument("default"),
    mode: str = typer.Option("rsi", "--mode"),
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        res = client.trigger_rsi(project=project, mode=mode)
    if json_out:
        _echo_json(res)
    else:
        prop = res.get("proposal")
        _print_rich(format_proposals_table([prop] if prop else []))


@evolve_app.command("history")
def evolve_history(
    tier: str | None = typer.Option(None, "--tier"),
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    with _build_client(local=local) as client:
        props = client.list_proposals(tier=tier)
    if json_out:
        _echo_json(props)
    else:
        _print_rich(format_proposals_table(props))


@evolve_app.command("approve")
def evolve_approve(proposal_id: str, local: bool = typer.Option(False, "--local")) -> None:
    with _build_client(local=local) as client:
        res = client.act_on_proposal(proposal_id, "approve")
    _echo_json(res)


@evolve_app.command("reject")
def evolve_reject(proposal_id: str, local: bool = typer.Option(False, "--local")) -> None:
    with _build_client(local=local) as client:
        res = client.act_on_proposal(proposal_id, "reject")
    _echo_json(res)


@evolve_app.command("rollback")
def evolve_rollback(proposal_id: str, local: bool = typer.Option(False, "--local")) -> None:
    with _build_client(local=local) as client:
        res = client.act_on_proposal(proposal_id, "rollback")
    _echo_json(res)


# ------------------------------------------------------------------
# Scheduled Automations
# ------------------------------------------------------------------


@automation_app.command("list")
def automation_list(
    enabled_only: bool = typer.Option(False, "--enabled-only"),
    json_out: bool = typer.Option(False, "--json"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    """List scheduled automations and scheduler status."""
    with _build_client(local=local) as client:
        data = client.list_automations(enabled_only=enabled_only)
    if json_out:
        _echo_json(data)
        return
    items = data.get("automations") or []
    if not items:
        typer.echo("No automations configured yet. Use `moonlight automation create ...` or the Web UI.")
        return
    for item in items:
        status_flag = "ON " if item.get("enabled") else "OFF"
        typer.echo(
            f"[{status_flag}] {item['id'][:8]}  {item['name']}  "
            f"({item.get('schedule_label') or item.get('cron_expr')})  "
            f"action={item['action_kind']}  runs={item.get('run_count', 0)}  "
            f"next={item.get('next_run_at') or '-'}"
        )


@automation_app.command("create")
def automation_create(
    name: str = typer.Option(..., "--name", "-n", help="Automation name"),
    prompt: str = typer.Option("", "--prompt", "-p", help="Prompt or instruction"),
    cron: str = typer.Option("", "--cron", help="5-field cron expression (e.g. '0 9 * * *')"),
    every_minutes: int | None = typer.Option(None, "--every-minutes", help="Repeat every N minutes"),
    run_at: str | None = typer.Option(None, "--run-at", help="One-time ISO datetime (e.g. '2027-01-02T20:00:00')"),
    action: str = typer.Option("agent_prompt", "--action", help="agent_prompt | cli_dispatch | capability_check"),
    cli_name: str = typer.Option("", "--cli", help="CLI name when --action cli_dispatch"),
    cwd: str = typer.Option(".", "--cwd", help="Workspace directory"),
    mode: str = typer.Option("plan", "--mode", help="Permission mode: plan | accept-edits | auto"),
    engine: str = typer.Option("deepagents", "--engine", help="Engine: deepagents | native"),
    reuse_session: bool = typer.Option(False, "--reuse-session", help="Reuse the same session across runs"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    """Create a new scheduled automation."""
    if run_at:
        schedule_kind = "once"
    elif every_minutes is not None:
        schedule_kind = "interval"
    else:
        schedule_kind = "cron"
        if not cron.strip():
            typer.echo("Provide one of --cron, --every-minutes, or --run-at", err=True)
            raise typer.Exit(code=2)

    payload = {
        "name": name,
        "schedule_kind": schedule_kind,
        "cron_expr": cron,
        "interval_minutes": every_minutes,
        "run_at": run_at,
        "action_kind": action,
        "prompt": prompt,
        "cli_name": cli_name,
        "cwd": str(Path(cwd).expanduser().resolve()),
        "mode": mode,
        "engine": engine,
        "reuse_session": reuse_session,
    }
    with _build_client(local=local) as client:
        res = client.create_automation(payload)
    _echo_json(res)


@automation_app.command("run")
def automation_run(
    automation_id: str,
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for execution to complete"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    """Manually trigger an automation immediately."""
    with _build_client(local=local) as client:
        res = client.run_automation(automation_id, wait=wait)
    _echo_json(res)


@automation_app.command("toggle")
def automation_toggle(
    automation_id: str,
    enable: bool = typer.Option(True, "--enable/--disable"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    """Enable or pause an automation."""
    with _build_client(local=local) as client:
        res = client.update_automation(automation_id, {"enabled": enable})
    _echo_json(res)


@automation_app.command("runs")
def automation_runs(
    automation_id: str,
    limit: int = typer.Option(20, "--limit"),
    local: bool = typer.Option(False, "--local"),
) -> None:
    """Show execution history for an automation."""
    with _build_client(local=local) as client:
        runs = client.list_automation_runs(automation_id, limit=limit)
    _echo_json(runs)


@automation_app.command("delete")
def automation_delete(
    automation_id: str,
    local: bool = typer.Option(False, "--local"),
) -> None:
    """Delete an automation."""
    with _build_client(local=local) as client:
        res = client.delete_automation(automation_id)
    _echo_json(res)


# ------------------------------------------------------------------
# MCP Stdio Server
# ------------------------------------------------------------------


@app.command("mcp")
def cmd_mcp() -> None:
    """Expose Moonlight tools and CLI dispatch over MCP stdio."""
    from moonlight.dispatch.mcp_bridge import run_mcp_stdio_server
    from moonlight.dispatch.runner import TaskRunner
    from moonlight.events import EventBus
    from moonlight.storage.db import Storage
    from moonlight.tools.registry import build_default_registry

    paths = MoonlightPaths.from_env()
    cfg = load_config(paths=paths, readonly=False)
    storage = Storage(paths.db_path)
    bus = EventBus()
    runner = TaskRunner(storage, bus, config=cfg, paths=paths)
    registry = build_default_registry(storage=storage, config=cfg, paths=paths, task_runner=runner)
    try:
        run_mcp_stdio_server(runner=runner, tool_registry=registry)
    finally:
        storage.close()


def main() -> None:
    app()


if __name__ == "__main__":
    main()
