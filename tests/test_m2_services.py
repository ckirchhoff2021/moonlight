"""Tests for Wave 2B: M2 Service Registry, mflux_worker, MemoryGuard, ServiceSupervisor, and Offline Tools."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from moonlight.config import MoonlightConfig, MoonlightPaths
from moonlight.events import EventBus, EventType, MoonlightEvent
from moonlight.services.memory_guard import (
    ActiveServiceUsage,
    MemoryBudgetError,
    MemoryGuard,
)
from moonlight.services.mflux_worker import MfluxWorkerState, create_server
from moonlight.services.registry import SERVICE_ORDER, build_service_registry
from moonlight.services.supervisor import ServiceSupervisor
from moonlight.tools.offline import (
    build_offline_tools,
    build_tools,
    local_embed,
    local_forecast,
    local_image_gen,
    local_stt,
    local_tts,
)
from moonlight.tools.registry import ToolRegistry, ToolSpec


class _FakeProcess:
    def __init__(self, pid: int = 4242, rc: int | None = None) -> None:
        self.pid = pid
        self._rc = rc
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self.terminated = True
        self._rc = 0

    def kill(self) -> None:
        self.killed = True
        self._rc = -9

    def wait(self, timeout: float | None = None) -> int:
        if self._rc is None:
            self._rc = 0
        return self._rc


def _make_config(tmp_path: Path, budget_gb: float = 16.0) -> tuple[MoonlightConfig, MoonlightPaths]:
    rc_root = tmp_path / "research-cli"
    rc_root.mkdir(parents=True, exist_ok=True)
    paths = MoonlightPaths.from_env(tmp_path / "moonlight_home")
    cfg = MoonlightConfig(
        research_cli_root=rc_root,
        outputs_root=rc_root / "outputs",
    )
    cfg.memory_budget.local_models_memory_budget_gb = budget_gb
    return cfg, paths


# ---------------------------------------------------------------------------
# 1. Service Registry
# ---------------------------------------------------------------------------


def test_registry_all_7_services_ports_venvs_and_health_urls(tmp_path: Path) -> None:
    rc_root = tmp_path / "research-cli"
    optiq_bin = rc_root / ".venv-optiq" / "bin" / "optiq"
    optiq_bin.parent.mkdir(parents=True, exist_ok=True)
    optiq_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=rc_root / "outputs")
    reg = build_service_registry(cfg, repo_root=tmp_path / "moonlight_repo")

    assert list(reg.keys()) == list(SERVICE_ORDER)
    assert len(reg) == 7

    expected = {
        "qwen35-9b": (8103, ".venv-optiq", "heavy", "llm-8103", 7.5, 15, "http://127.0.0.1:8103/v1/models", False),
        "qwen35-4b": (8103, ".venv-optiq", "medium", "llm-8103", 3.8, 15, "http://127.0.0.1:8103/v1/models", False),
        "mflux-image": (8105, ".venv-mflux", "heavy", None, 8.5, 10, "http://127.0.0.1:8105/health", True),
        "embedding": (8104, ".venv", "light", None, 1.5, 30, "http://127.0.0.1:8104/health", True),
        "stt": (8101, ".venv-tts", "light", None, 1.0, 30, "http://127.0.0.1:8101/health", True),
        "tts": (8102, ".venv-cosyvoice", "light", None, 1.8, 20, "http://127.0.0.1:8102/health", True),
        "timeseries": (8000, ".venv", "medium", None, 2.5, 20, "http://127.0.0.1:8000/health", False),
    }

    for sid, (port, venv, tier, pg, mem, idle, hurl, unload) in expected.items():
        spec = reg[sid]
        assert spec.port == port
        assert spec.venv == venv
        assert spec.python_bin == rc_root / venv / "bin" / "python"
        assert spec.tier == tier
        assert spec.port_group == pg
        assert spec.est_memory_gb == mem
        assert spec.idle_unload_minutes == idle
        assert spec.health_url == hurl
        assert spec.supports_unload is unload

    assert "--backend" in reg["qwen35-9b"].cmd
    assert "optiq" in reg["qwen35-9b"].cmd
    assert "--mtp" in reg["qwen35-9b"].cmd
    assert "servers.embedding_server" in reg["embedding"].cmd
    assert "servers.stt_server" in reg["stt"].cmd
    assert "servers.tts_server" in reg["tts"].cmd
    assert "servers.main" in reg["timeseries"].cmd
    assert "moonlight.services.mflux_worker" in reg["mflux-image"].cmd
    assert str(tmp_path / "moonlight_repo") in reg["mflux-image"].extra_env["PYTHONPATH"]


def test_registry_qwen_falls_back_to_mlx_lm_when_optiq_missing(tmp_path: Path) -> None:
    rc_root = tmp_path / "research-cli"
    (rc_root / ".venv-optiq" / "bin").mkdir(parents=True, exist_ok=True)
    # No `optiq` binary inside .venv-optiq/bin
    cfg = MoonlightConfig(research_cli_root=rc_root, outputs_root=rc_root / "outputs")
    reg = build_service_registry(cfg)

    assert "mlx-lm" in reg["qwen35-9b"].cmd
    assert "optiq" not in reg["qwen35-9b"].cmd
    assert "mlx-lm" in reg["qwen35-4b"].cmd


# ---------------------------------------------------------------------------
# 2. Standalone stdlib mflux_worker.py
# ---------------------------------------------------------------------------


def test_mflux_worker_has_zero_heavy_imports() -> None:
    """Verify mflux_worker can be imported cleanly with only stdlib (no fastapi/uvicorn/psutil/httpx)."""
    repo_root = Path(__file__).resolve().parents[1]
    script = (
        "import sys; "
        "import moonlight.services.mflux_worker as mw; "
        "banned = [m for m in ('fastapi', 'uvicorn', 'pydantic', 'httpx', 'psutil') if m in sys.modules]; "
        "assert not banned, f'Unexpected heavy imports: {banned}'; "
        "print('CLEAN')"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_root)
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    assert "CLEAN" in proc.stdout


def test_mflux_worker_http_endpoints_mocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rc_root = tmp_path / "research-cli"
    outputs_root = rc_root / "outputs"
    model_dir = rc_root / "checkpoints" / "Qwen-Image-2.1-mflux-q4"
    model_dir.mkdir(parents=True, exist_ok=True)

    unload_calls: list[Any] = []
    gen_calls: list[dict[str, Any]] = []

    def fake_loader(path: Path) -> dict[str, str]:
        return {"mock_model": str(path)}

    def fake_unloader(instance: Any) -> None:
        unload_calls.append(instance)

    def fake_generator(params: dict[str, Any]) -> dict[str, Any]:
        gen_calls.append(params)
        out_path = Path(params["output_path"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"\x89PNG\r\n\x1a\nmock")
        return {
            "output_path": str(out_path),
            "width": params["width"],
            "height": params["height"],
            "steps": params["steps"],
            "seed": params["seed"],
            "elapsed_sec": 0.12,
        }

    state = MfluxWorkerState(
        research_cli_root=rc_root,
        outputs_root=outputs_root,
        model_path=model_dir,
        loader_fn=fake_loader,
        unloader_fn=fake_unloader,
        generator_fn=fake_generator,
    )
    server = create_server(host="127.0.0.1", port=0, state=state)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _req(
        method: str,
        path: str,
        body: dict[str, Any] | bytes | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if isinstance(body, (bytes, bytearray)):
            data: bytes | None = bytes(body)
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
        else:
            data = None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    try:
        code, health = _req("GET", "/health")
        assert code == 200
        assert health["ok"] is True
        assert health["service"] == "mflux-image"
        assert health["loaded"] is False

        code, load_res = _req("POST", "/load", {})
        assert code == 200
        assert load_res["loaded"] is True
        assert os.environ.get("HF_HUB_OFFLINE") == "1"
        assert os.environ.get("TRANSFORMERS_OFFLINE") == "1"

        code, bad_res = _req("POST", "/generate", {"prompt": "   "})
        assert code == 400
        assert bad_res["ok"] is False

        # Gate 2 validation: NaN / Infinity JSON constants -> 400 (never 500)
        for bad_json in (
            b'{"prompt": "cat", "guidance": NaN}',
            b'{"prompt": "cat", "guidance": Infinity}',
            b'{"prompt": "cat", "guidance": -Infinity}',
        ):
            code, err_res = _req("POST", "/generate", bad_json)
            assert code == 400
            assert err_res["ok"] is False

        # Gate 2 validation: bool in numeric fields, out-of-range width/height/steps -> 400
        for bad_payload in (
            {"prompt": "cat", "width": True},
            {"prompt": "cat", "steps": False},
            {"prompt": "cat", "guidance": True},
            {"prompt": "cat", "width": -512},
            {"prompt": "cat", "width": 0},
            {"prompt": "cat", "width": 16384},
            {"prompt": "cat", "height": 4096},
            {"prompt": "cat", "steps": 0},
            {"prompt": "cat", "steps": 101},
        ):
            code, err_res = _req("POST", "/generate", bad_payload)
            assert code == 400, f"Expected 400 for {bad_payload}, got {code}: {err_res}"
            assert err_res["ok"] is False

        # Gate 2 path containment: reject .. traversal and paths outside outputs_root
        outside_file = tmp_path / "outside.png"
        for bad_path_payload in (
            {"prompt": "cat", "output_path": str(outside_file)},
            {"prompt": "cat", "output_path": "../escape.png"},
            {"prompt": "cat", "output_dir": str(tmp_path / "outside_dir")},
            {"prompt": "cat", "output_dir": "../../escape_dir"},
        ):
            code, err_res = _req("POST", "/generate", bad_path_payload)
            assert code in (400, 403), f"Expected 400/403 for {bad_path_payload}, got {code}"
            assert err_res["ok"] is False

        code, gen_res = _req(
            "POST",
            "/generate",
            {"prompt": "一只橘猫", "preset": "fast", "seed": 42},
        )
        assert code == 200
        assert gen_res["ok"] is True
        assert gen_res["width"] == 512
        assert gen_res["height"] == 512
        assert gen_res["steps"] == 16
        assert gen_res["seed"] == 42
        out_file = Path(gen_res["output_path"])
        assert out_file.is_file()
        assert str(outputs_root / "17_AI图像工作室" / "generated") in str(out_file)

        code, unload_res = _req("POST", "/unload", {})
        assert code == 200
        assert unload_res["loaded"] is False
        assert len(unload_calls) == 1

        code, health_after = _req("GET", "/health")
        assert code == 200
        assert health_after["loaded"] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


# ---------------------------------------------------------------------------
# 3. MemoryGuard (32GB Budget, Port-Group Mutex, LRU Eviction)
# ---------------------------------------------------------------------------


def test_memory_guard_port_group_mutex_and_busy_error(tmp_path: Path) -> None:
    cfg, _ = _make_config(tmp_path, budget_gb=16.0)
    reg = build_service_registry(cfg)
    guard = MemoryGuard(
        budget_gb=16.0,
        vm_provider=lambda: SimpleNamespace(
            total=32 * 1024**3,
            available=18 * 1024**3,
            used=14 * 1024**3,
            percent=43.8,
        ),
    )

    mem = guard.get_system_memory(active_loaded_gb=7.5)
    assert mem.total_gb == 32.0
    assert mem.budget_gb == 16.0
    assert mem.active_loaded_gb == 7.5
    assert mem.remaining_budget_gb == 8.5

    idle_9b = ActiveServiceUsage("qwen35-9b", reg["qwen35-9b"], "ready", True, 0, 100.0)
    plan = guard.plan_evictions(reg["qwen35-4b"], [idle_9b])
    assert len(plan.actions) == 1
    assert plan.actions[0].service_id == "qwen35-9b"
    assert plan.actions[0].action == "stop"
    assert plan.actions[0].reason == "port_group_mutex"

    busy_9b = ActiveServiceUsage("qwen35-9b", reg["qwen35-9b"], "ready", True, 1, 100.0)
    with pytest.raises(MemoryBudgetError) as exc_info:
        guard.plan_evictions(reg["qwen35-4b"], [busy_9b])
    assert "qwen35-9b" in exc_info.value.blocking_services


def test_memory_guard_lru_eviction_prefers_heavy_and_blocks_busy(tmp_path: Path) -> None:
    cfg, _ = _make_config(tmp_path, budget_gb=16.0)
    reg = build_service_registry(cfg)
    guard = MemoryGuard(budget_gb=16.0)

    # Active: qwen35-9b (7.5, heavy, t=200), timeseries (2.5, medium, t=100), stt (1.0, light, t=50)
    # Total active = 11.0 GB. Starting mflux-image (+8.5 GB) => 19.5 > 16.0.
    # Even though stt is oldest (t=50), heavy qwen35-9b (7.5 GB) MUST be evicted first!
    # After evicting qwen35-9b, 11.0 - 7.5 + 8.5 = 12.0 <= 16.0.
    usages = [
        ActiveServiceUsage("stt", reg["stt"], "ready", True, 0, 50.0),
        ActiveServiceUsage("timeseries", reg["timeseries"], "ready", True, 0, 100.0),
        ActiveServiceUsage("qwen35-9b", reg["qwen35-9b"], "ready", True, 0, 200.0),
    ]
    plan = guard.plan_evictions(reg["mflux-image"], usages)
    assert [a.service_id for a in plan.actions] == ["qwen35-9b"]
    assert plan.actions[0].action == "stop"
    assert plan.actions[0].reason == "memory_budget"
    assert plan.projected_gb == 12.0

    # When qwen35-9b is busy and remaining idle services aren't enough (11.0 - 3.5 + 8.5 = 16.0 fits,
    # so make timeseries busy too or add tts 1.8 GB):
    busy_usages = [
        ActiveServiceUsage("stt", reg["stt"], "ready", True, 0, 50.0),
        ActiveServiceUsage("tts", reg["tts"], "ready", True, 1, 80.0),  # busy 1.8
        ActiveServiceUsage("timeseries", reg["timeseries"], "ready", True, 1, 100.0),  # busy 2.5
        ActiveServiceUsage("qwen35-9b", reg["qwen35-9b"], "ready", True, 1, 200.0),  # busy 7.5
    ]
    with pytest.raises(MemoryBudgetError) as exc_info:
        guard.plan_evictions(reg["mflux-image"], busy_usages)
    assert "qwen35-9b" in exc_info.value.blocking_services


# ---------------------------------------------------------------------------
# 4. ServiceSupervisor (lazy_start, polling, events, logs, idle reaper)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_supervisor_lazy_start_polls_health_logs_and_emits_events(tmp_path: Path) -> None:
    cfg, paths = _make_config(tmp_path, budget_gb=16.0)
    bus = EventBus()
    events: list[MoonlightEvent] = []
    bus.add_listener(events.append)

    spawn_records: list[dict[str, Any]] = []
    probe_counts: dict[str, int] = {}
    unload_calls: list[str] = []

    def fake_spawner(cmd: list[str], cwd: str, env: dict[str, str], log_handle: Any) -> _FakeProcess:
        spawn_records.append({"cmd": cmd, "cwd": cwd, "env": env})
        log_handle.write(f"spawned: {' '.join(cmd)}\n")
        log_handle.flush()
        return _FakeProcess(pid=1000 + len(spawn_records))

    async def fake_http(
        method: str, url: str, json_body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any]]:
        if method == "GET":
            count = probe_counts.get(url, 0) + 1
            probe_counts[url] = count
            # First call (pre-spawn check) + 2nd call (starting poll) fail; 3rd call succeeds
            if count < 3:
                return 503, {"ok": False}
            if url.endswith("/v1/models"):
                return 200, {"data": [{"id": "Qwen3.5-9B-OptiQ-4bit"}]}
            return 200, {"ok": True, "loaded": True}
        if method == "POST" and url.endswith("/unload"):
            unload_calls.append(url)
            return 200, {"ok": True, "loaded": False}
        return 200, {"ok": True}

    clock = {"now": 1000.0}
    sup = ServiceSupervisor(
        cfg,
        paths=paths,
        event_bus=bus,
        spawner=fake_spawner,
        http_requester=fake_http,
        time_fn=lambda: clock["now"],
        poll_interval_sec=0.005,
    )

    # Start qwen35-9b -> polls http://127.0.0.1:8103/v1/models
    dto_9b = await sup.lazy_start("qwen35-9b")
    assert dto_9b.status == "ready"
    assert dto_9b.loaded is True
    assert dto_9b.pid == 1001
    assert probe_counts["http://127.0.0.1:8103/v1/models"] >= 3
    assert spawn_records[0]["cwd"] == str(cfg.research_cli_root)
    assert "spawned:" in sup.get_logs("qwen35-9b")

    status_events = [e for e in events if e.type == EventType.SERVICE_STATUS_CHANGED]
    assert any(e.data["service_id"] == "qwen35-9b" and e.data["status"] == "ready" for e in status_events)

    # Start mflux-image (+8.5 GB) with qwen35-9b (7.5 GB) + stt (1.0 GB):
    # First start stt (total 8.5 <= 16.0), then start mflux-image (8.5 + 8.5 = 17.0 > 16.0)
    # -> evicts heavy qwen35-9b automatically!
    await sup.lazy_start("stt")
    dto_mflux = await sup.lazy_start("mflux-image")
    assert dto_mflux.status == "ready"
    assert sup.get_service("qwen35-9b").status == "stopped"
    assert sup.get_service("stt").status == "ready"

    # Advance clock by 12 minutes (> 10m idle for mflux-image, < 30m idle for stt)
    clock["now"] += 12 * 60.0
    reaped = await sup.reap_idle_once()
    assert reaped == ["mflux-image"]
    assert sup.get_service("mflux-image").status == "unloaded"
    assert sup.get_service("mflux-image").loaded is False
    assert "http://127.0.0.1:8105/unload" in unload_calls
    assert sup.get_service("stt").status == "ready"

    await sup.shutdown_all()


@pytest.mark.asyncio
async def test_supervisor_concurrent_lazy_start_spawns_once(tmp_path: Path) -> None:
    cfg, paths = _make_config(tmp_path)
    spawn_count = 0
    is_up = False

    def fake_spawner(cmd: list[str], cwd: str, env: dict[str, str], log_handle: Any) -> _FakeProcess:
        nonlocal spawn_count, is_up
        spawn_count += 1
        is_up = True
        return _FakeProcess(pid=2001)

    async def fake_http(
        method: str, url: str, json_body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any]]:
        if is_up:
            return 200, {"ok": True, "loaded": True}
        return 503, {}

    sup = ServiceSupervisor(
        cfg,
        paths=paths,
        spawner=fake_spawner,
        http_requester=fake_http,
        poll_interval_sec=0.005,
    )

    r1, r2 = await asyncio.gather(sup.lazy_start("stt"), sup.lazy_start("stt"))
    assert r1.status == "ready"
    assert r2.status == "ready"
    assert spawn_count == 1
    await sup.shutdown_all()


@pytest.mark.asyncio
async def test_supervisor_external_unloaded_status_and_preload_eviction(tmp_path: Path) -> None:
    cfg, paths = _make_config(tmp_path, budget_gb=16.0)
    mflux_loaded = {"val": False}
    qwen_running = {"val": False}
    load_calls: list[str] = []

    def fake_spawner(cmd: list[str], cwd: str, env: dict[str, str], log_handle: Any) -> _FakeProcess:
        if "8103" in cmd:
            qwen_running["val"] = True
        return _FakeProcess(pid=5001)

    async def fake_http(
        method: str, url: str, json_body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any]]:
        if method == "GET" and url == "http://127.0.0.1:8103/v1/models":
            if qwen_running["val"]:
                return 200, {"data": [{"id": "Qwen3.5-9B-OptiQ-4bit"}]}
            return 503, {}
        if method == "GET" and url == "http://127.0.0.1:8105/health":
            # Simulate an already-running external mflux worker with loaded=False
            return 200, {"ok": True, "service": "mflux-image", "loaded": mflux_loaded["val"]}
        if method == "POST" and url == "http://127.0.0.1:8105/load":
            load_calls.append(url)
            mflux_loaded["val"] = True
            return 200, {"ok": True, "loaded": True}
        return 503, {}

    sup = ServiceSupervisor(
        cfg,
        paths=paths,
        spawner=fake_spawner,
        http_requester=fake_http,
        poll_interval_sec=0.005,
    )

    # Start qwen35-9b (7.5 GB)
    dto_9b = await sup.start("qwen35-9b")
    assert dto_9b.status == "ready"
    assert sup.get_memory_status().active_loaded_gb == 7.5

    # Attach to external mflux-image with preload=False while /health reports loaded=False
    # -> must reflect status="unloaded", loaded=False, and 0 GB added to MemoryGuard!
    dto_mflux_unloaded = await sup.start("mflux-image", preload=False)
    assert dto_mflux_unloaded.status == "unloaded"
    assert dto_mflux_unloaded.loaded is False
    assert sup.get_memory_status().active_loaded_gb == 7.5
    assert load_calls == []

    # Simulate external mflux stopped/unattached again, then attach with preload=True:
    # 7.5 (qwen35-9b) + 8.5 (mflux) = 16.0 <= 16.0; reduce budget to 12.0 to force eviction!
    sup.memory_guard.budget_gb = 12.0
    sup._entries["mflux-image"].status = "stopped"
    sup._entries["mflux-image"].loaded = False

    dto_mflux_preloaded = await sup.start("mflux-image", preload=True)
    assert dto_mflux_preloaded.status == "ready"
    assert dto_mflux_preloaded.loaded is True
    assert load_calls == ["http://127.0.0.1:8105/load"]
    # qwen35-9b MUST have been evicted before /load ran on the attached external service!
    assert sup.get_service("qwen35-9b").status == "stopped"

    # Also test lazy_start when mflux is externally reset to loaded=False
    mflux_loaded["val"] = False
    sup._entries["mflux-image"].status = "unloaded"
    sup._entries["mflux-image"].loaded = False
    dto_lazy = await sup.lazy_start("mflux-image")
    assert dto_lazy.status == "ready"
    assert dto_lazy.loaded is True
    assert len(load_calls) == 2

    await sup.shutdown_all()


# ---------------------------------------------------------------------------
# 5. Offline Built-in Tools (tools/offline.py)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_offline_tools_all_5_contracts(tmp_path: Path) -> None:
    cfg, paths = _make_config(tmp_path)
    paths.voices_dir.mkdir(parents=True, exist_ok=True)
    audio_sample = tmp_path / "sample.wav"
    audio_sample.write_bytes(b"RIFF\x00\x00\x00\x00WAVEfmt ")

    running_ports: set[int] = set()
    recorded_requests: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_spawner(cmd: list[str], cwd: str, env: dict[str, str], log_handle: Any) -> _FakeProcess:
        for port in (8000, 8101, 8102, 8103, 8104, 8105):
            if str(port) in cmd:
                running_ports.add(port)
        return _FakeProcess(pid=3000 + len(running_ports))

    async def fake_sup_http(
        method: str, url: str, json_body: dict[str, Any] | None, timeout: float
    ) -> tuple[int, dict[str, Any]]:
        for port in running_ports:
            if f":{port}/" in url:
                return 200, {"ok": True, "loaded": True}
        return 503, {}

    sup = ServiceSupervisor(
        cfg,
        paths=paths,
        spawner=fake_spawner,
        http_requester=fake_sup_http,
        poll_interval_sec=0.005,
    )

    def mock_transport_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "http://127.0.0.1:8101/transcribe":
            recorded_requests.append(("POST", url, None))
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "text": "你好，这是参考音频文本",
                    "language": "zh",
                    "emotion": "neutral",
                    "event": "Speech",
                    "elapsed_sec": 0.15,
                },
            )
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        recorded_requests.append((request.method, url, body))
        if url == "http://127.0.0.1:8102/load":
            return httpx.Response(200, json={"ok": True, "model": body["model"], "cached": False})
        if url == "http://127.0.0.1:8102/synthesize":
            out_p = Path(body["output_path"])
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_bytes(b"RIFFmockwav")
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "model": body["model"],
                    "output_path": str(out_p),
                    "sample_rate": 24000,
                    "duration_sec": 2.1,
                    "elapsed_sec": 0.8,
                    "chunks": 1,
                },
            )
        if url == "http://127.0.0.1:8105/generate":
            img_out = cfg.outputs_root / "17_AI图像工作室" / "generated" / "mock.png"
            img_out.parent.mkdir(parents=True, exist_ok=True)
            img_out.write_bytes(b"PNG")
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "output_path": str(img_out),
                    "width": body.get("width", 512),
                    "height": body.get("height", 512),
                    "steps": body.get("steps", 16),
                    "seed": 42,
                    "guidance": 1.0,
                    "elapsed_sec": 1.2,
                },
            )
        if url == "http://127.0.0.1:8104/v1/embeddings":
            vecs = [[0.1, 0.2, 0.3] for _ in body["input"]]
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "model": body["model"],
                    "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)],
                    "usage": {"total_tokens": 6},
                },
            )
        if url == "http://127.0.0.1:8000/timesfm3-mlx/predict":
            return httpx.Response(
                200,
                json={
                    "model": "timesfm-3.0-mlx",
                    "result": {
                        "forecast": [10.5, 11.0, 11.5],
                        "quantiles": [[10.0], [11.0], [12.0]],
                        "quantile_levels": [0.1, 0.5, 0.9],
                    },
                },
            )
        return httpx.Response(404, json={"detail": "not found"})

    transport = httpx.MockTransport(mock_transport_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        # Build tools registry export
        tools = build_offline_tools(sup, cfg, paths, http_client=client)
        assert build_tools is build_offline_tools
        assert all(isinstance(t, ToolSpec) for t in tools)
        assert [t.name for t in tools] == [
            "local_stt",
            "local_tts",
            "local_image_gen",
            "local_embed",
            "local_forecast",
        ]
        reg = ToolRegistry()
        reg.register_many(tools)
        assert "local_stt" in reg
        exec_res = json.loads(
            await reg.execute("local_embed", {"texts": ["a"], "is_query": True})
        )
        assert exec_res["ok"] is True
        assert exec_res["count"] == 1

        # 1. local_stt
        stt_res = await local_stt(str(audio_sample), supervisor=sup, http_client=client)
        assert stt_res["ok"] is True
        assert stt_res["text"] == "你好，这是参考音频文本"
        assert sup.get_service("stt").status == "ready"

        # 2a. local_tts without ref_audio or default.wav -> validation error
        tts_err = await local_tts("你好世界", supervisor=sup, config=cfg, paths=paths, http_client=client)
        assert tts_err["ok"] is False
        assert "default.wav" in tts_err["error"]

        # 2b. local_tts with ref_audio only -> auto-STT fallback for ref_text
        tts_res = await local_tts(
            "欢迎使用 Moonlight 本地语音合成",
            ref_audio=str(audio_sample),
            supervisor=sup,
            config=cfg,
            paths=paths,
            http_client=client,
        )
        assert tts_res["ok"] is True
        assert tts_res["ref_text"] == "你好，这是参考音频文本"
        assert "25_语音实验室" in tts_res["output_path"]
        assert Path(tts_res["output_path"]).is_file()

        # 2c. local_tts with MOONLIGHT_HOME/voices/default.wav + default.txt
        default_wav = paths.voices_dir / "default.wav"
        default_txt = paths.voices_dir / "default.txt"
        default_wav.write_bytes(b"RIFFdefault")
        default_txt.write_text("默认参考文本", encoding="utf-8")
        tts_default = await local_tts(
            "测试默认声音",
            supervisor=sup,
            config=cfg,
            paths=paths,
            http_client=client,
        )
        assert tts_default["ok"] is True
        assert tts_default["ref_text"] == "默认参考文本"

        # 3. local_image_gen
        img_res = await local_image_gen(
            "赛博朋克猫",
            size="512x512",
            preset="fast",
            supervisor=sup,
            http_client=client,
        )
        assert img_res["ok"] is True
        assert img_res["width"] == 512
        assert img_res["height"] == 512

        # 4. local_embed
        emb_res = await local_embed(
            ["hello", "world"],
            is_query=True,
            supervisor=sup,
            http_client=client,
        )
        assert emb_res["ok"] is True
        assert emb_res["count"] == 2
        assert emb_res["dimension"] == 3

        # 5. local_forecast
        fc_res = await local_forecast(
            [1.0, 2.0, 3.0, 4.0],
            horizon=3,
            supervisor=sup,
            http_client=client,
        )
        assert fc_res["ok"] is True
        assert fc_res["forecast"] == [10.5, 11.0, 11.5]

    await sup.shutdown_all()
