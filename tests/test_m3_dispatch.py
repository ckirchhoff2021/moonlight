"""M3 External CLI Dispatch, Parsers, TaskRunner, MCP Bridge, and Dispatch Tools tests."""

from __future__ import annotations

import asyncio
import json
import os
import signal
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from moonlight.config import (
    DEFAULT_OBSIDIAN_VAULT_ID,
    MoonlightConfig,
    MoonlightPaths,
    ensure_home_dirs,
)
from moonlight.dispatch import (
    BUILTIN_ADAPTERS,
    CLIRegistry,
    MCPBridge,
    TaskRunner,
    build_mcp_server,
    extract_artifacts_from_json,
    extract_artifacts_from_text,
    infer_mime_and_kind,
    parse_cli_mention,
    parse_media_cli_json,
    parse_ndjson_line,
    parse_text_progress_line,
)
from moonlight.events import EventBus, EventType, MoonlightEvent
from moonlight.storage.db import Storage
from moonlight.tools.dispatch_tools import build_dispatch_tools
from moonlight.tools.registry import ToolRegistry, build_default_registry


class _FakeStreamReader:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    async def readline(self) -> bytes:
        if self._lines:
            return self._lines.pop(0)
        return b""


class _FakeProcess:
    """Mock asyncio.subprocess.Process supporting SIGINT->SIGTERM->SIGKILL escalation tests."""

    def __init__(
        self,
        *,
        stdout_lines: list[bytes] | None = None,
        stderr_lines: list[bytes] | None = None,
        returncode: int = 0,
        ignore_sigint: bool = False,
        ignore_sigterm: bool = False,
        block_until_killed: bool = False,
    ) -> None:
        self.stdout = _FakeStreamReader(stdout_lines or [])
        self.stderr = _FakeStreamReader(stderr_lines or [])
        self._final_returncode = returncode
        self.returncode: int | None = None
        self._ignore_sigint = ignore_sigint
        self._ignore_sigterm = ignore_sigterm
        self._block = block_until_killed
        self._done_event = asyncio.Event()
        if not block_until_killed:
            self._done_event.set()
        self.signals_received: list[int] = []

    def send_signal(self, sig: int) -> None:
        self.signals_received.append(sig)
        if sig == signal.SIGINT and not self._ignore_sigint:
            self.returncode = -signal.SIGINT
            self._done_event.set()
        elif sig == signal.SIGTERM and not self._ignore_sigterm:
            self.returncode = -signal.SIGTERM
            self._done_event.set()
        elif sig == signal.SIGKILL:
            self.returncode = -signal.SIGKILL
            self._done_event.set()

    def terminate(self) -> None:
        self.send_signal(signal.SIGTERM)

    def kill(self) -> None:
        self.send_signal(signal.SIGKILL)

    async def wait(self) -> int:
        await self._done_event.wait()
        if self.returncode is None:
            self.returncode = self._final_returncode
        return self.returncode


def test_builtin_adapters_aliases_and_user_clis_toml(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
) -> None:
    ensure_home_dirs(moonlight_paths)
    moonlight_paths.clis_toml.write_text(
        """
[cli.codex]
cost_warning = "Custom warning override"

[cli.custom-lint]
aliases = ["clint"]
binary = "custom-lint"
category = "quality"
description = "Custom linter CLI"
default_args = ["--check"]
output_format = "text"
requires_approval_in_accept_edits = false
""",
        encoding="utf-8",
    )

    reg = CLIRegistry(paths=moonlight_paths)
    names = {spec.name for spec in reg.list_adapters()}
    assert {a.name for a in BUILTIN_ADAPTERS}.issubset(names)
    assert "custom-lint" in names

    # Exact alias resolutions
    assert reg.resolve_alias("codex-cli") == "codex"
    assert reg.resolve_alias("@codex-cli") == "codex"
    assert reg.resolve_alias("antigravity-cli") == "agy"
    assert reg.resolve_alias("hermes-cli") == "hermes"
    assert reg.resolve_alias("multi-agents") == "mas"
    assert reg.resolve_alias("obsidian-cli") == "obsidian"
    assert reg.resolve_alias("clint") == "custom-lint"
    assert reg.resolve_alias("unknown-tool") is None

    codex_spec = reg.get("codex-cli")
    assert codex_spec is not None
    assert codex_spec.cost_warning == "Custom warning override"

    custom_built = reg.build_command("clint", "src/")
    assert custom_built.cli_name == "custom-lint"
    assert custom_built.argv == ["custom-lint", "--check", "src/"]
    assert custom_built.requires_approval is False


def test_binary_discovery_which_and_fallback_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moonlight_paths: MoonlightPaths,
) -> None:
    fake_home = tmp_path / "fake_home"
    local_bin = fake_home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    fake_agy = local_bin / "agy"
    fake_agy.write_text("#!/bin/sh\necho 'agy 0.9.0'\n", encoding="utf-8")
    os.chmod(fake_agy, 0o755)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("PATH", str(tmp_path / "empty_path"))

    reg = CLIRegistry(paths=moonlight_paths, load_user_config=False)
    discovered = reg.discover_binary("antigravity-cli")
    assert discovered == fake_agy

    probe = reg.probe_cli("agy", probe_version=True)
    assert probe.available is True
    assert probe.version == "agy 0.9.0"
    assert probe.resolved_path == str(fake_agy)


def test_parse_cli_mention_and_command_builders(moonlight_paths: MoonlightPaths) -> None:
    reg = CLIRegistry(paths=moonlight_paths, load_user_config=False)

    # Mention parsing
    m1 = parse_cli_mention("@codex-cli Fix the login test", registry=reg)
    assert m1 is not None
    assert m1.canonical_name == "codex"
    assert m1.prompt_or_args == "Fix the login test"
    assert m1.readonly_hint is False

    m2 = parse_cli_mention("Check @file and then @obsidian-cli search query='RL'", registry=reg)
    assert m2 is not None
    assert m2.canonical_name == "obsidian"
    assert m2.readonly_hint is True
    assert "search" in m2.prompt_or_args

    assert parse_cli_mention("email me@codex.com for details", registry=reg) is None
    assert parse_cli_mention("@file moonlight/config.py", registry=reg) is None

    # Command builders
    c_media = reg.build_command("media-cli", "image --prompt 'sunset'", binary_path="/bin/media-cli")
    assert c_media.argv == ["/bin/media-cli", "image", "--prompt", "sunset", "--json"]
    assert c_media.output_format == "json"
    assert c_media.readonly is False
    assert c_media.requires_approval is True

    c_media_ro = reg.build_command("media-cli", ["capabilities", "--json"], binary_path="/bin/media-cli")
    assert c_media_ro.argv == ["/bin/media-cli", "capabilities", "--json"]
    assert c_media_ro.readonly is True
    assert c_media_ro.requires_approval is False

    c_codex_exec = reg.build_command("codex", "Add unit tests", binary_path="/bin/codex")
    assert c_codex_exec.argv == ["/bin/codex", "exec", "Add unit tests"]
    assert c_codex_exec.requires_approval is True

    c_codex_rev = reg.build_command("codex-cli", "review --base main", binary_path="/bin/codex")
    assert c_codex_rev.argv == ["/bin/codex", "review", "--base", "main"]
    assert c_codex_rev.readonly is True

    c_agy = reg.build_command(
        "antigravity-cli",
        "Inspect runtime",
        binary_path="/bin/agy",
        mode="plan",
        model="gemini-2.5-pro",
    )
    assert c_agy.argv == [
        "/bin/agy",
        "-p",
        "Inspect runtime",
        "--output-format",
        "stream-json",
        "--mode",
        "plan",
        "--model",
        "gemini-2.5-pro",
    ]
    assert c_agy.output_format == "ndjson"

    c_hermes = reg.build_command("hermes-cli", "Summarize logs", binary_path="/bin/hermes")
    assert c_hermes.argv == [
        "/bin/hermes",
        "chat",
        "-q",
        "Summarize logs",
        "--oneshot",
        "--format",
        "stream-json",
    ]
    assert c_hermes.output_format == "ndjson"

    c_mas_run = reg.build_command("mas", "Compare frameworks", binary_path="/bin/mas")
    assert c_mas_run.argv == ["/bin/mas", "run", "--goal", "Compare frameworks"]

    c_mas_auto = reg.build_command("multi-agents", "Build report", binary_path="/bin/mas", autonomous=True)
    assert c_mas_auto.argv == ["/bin/mas", "auto", "--goal", "Build report"]

    c_obs_ro = reg.build_command("obsidian", 'search query="GRPO"', binary_path="/bin/obsidian")
    assert c_obs_ro.argv[0:2] == ["/bin/obsidian", f"vault={DEFAULT_OBSIDIAN_VAULT_ID}"]
    assert c_obs_ro.readonly is True
    assert c_obs_ro.requires_approval is False
    assert "KnowledgeEngine" in c_obs_ro.fallback_note

    c_obs_wr = reg.build_command(
        "obsidian-cli", 'move path="a.md" to="b.md"', binary_path="/bin/obsidian"
    )
    assert c_obs_wr.readonly is False
    assert c_obs_wr.requires_approval is True


def test_parsers_media_json_ndjson_text_and_artifacts(tmp_path: Path) -> None:
    outputs_root = tmp_path / "outputs"
    cwd = tmp_path / "workspace"
    outputs_root.mkdir()
    cwd.mkdir()

    # media-cli JSON parsing
    img_path = outputs_root / "images" / "cat.png"
    vid_path = outputs_root / "videos" / "clip.mp4"
    media_stdout = json.dumps(
        {
            "ok": True,
            "command": "image",
            "summary": "Generated cat image",
            "artifacts": [
                {"path": str(img_path), "title": "Cat"},
            ],
            "data": {"video_path": str(vid_path)},
        }
    )
    parsed = parse_media_cli_json(media_stdout, base_cwd=cwd, outputs_root=outputs_root)
    assert parsed.ok is True
    assert parsed.summary == "Generated cat image"
    paths_by_kind = {a.kind: (a.path, a.mime_type) for a in parsed.artifacts}
    assert paths_by_kind["image"] == (str(img_path.resolve()), "image/png")
    assert paths_by_kind["video"] == (str(vid_path.resolve()), "video/mp4")

    # NDJSON parsing (agy / hermes)
    c_think = parse_ndjson_line('{"type":"thinking.delta","delta":"Checking tests..."}', "agy")
    assert c_think is not None and c_think.stream_type == "thinking" and "Checking" in c_think.thinking

    c_tool = parse_ndjson_line('{"type":"tool_call","tool_name":"read_file","status":"running"}', "agy")
    assert c_tool is not None and c_tool.stream_type == "tool" and c_tool.tool_name == "read_file"

    c_text = parse_ndjson_line('{"event":"assistant.delta","delta":"Hello world"}', "hermes")
    assert c_text is not None and c_text.stream_type == "text" and c_text.text == "Hello world"

    c_res = parse_ndjson_line('{"type":"result","result":"All checks passed"}', "hermes")
    assert c_res is not None and c_res.stream_type == "result" and c_res.is_final is True

    # Plain text progress
    c_plain = parse_text_progress_line("Step 1/3 complete\n")
    assert c_plain.stream_type == "text" and c_plain.text == "Step 1/3 complete"

    # Regex artifact extraction respecting outputs_root / cwd
    outside_path = tmp_path / "elsewhere" / "secret.png"
    report_path = cwd / "reports" / "summary.html"
    audio_path = outputs_root / "tts" / "voice.wav"
    text_blob = (
        f"Saved report to {report_path}\n"
        f"Audio written: {audio_path}\n"
        f"Ignored external: {outside_path}\n"
    )
    extracted = extract_artifacts_from_text(text_blob, base_cwd=cwd, outputs_root=outputs_root)
    extracted_paths = {a.path: (a.kind, a.mime_type) for a in extracted}
    assert str(report_path.resolve()) in extracted_paths
    assert extracted_paths[str(report_path.resolve())] == ("html", "text/html")
    assert str(audio_path.resolve()) in extracted_paths
    assert extracted_paths[str(audio_path.resolve())] == ("audio", "audio/wav")
    assert str(outside_path.resolve()) not in extracted_paths

    assert infer_mime_and_kind("out.mp3") == ("audio", "audio/mpeg")


def test_extract_artifacts_path_containment(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
) -> None:
    outputs_root = tmp_path / "outputs"
    cwd = tmp_path / "workspace"
    outside_dir = tmp_path / "outside"
    outputs_root.mkdir()
    cwd.mkdir()
    outside_dir.mkdir()

    moonlight_paths.home.mkdir(parents=True, exist_ok=True)
    moonlight_paths.env_file.write_text("OPENAI_API_KEY=sk-test-123456\n", encoding="utf-8")

    allowed_img = outputs_root / "ok.png"
    allowed_doc = cwd / "notes.md"
    outside_img = outside_dir / "escape.png"
    symlink_escape = cwd / "symlink_escape.png"
    symlink_escape.symlink_to(outside_img)

    payload = {
        "artifacts": [
            {"path": str(allowed_img), "title": "Valid"},
            {"path": str(allowed_doc), "title": "Workspace Doc"},
            {"path": "/etc/passwd", "title": "System Passwd"},
            {"path": str(moonlight_paths.env_file), "title": "Secret Env"},
            {"path": str(outside_img), "title": "Outside Root"},
            {"path": str(symlink_escape), "title": "Symlink Escape"},
        ],
        "data": {
            "image_path": "../../etc/passwd",
            "output_path": str(outputs_root / "sub" / "valid2.png"),
        },
    }

    # Even if base_cwd were tmp_path (parent of moonlight_home), .env and /etc/passwd MUST be blocked
    extracted = extract_artifacts_from_json(
        payload, base_cwd=tmp_path, outputs_root=outputs_root
    )
    extracted_paths = {a.path for a in extracted}
    assert os.path.realpath(allowed_img) in extracted_paths
    assert os.path.realpath("/etc/passwd") not in extracted_paths
    assert os.path.realpath(moonlight_paths.env_file) not in extracted_paths

    # Strict containment when base_cwd=cwd (excludes outside_dir and symlink escape)
    strict_extracted = extract_artifacts_from_json(
        payload, base_cwd=cwd, outputs_root=outputs_root
    )
    strict_paths = {a.path for a in strict_extracted}
    assert os.path.realpath(allowed_img) in strict_paths
    assert os.path.realpath(allowed_doc) in strict_paths
    assert os.path.realpath(outputs_root / "sub" / "valid2.png") in strict_paths
    assert os.path.realpath(outside_img) not in strict_paths
    assert os.path.realpath(symlink_escape) not in strict_paths
    assert os.path.realpath(moonlight_paths.env_file) not in strict_paths
    assert os.path.realpath("/etc/passwd") not in strict_paths


def test_task_runner_execution_logging_redaction_and_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moonlight_paths: MoonlightPaths,
    storage: Storage,
) -> None:
    secret_key = "sk-runner-super-secret-12345"
    monkeypatch.setenv("OPENAI_API_KEY", secret_key)

    outputs_root = tmp_path / "outputs"
    outputs_root.mkdir()
    img_out = outputs_root / "render.png"

    cfg = MoonlightConfig(outputs_root=outputs_root)
    bus = EventBus()
    events: list[MoonlightEvent] = []
    bus.add_listener(events.append)

    runner = TaskRunner(storage=storage, event_bus=bus, config=cfg, paths=moonlight_paths)
    sess = storage.create_session(title="Dispatch test", cwd=str(tmp_path))

    media_payload = json.dumps(
        {
            "ok": True,
            "command": "image",
            "summary": f"Generated with {secret_key}",
            "artifacts": [{"path": str(img_out), "title": "Render"}],
        }
    )
    fake_proc = _FakeProcess(
        stdout_lines=[media_payload.encode("utf-8") + b"\n"],
        stderr_lines=[f"debug token={secret_key}\n".encode()],
        returncode=0,
    )

    async def fake_exec(*argv: Any, **kwargs: Any) -> _FakeProcess:
        return fake_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def _run() -> None:
        task = await runner.submit(
            cli_name="media-cli",
            prompt_or_args=f"image --prompt 'cat' --key {secret_key}",
            cwd=tmp_path,
            session_id=sess.id,
            background=False,
        )
        assert task.status == "succeeded"
        assert task.exit_code == 0
        assert secret_key not in task.summary
        assert secret_key not in json.dumps(task.command)
        assert len(task.artifacts) == 1
        assert task.artifacts[0]["path"] == str(img_out.resolve())

        log_path = Path(task.stdout_log_path)
        assert log_path.is_file()
        log_text = log_path.read_text(encoding="utf-8")
        assert secret_key not in log_text
        assert "***REDACTED***" in log_text

        db_artifacts = storage.list_artifacts(task_id=task.id)
        assert len(db_artifacts) == 1
        assert db_artifacts[0].mime_type == "image/png"

        ev_types = [e.type for e in events]
        assert EventType.DISPATCH_TASK_CREATED in ev_types
        assert EventType.DISPATCH_TASK_PROGRESS in ev_types
        assert EventType.ARTIFACT_CREATED in ev_types
        assert EventType.DISPATCH_TASK_COMPLETED in ev_types

    asyncio.run(_run())


def test_task_runner_graceful_cancellation_escalation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moonlight_paths: MoonlightPaths,
    storage: Storage,
) -> None:
    cfg = MoonlightConfig(outputs_root=tmp_path / "outputs")
    bus = EventBus()
    runner = TaskRunner(storage=storage, event_bus=bus, config=cfg, paths=moonlight_paths)

    stubborn_proc = _FakeProcess(
        stdout_lines=[b'{"type":"text.delta","delta":"working..."}\n'],
        ignore_sigint=True,
        ignore_sigterm=True,
        block_until_killed=True,
    )

    async def fake_exec(*argv: Any, **kwargs: Any) -> _FakeProcess:
        return stubborn_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def _run() -> None:
        task = await runner.submit(
            cli_name="agy",
            prompt_or_args="Long running task",
            cwd=tmp_path,
            background=True,
        )
        # Wait briefly until subprocess is registered
        for _ in range(20):
            if task.id in runner._active_procs:
                break
            await asyncio.sleep(0.01)
        assert task.id in runner._active_procs

        cancelled = await runner.cancel(task.id, step_timeout_sec=0.05)
        assert cancelled is not None
        assert cancelled.status == "cancelled"
        assert stubborn_proc.signals_received == [
            signal.SIGINT,
            signal.SIGTERM,
            signal.SIGKILL,
        ]

    asyncio.run(_run())


def test_task_runner_immediate_prespawn_and_midspawn_cancel_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moonlight_paths: MoonlightPaths,
    storage: Storage,
) -> None:
    cfg = MoonlightConfig(outputs_root=tmp_path / "outputs")
    bus = EventBus()
    runner = TaskRunner(storage=storage, event_bus=bus, config=cfg, paths=moonlight_paths)

    spawn_entered = asyncio.Event()
    allow_spawn_finish = asyncio.Event()
    spawned_proc = _FakeProcess(
        stdout_lines=[b"should not succeed\n"],
        returncode=0,
        block_until_killed=False,
    )

    async def slow_exec(*argv: Any, **kwargs: Any) -> _FakeProcess:
        spawn_entered.set()
        await allow_spawn_finish.wait()
        return spawned_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", slow_exec)

    async def _run() -> None:
        # 1. Mid-spawn race: cancel() called while create_subprocess_exec is awaiting
        submit_coro = runner.submit(
            cli_name="codex",
            prompt_or_args="Run task",
            cwd=tmp_path,
            background=True,
        )
        # Wait until slow_exec is actively awaiting before completing submit/cancel
        task_record = await submit_coro
        await spawn_entered.wait()
        assert task_record.id not in runner._active_procs

        cancel_task_fut = asyncio.create_task(
            runner.cancel(task_record.id, step_timeout_sec=0.1)
        )
        await asyncio.sleep(0.01)
        allow_spawn_finish.set()

        cancelled = await cancel_task_fut
        assert cancelled is not None
        assert cancelled.status == "cancelled"
        assert signal.SIGINT in spawned_proc.signals_received

        # 2. Immediate submit(background=True) -> cancel() before subprocess spawns
        spawn_called = False

        async def fast_yielding_exec(*argv: Any, **kwargs: Any) -> _FakeProcess:
            nonlocal spawn_called
            spawn_called = True
            return _FakeProcess(returncode=0)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fast_yielding_exec)

        # Pre-cancel before _execute_task enters create_subprocess_exec
        runner._cancelled_ids.add("pre_cancel_01")
        t_pre = await runner.submit(
            cli_name="codex",
            prompt_or_args="Never spawn",
            cwd=tmp_path,
            background=False,
            task_id="pre_cancel_01",
        )
        assert t_pre.status == "cancelled"
        assert spawn_called is False

        # 3. Immediate background submit followed directly by cancel() while exec yields
        async def yielding_exec(*argv: Any, **kwargs: Any) -> _FakeProcess:
            await asyncio.sleep(0.02)
            return _FakeProcess(returncode=0)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", yielding_exec)
        t_bg = await runner.submit(
            cli_name="codex",
            prompt_or_args="Quick race",
            cwd=tmp_path,
            background=True,
        )
        cancelled_bg = await runner.cancel(t_bg.id, step_timeout_sec=0.1)
        assert cancelled_bg is not None
        assert cancelled_bg.status == "cancelled"

    asyncio.run(_run())


def test_task_runner_obsidian_closed_fallback_and_spawn_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moonlight_paths: MoonlightPaths,
    storage: Storage,
) -> None:
    cfg = MoonlightConfig(outputs_root=tmp_path / "outputs")
    bus = EventBus()
    runner = TaskRunner(storage=storage, event_bus=bus, config=cfg, paths=moonlight_paths)

    obs_proc = _FakeProcess(
        stderr_lines=[b"Error: Obsidian is not running (connection refused)\n"],
        returncode=1,
    )

    async def fake_obs_exec(*argv: Any, **kwargs: Any) -> _FakeProcess:
        return obs_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_obs_exec)

    async def _run() -> None:
        t1 = await runner.submit(
            cli_name="obsidian",
            prompt_or_args='search query="GRPO"',
            cwd=tmp_path,
        )
        assert t1.status == "failed"
        assert "KnowledgeEngine" in t1.summary

        async def missing_exec(*argv: Any, **kwargs: Any) -> _FakeProcess:
            raise FileNotFoundError("No such binary")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", missing_exec)
        t2 = await runner.submit(
            cli_name="codex",
            prompt_or_args="fix bug",
            cwd=tmp_path,
        )
        assert t2.status == "failed"
        assert "Failed to launch codex" in t2.summary

    asyncio.run(_run())


def test_mcp_bridge_client_and_server(
    tmp_path: Path,
    moonlight_paths: MoonlightPaths,
    storage: Storage,
) -> None:
    captured_params: list[Any] = []

    class _FakeSession:
        async def list_tools(self) -> Any:
            tool = MagicMock()
            tool.name = "generate_image"
            tool.description = "Generate an image"
            tool.input_schema = {"type": "object", "properties": {"prompt": {"type": "string"}}}
            res = MagicMock()
            res.tools = [tool]
            return res

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
            text_item = MagicMock()
            text_item.type = "text"
            text_item.text = json.dumps({"ok": True, "tool": name, "args": arguments})
            res = MagicMock()
            res.is_error = False
            res.structured_content = {"ok": True, "tool": name}
            res.content = [text_item]
            return res

    @asynccontextmanager
    async def fake_transport(params: Any):
        captured_params.append(params)
        yield ("read_stream", "write_stream")

    @asynccontextmanager
    async def fake_session(read_s: Any, write_s: Any):
        yield _FakeSession()

    bridge = MCPBridge(
        paths=moonlight_paths,
        transport_factory=fake_transport,
        session_factory=fake_session,
    )

    async def _run() -> None:
        tools = await bridge.list_cli_tools("media-cli")
        assert len(tools) == 1
        assert tools[0]["name"] == "generate_image"
        assert captured_params[0].args == ["mcp"]

        call_res = await bridge.call_cli_tool("media-cli", "generate_image", {"prompt": "moon"})
        assert call_res["ok"] is True
        assert call_res["structured_content"]["tool"] == "generate_image"

    asyncio.run(_run())

    # Server construction + tool_registry merging
    bus = EventBus()
    runner = TaskRunner(storage=storage, event_bus=bus, paths=moonlight_paths)
    reg = ToolRegistry()
    reg.register_many(build_dispatch_tools(runner, runner.adapters))
    server = build_mcp_server(runner=runner, adapters=runner.adapters, tool_registry=reg)

    async def _check_server() -> None:
        server_tools = {t.name for t in await server.list_tools()}
        assert {
            "list_local_clis",
            "get_capabilities_summary",
            "dispatch_cli_task",
            "get_task_status",
            "cancel_task",
        }.issubset(server_tools)

    asyncio.run(_check_server())


def test_dispatch_tools_and_registry_integration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    moonlight_paths: MoonlightPaths,
    storage: Storage,
) -> None:
    bus = EventBus()
    runner = TaskRunner(storage=storage, event_bus=bus, paths=moonlight_paths)

    fake_proc = _FakeProcess(
        stdout_lines=[b"Codex task completed\n"],
        returncode=0,
    )

    async def fake_exec(*argv: Any, **kwargs: Any) -> _FakeProcess:
        return fake_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    registry = ToolRegistry()
    registry.register_many(build_dispatch_tools(runner, runner.adapters))
    assert "list_local_clis" in registry
    assert "dispatch_cli_task" in registry
    assert "get_task_status" in registry
    assert "cancel_task" in registry

    # Also verify build_default_registry discovers moonlight.tools.dispatch_tools automatically
    default_reg = build_default_registry(runner=runner, adapters=runner.adapters, storage=storage)
    assert "dispatch_cli_task" in default_reg

    async def _run() -> None:
        list_out = json.loads(await registry.execute("list_local_clis", {"probe_version": False}))
        assert list_out["ok"] is True
        assert list_out["count"] >= 6

        disp_out = json.loads(
            await registry.execute(
                "dispatch_cli_task",
                {"cli_name": "codex-cli", "prompt_or_args": "Run tests", "cwd": str(tmp_path)},
            )
        )
        assert disp_out["ok"] is True
        task_id = disp_out["task"]["id"]
        assert disp_out["task"]["cli_name"] == "codex"
        assert disp_out["task"]["status"] == "succeeded"

        status_out = json.loads(await registry.execute("get_task_status", {"task_id": task_id}))
        assert status_out["ok"] is True
        assert status_out["task"]["id"] == task_id

        missing_out = json.loads(await registry.execute("cancel_task", {"task_id": "nonexistent"}))
        assert missing_out["ok"] is False

    asyncio.run(_run())
