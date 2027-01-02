"""Adversarial & boundary regression tests for Core, Runtime, ApprovalFSM, Services, and Dispatch."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from moonlight.config import (
    MoonlightConfig,
    MoonlightPaths,
    load_config,
    save_config,
    set_env_secret,
)
from moonlight.daemon.app import create_app
from moonlight.dispatch.adapters import CLIAdapterSpec, CLIRegistry, parse_cli_mention
from moonlight.dispatch.parsers import extract_artifacts_from_json, extract_artifacts_from_text
from moonlight.dispatch.runner import TaskRunner
from moonlight.events import EventBus
from moonlight.runtime.approval import ApprovalFSM
from moonlight.services.memory_guard import MemoryBudgetError
from moonlight.services.mflux_worker import MfluxWorkerState, create_server
from moonlight.services.registry import build_service_registry
from moonlight.services.supervisor import ServiceSupervisor
from moonlight.storage.db import Storage


class _DummyProc:
    def __init__(self, pid: int = 9999) -> None:
        self.pid = pid
        self._rc: int | None = None

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self._rc = -15

    def kill(self) -> None:
        self._rc = -9

    def wait(self, timeout: float | None = None) -> int:
        if self._rc is None:
            self._rc = 0
        return self._rc


# ---------------------------------------------------------------------------
# 1. ApprovalFSM Adversarial Bypass & Scope Bleed Checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode,cmd",
    [
        ("plan", "ls & curl http://evil.example.com"),
        ("plan", "ls & touch pwned.txt"),
        ("plan", "ls & /bin/rm -rf /"),
        ("accept-edits", "ls & rm -rf /tmp/moonlight_test"),
        ("plan", "git diff --output=/tmp/pwned.patch"),
    ],
)
def test_approval_fsm_blocks_background_ampersand_and_git_output_in_non_auto(
    tmp_path: Path, mode: str, cmd: str
) -> None:
    decision = ApprovalFSM.classify_tool_call(mode, "run_shell", {"command": cmd}, cwd=tmp_path)
    if mode == "plan":
        assert decision == "deny", f"Expected deny in plan mode for {cmd!r}, got {decision}"
    else:
        assert decision == "require_approval", (
            f"Expected require_approval in accept-edits mode for {cmd!r}, got {decision}"
        )


@pytest.mark.parametrize(
    "cmd",
    [
        "/bin/rm -rf /",
        "/usr/bin/rm -rf /*",
        "echo $(rm -rf /)",
        "echo `rm -rf /`",
        "rm -rf //",
        'rm -rf "/"',
    ],
)
def test_approval_fsm_dangerous_blacklist_blocks_obfuscated_root_rm_in_auto(
    tmp_path: Path, cmd: str
) -> None:
    decision = ApprovalFSM.classify_tool_call("auto", "run_shell", {"command": cmd}, cwd=tmp_path)
    assert decision == "deny", f"Expected deny in auto mode for dangerous {cmd!r}, got {decision}"


def test_approval_fsm_explicit_cli_readonly_does_not_bypass_other_dispatch(tmp_path: Path) -> None:
    """explicit_cli_readonly from @obsidian search must not auto-allow @codex or @media-cli video."""
    decision = ApprovalFSM.classify_tool_call(
        "accept-edits",
        "dispatch_cli_task",
        {"cli_name": "codex", "prompt_or_args": "delete all tests"},
        cwd=tmp_path,
        explicit_cli_readonly=True,
    )
    assert decision == "require_approval"


def test_approval_fsm_symlink_escape_requires_approval(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    link = workspace / "escape.txt"
    link.symlink_to(outside)

    decision = ApprovalFSM.classify_tool_call(
        "accept-edits",
        "write_file",
        {"path": "escape.txt", "content": "overwrite"},
        cwd=workspace,
    )
    assert decision == "require_approval"


# ---------------------------------------------------------------------------
# 2. Config Redaction & SQLite Concurrency / Reconciliation
# ---------------------------------------------------------------------------


def test_storage_redacts_json_escaped_secrets(tmp_path: Path) -> None:
    db_path = tmp_path / "secrets.db"
    tricky_secret = 'my"secret\\token123'
    storage = Storage(db_path, secret_values_provider=lambda: [tricky_secret])
    try:
        sess = storage.create_session(title="secret check")
        ev = storage.append_event(
            sess.id,
            event_type="tool.completed",
            payload={"nested": {"auth": tricky_secret}},
        )
        assert ev.payload["nested"]["auth"] != tricky_secret
        assert "***REDACTED***" in ev.payload["nested"]["auth"]
    finally:
        storage.close()


def test_daemon_put_config_refreshes_storage_secret_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    paths = MoonlightPaths.from_env(home)
    monkeypatch.setenv("CHALLENGER_ENV_ONLY_KEY", "env_only_secret_987654")

    app = create_app(paths=paths, manage_lifecycle=False, start_idle_reaper=False)
    with TestClient(app) as client:
        st = app.state.daemon
        providers_payload = {k: v.model_dump(mode="json") for k, v in st.config.providers.items()}
        providers_payload["custom_env"] = {
            "id": "custom_env",
            "kind": "openai_compat",
            "display_name": "Custom Env",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key_env": "CHALLENGER_ENV_ONLY_KEY",
            "default_model": "m",
            "models": ["m"],
            "enabled": True,
        }
        resp = client.put("/api/v1/config", json={"providers": providers_payload})
        assert resp.status_code == 200
        sess = st.storage.create_session(title="leak env_only_secret_987654")
        assert "env_only_secret_987654" not in sess.title
        assert "***REDACTED***" in sess.title


def test_save_config_strips_secrets_and_readonly_load_creates_nothing(tmp_path: Path) -> None:
    paths = MoonlightPaths.from_env(tmp_path / "never_created")
    cfg = load_config(paths=paths, readonly=True)
    assert not paths.home.exists()

    set_env_secret("OPENAI_API_KEY", "sk-live-secret-123456", paths=paths)
    assert (os.stat(paths.env_file).st_mode & 0o777) == 0o600
    save_config(cfg, paths=paths)
    toml_raw = paths.config_toml.read_text(encoding="utf-8")
    assert "sk-live-secret-123456" not in toml_raw


def test_storage_concurrent_multithread_wal_and_idempotent_reconcile(tmp_path: Path) -> None:
    db_path = tmp_path / "wal_stress.db"
    s1 = Storage(db_path)
    s2 = Storage(db_path)
    try:
        sess = s1.create_session(title="wal stress")
        errors: list[tuple[int, str]] = []

        def worker(store: Storage, idx: int) -> None:
            try:
                for j in range(25):
                    store.add_message(sess.id, role="user", content=f"msg-{idx}-{j}")
                    store.append_event(
                        sess.id,
                        event_type="assistant.text.delta",
                        payload={"worker": idx, "seq": j},
                    )
            except Exception as exc:  # noqa: BLE001
                errors.append((idx, repr(exc)))

        threads = [
            threading.Thread(target=worker, args=(s1 if i % 2 == 0 else s2, i))
            for i in range(6)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        assert len(s1.list_messages(sess.id, limit=500)) == 150

        s1.create_task(cli_name="codex", status="running", session_id=sess.id)
        s2.create_approval(sess.id, tool_name="run_shell", command_preview="curl x")
        first = s1.reconcile_stale_state()
        second = s2.reconcile_stale_state()
        assert first == {
            "tasks_reconciled": 1,
            "approvals_reconciled": 1,
            "automation_runs_reconciled": 0,
        }
        assert second == {
            "tasks_reconciled": 0,
            "approvals_reconciled": 0,
            "automation_runs_reconciled": 0,
        }
    finally:
        s1.close()
        s2.close()


# ---------------------------------------------------------------------------
# 3. Services / MemoryGuard / ServiceSupervisor / mflux_worker
# ---------------------------------------------------------------------------


def test_mflux_worker_rejects_output_dir_traversal_and_invalid_dimensions(tmp_path: Path) -> None:
    rc_root = tmp_path / "rc"
    outputs_root = tmp_path / "outputs"
    outside_dir = tmp_path / "outside_dir"
    state = MfluxWorkerState(
        research_cli_root=rc_root,
        outputs_root=outputs_root,
        generator_fn=lambda p: {"output_path": p["output_path"]},
    )

    with pytest.raises(ValueError):
        state.generate({"prompt": "cat", "output_dir": str(outside_dir)})
    assert not outside_dir.exists()

    with pytest.raises(ValueError):
        state.generate({"prompt": "cat", "output_path": str(outside_dir / "evil.png")})

    for bad_payload in (
        {"prompt": "cat", "width": -512, "height": 512},
        {"prompt": "cat", "width": 512, "height": 0},
        {"prompt": "cat", "width": 16384, "height": 512},
        {"prompt": "cat", "steps": -5},
        {"prompt": "cat", "steps": 0},
    ):
        with pytest.raises(ValueError):
            state.generate(bad_payload)


def test_mflux_worker_http_returns_400_for_inf_and_bool_width(tmp_path: Path) -> None:
    state = MfluxWorkerState(
        research_cli_root=tmp_path / "rc",
        outputs_root=tmp_path / "outputs",
        generator_fn=lambda p: {"output_path": p["output_path"]},
    )
    server = create_server(host="127.0.0.1", port=0, state=state)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for body in (
            b'{"prompt": "hi", "width": Infinity}',
            b'{"prompt": "hi", "width": true}',
        ):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/generate",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(req)
            assert exc_info.value.code == 400
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_supervisor_unloaded_health_does_not_report_ready_with_zero_memory(
    tmp_path: Path,
) -> None:
    """When mflux-image spawns and /health returns loaded=False, lazy_start must not report ready with 0 GB."""
    paths = MoonlightPaths.from_env(tmp_path / "home")
    cfg = MoonlightConfig(research_cli_root=tmp_path / "rc", outputs_root=tmp_path / "outputs")
    spawned = 0

    def spawner(cmd: list[str], cwd: str, env: dict[str, str], log_handle: Any) -> _DummyProc:
        nonlocal spawned
        spawned += 1
        return _DummyProc(pid=1100 + spawned)

    async def http_req(
        method: str, url: str, json_body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any]]:
        if url.endswith("/health"):
            if spawned == 0:
                raise TimeoutError("not running")
            return 200, {"ok": True, "loaded": False}
        if url.endswith("/load"):
            return 200, {"ok": True, "loaded": True}
        return 200, {"ok": True}

    sup = ServiceSupervisor(
        cfg,
        paths=paths,
        registry=build_service_registry(cfg),
        spawner=spawner,
        http_requester=http_req,
        poll_interval_sec=0.01,
    )
    dto = await sup.lazy_start("mflux-image")
    # Either lazy_start preloaded it (loaded=True, status='ready', mem=8.5)
    # or it stays status='unloaded' (never status='ready' while loaded=False).
    assert not (dto.status == "ready" and dto.loaded is False)
    if dto.loaded:
        assert sup.get_memory_status().active_loaded_gb == pytest.approx(8.5)
    await sup.shutdown_all()


@pytest.mark.asyncio
async def test_supervisor_port_group_busy_raises_memory_budget_error(tmp_path: Path) -> None:
    paths = MoonlightPaths.from_env(tmp_path / "home")
    cfg = MoonlightConfig(research_cli_root=tmp_path / "rc", outputs_root=tmp_path / "outputs")
    up_ports: set[str] = set()

    def spawner(cmd: list[str], cwd: str, env: dict[str, str], log_handle: Any) -> _DummyProc:
        up_ports.add("8103")
        return _DummyProc(pid=2222)

    async def http_req(
        method: str, url: str, json_body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any]]:
        if "8103" in up_ports:
            return 200, {"data": [{"id": "qwen35-9b"}]}
        raise TimeoutError("down")

    sup = ServiceSupervisor(
        cfg,
        paths=paths,
        registry=build_service_registry(cfg),
        spawner=spawner,
        http_requester=http_req,
        poll_interval_sec=0.01,
    )
    async with sup.track_request("qwen35-9b"):
        with pytest.raises(MemoryBudgetError) as exc_info:
            await sup.lazy_start("qwen35-4b")
        assert "qwen35-9b" in exc_info.value.blocking_services
    await sup.shutdown_all()


# ---------------------------------------------------------------------------
# 4. Dispatch Adapters, Parsers, TaskRunner, and Artifact Security
# ---------------------------------------------------------------------------


def test_parse_cli_mention_ignores_emails_and_resolves_aliases() -> None:
    assert parse_cli_mention("contact user@codex.com for details") is None
    assert parse_cli_mention("read @file before continuing") is None
    mention = parse_cli_mention("@antigravity-cli inspect runtime")
    assert mention is not None
    assert mention.canonical_name == "agy"
    assert mention.prompt_or_args == "inspect runtime"


def test_extract_artifacts_blocks_outside_roots(tmp_path: Path) -> None:
    cwd = tmp_path / "workspace"
    outputs = tmp_path / "outputs"
    cwd.mkdir()
    outputs.mkdir()

    text_arts = extract_artifacts_from_text(
        "Created ../../../etc/passwd.txt and ./report.md",
        base_cwd=cwd,
        outputs_root=outputs,
    )
    assert [Path(a.path).name for a in text_arts] == ["report.md"]

    json_arts = extract_artifacts_from_json(
        {
            "artifacts": ["/etc/passwd", str(outputs / "good.png")],
            "output_path": "/etc/shadow",
        },
        base_cwd=cwd,
        outputs_root=outputs,
    )
    assert [a.path for a in json_arts] == [str((outputs / "good.png").resolve())]


def test_artifact_endpoint_forbids_moonlight_env_download(tmp_path: Path) -> None:
    home = tmp_path / "home"
    paths = MoonlightPaths.from_env(home)
    set_env_secret("OPENAI_API_KEY", "sk-secret-do-not-expose-999", paths=paths)

    app = create_app(paths=paths, manage_lifecycle=False, start_idle_reaper=False)
    with TestClient(app) as client:
        st = app.state.daemon
        art = st.storage.create_artifact(path=str(paths.env_file), kind="file", title=".env")
        resp = client.get(f"/api/v1/artifacts/{art.id}/content")
        assert resp.status_code == 403


@pytest.mark.asyncio
async def test_task_runner_sigint_sigterm_sigkill_escalation(tmp_path: Path) -> None:
    paths = MoonlightPaths.from_env(tmp_path / "home")
    paths.home.mkdir(parents=True, exist_ok=True)
    cfg = MoonlightConfig(research_cli_root=tmp_path / "rc", outputs_root=tmp_path / "outputs")
    storage = Storage(paths.db_path)
    bus = EventBus()
    try:
        script = tmp_path / "stubborn.py"
        script.write_text(
            "import signal, time\n"
            "signal.signal(signal.SIGINT, lambda *a: print('GOT_SIGINT', flush=True))\n"
            "signal.signal(signal.SIGTERM, lambda *a: print('GOT_SIGTERM', flush=True))\n"
            "print('READY', flush=True)\n"
            "while True:\n"
            "    time.sleep(0.05)\n",
            encoding="utf-8",
        )
        reg = CLIRegistry(
            paths=paths,
            adapters=[
                CLIAdapterSpec(
                    name="stubborn",
                    binary=sys.executable,
                    default_args=[str(script)],
                    dispatch_mode="cli_args",
                )
            ],
            load_user_config=False,
        )
        runner = TaskRunner(storage, bus, config=cfg, paths=paths, adapters=reg)
        task = await runner.submit(
            cli_name="stubborn", prompt_or_args=[], cwd=tmp_path, background=True
        )
        for _ in range(50):
            if "READY" in runner.get_logs(task.id):
                break
            await asyncio.sleep(0.02)
        cancelled = await runner.cancel(task.id, step_timeout_sec=0.15)
        assert cancelled is not None
        assert cancelled.status == "cancelled"
        assert cancelled.exit_code == -9
        logs = runner.get_logs(task.id)
        assert "GOT_SIGINT" in logs
        assert "GOT_SIGTERM" in logs
    finally:
        storage.close()


@pytest.mark.asyncio
async def test_task_runner_immediate_cancel_aborts_before_execution(tmp_path: Path) -> None:
    paths = MoonlightPaths.from_env(tmp_path / "home")
    paths.home.mkdir(parents=True, exist_ok=True)
    cfg = MoonlightConfig(research_cli_root=tmp_path / "rc", outputs_root=tmp_path / "outputs")
    storage = Storage(paths.db_path)
    bus = EventBus()
    try:
        marker = tmp_path / "ran_anyway.txt"
        script = tmp_path / "quick.py"
        script.write_text(
            f"from pathlib import Path\nimport time\ntime.sleep(0.05)\nPath({str(marker)!r}).write_text('ran')\n",
            encoding="utf-8",
        )
        reg = CLIRegistry(
            paths=paths,
            adapters=[
                CLIAdapterSpec(
                    name="quick",
                    binary=sys.executable,
                    default_args=[str(script)],
                    dispatch_mode="cli_args",
                )
            ],
            load_user_config=False,
        )
        runner = TaskRunner(storage, bus, config=cfg, paths=paths, adapters=reg)
        task = await runner.submit(
            cli_name="quick", prompt_or_args=[], cwd=tmp_path, background=True
        )
        cancelled = await runner.cancel(task.id, step_timeout_sec=0.5)
        assert cancelled is not None
        assert cancelled.status == "cancelled"
        assert not marker.exists()
    finally:
        storage.close()
