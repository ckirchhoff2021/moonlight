"""Local offline inference ServiceSupervisor with lazy start, health polling, and idle reaping."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Literal

import httpx
from pydantic import BaseModel

from moonlight.config import MoonlightConfig, MoonlightPaths, ensure_home_dirs
from moonlight.events import EventBus, EventType, MoonlightEvent
from moonlight.services.memory_guard import (
    ActiveServiceUsage,
    EvictionAction,
    MemoryGuard,
    SystemMemoryStatus,
)
from moonlight.services.registry import (
    SERVICE_ORDER,
    ServiceSpec,
    ServiceTier,
    build_service_registry,
)

ServiceStatus = Literal["stopped", "starting", "ready", "unloaded", "error"]
logger = logging.getLogger(__name__)

ProcessSpawner = Callable[[list[str], str, dict[str, str], Any], Any]
HttpRequester = Callable[
    [str, str, dict[str, Any] | None, float],
    Awaitable[tuple[int, dict[str, Any]]],
]


class ServiceDTO(BaseModel):
    """Public service status payload aligned with SPEC.md §3.11."""

    id: str
    name: str
    category: str
    port: int
    venv: str
    model_name: str
    est_memory_gb: float
    tier: ServiceTier
    status: ServiceStatus
    loaded: bool
    pid: int | None = None
    last_used_at: str | None = None
    idle_unload_minutes: int
    description: str = ""
    port_group: str | None = None
    supports_unload: bool = False
    active_requests: int = 0
    error: str | None = None


@dataclass
class _ServiceEntry:
    spec: ServiceSpec
    status: ServiceStatus = "stopped"
    loaded: bool = False
    pid: int | None = None
    process: Any = None
    log_handle: IO[str] | None = None
    last_used_epoch: float | None = None
    active_requests: int = 0
    error: str | None = None

    def to_dto(self) -> ServiceDTO:
        last_used_iso = (
            datetime.fromtimestamp(self.last_used_epoch, tz=UTC).isoformat()
            if self.last_used_epoch is not None
            else None
        )
        return ServiceDTO(
            id=self.spec.id,
            name=self.spec.name,
            category=self.spec.category,
            port=self.spec.port,
            venv=self.spec.venv,
            model_name=self.spec.model_name,
            est_memory_gb=self.spec.est_memory_gb,
            tier=self.spec.tier,
            status=self.status,
            loaded=self.loaded,
            pid=self.pid,
            last_used_at=last_used_iso,
            idle_unload_minutes=self.spec.idle_unload_minutes,
            description=self.spec.description,
            port_group=self.spec.port_group,
            supports_unload=self.spec.supports_unload,
            active_requests=self.active_requests,
            error=self.error,
        )

    def to_usage(self) -> ActiveServiceUsage:
        return ActiveServiceUsage(
            service_id=self.spec.id,
            spec=self.spec,
            status=self.status,
            loaded=self.loaded,
            active_requests=self.active_requests,
            last_used_at=self.last_used_epoch or 0.0,
        )


def _default_spawner(
    cmd: list[str],
    cwd: str,
    env: dict[str, str],
    log_handle: Any,
) -> subprocess.Popen[str]:
    return subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        text=True,
        close_fds=True,
        start_new_session=True,
    )


async def _default_http_requester(
    method: str,
    url: str,
    json_body: dict[str, Any] | None,
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.request(method, url, json=json_body)
        try:
            payload = resp.json()
            if not isinstance(payload, dict):
                payload = {"data": payload}
        except ValueError:
            payload = {}
        return resp.status_code, payload


class ServiceSupervisor:
    """Manages local offline model service processes, memory budget, and idle unloading."""

    def __init__(
        self,
        config: MoonlightConfig,
        paths: MoonlightPaths | None = None,
        event_bus: EventBus | None = None,
        *,
        registry: dict[str, ServiceSpec] | None = None,
        memory_guard: MemoryGuard | None = None,
        spawner: ProcessSpawner | None = None,
        http_requester: HttpRequester | None = None,
        time_fn: Callable[[], float] | None = None,
        poll_interval_sec: float = 0.25,
    ) -> None:
        self.config = config
        self.paths = paths or MoonlightPaths.from_env()
        self.event_bus = event_bus or EventBus()
        self.registry = registry or build_service_registry(config)
        self.memory_guard = memory_guard or MemoryGuard(
            budget_gb=config.memory_budget.local_models_memory_budget_gb
        )
        self._spawner = spawner or _default_spawner
        self._http_requester = http_requester or _default_http_requester
        self._time_fn = time_fn or time.time
        self._poll_interval_sec = poll_interval_sec

        self._startup_lock = asyncio.Lock()
        self._entries: dict[str, _ServiceEntry] = {
            sid: _ServiceEntry(spec=spec) for sid, spec in self.registry.items()
        }

    def _get_entry(self, service_id: str) -> _ServiceEntry:
        if service_id not in self._entries:
            available = ", ".join(self._entries.keys())
            raise KeyError(f"Unknown service {service_id!r}. Available: {available}")
        return self._entries[service_id]

    def _reconcile_process(self, entry: _ServiceEntry) -> None:
        """Detect if a managed subprocess exited unexpectedly."""
        if entry.process is not None:
            rc = entry.process.poll()
            if rc is not None and entry.status in {"starting", "ready", "unloaded"}:
                entry.pid = None
                entry.loaded = False
                entry.process = None
                self._close_log_handle(entry)
                if rc == 0:
                    entry.status = "stopped"
                    entry.error = None
                else:
                    entry.status = "error"
                    entry.error = f"Process exited unexpectedly with code {rc}"

    @staticmethod
    def _close_log_handle(entry: _ServiceEntry) -> None:
        if entry.log_handle is not None:
            try:
                entry.log_handle.close()
            except OSError as exc:
                logger.debug("Failed closing log handle for %s: %s", entry.spec.id, exc)
            entry.log_handle = None

    def _active_loaded_gb(self) -> float:
        total = 0.0
        for entry in self._entries.values():
            self._reconcile_process(entry)
            if entry.loaded or entry.status == "starting":
                total += entry.spec.est_memory_gb
        return round(total, 2)

    def get_memory_status(self) -> SystemMemoryStatus:
        """Return host RAM telemetry and local model memory budget usage."""
        return self.memory_guard.get_system_memory(active_loaded_gb=self._active_loaded_gb())

    def list_services(self) -> list[ServiceDTO]:
        """Return ordered status DTOs for all registered services."""
        ordered_ids = [sid for sid in SERVICE_ORDER if sid in self._entries]
        for sid in self._entries:
            if sid not in ordered_ids:
                ordered_ids.append(sid)
        result: list[ServiceDTO] = []
        for sid in ordered_ids:
            entry = self._entries[sid]
            self._reconcile_process(entry)
            result.append(entry.to_dto())
        return result

    def get_service(self, service_id: str) -> ServiceDTO:
        entry = self._get_entry(service_id)
        self._reconcile_process(entry)
        return entry.to_dto()

    async def _emit_status(self, entry: _ServiceEntry, reason: str = "") -> None:
        dto = entry.to_dto()
        mem = self.get_memory_status().model_dump()
        event = MoonlightEvent(
            type=EventType.SERVICE_STATUS_CHANGED,
            data={
                "service_id": dto.id,
                "status": dto.status,
                "loaded": dto.loaded,
                "pid": dto.pid,
                "est_memory_gb": dto.est_memory_gb,
                "reason": reason,
                "service": dto.model_dump(),
                "memory": mem,
            },
        )
        await self.event_bus.publish(event, topics=["services", f"service:{dto.id}"])

    async def _probe_health(
        self, spec: ServiceSpec, timeout: float = 1.5
    ) -> tuple[bool, dict[str, Any]]:
        try:
            status_code, payload = await self._http_requester("GET", spec.health_url, None, timeout)
            return status_code == 200, payload
        except (httpx.HTTPError, OSError, TimeoutError):
            return False, {}

    @staticmethod
    def _infer_loaded_from_health(spec: ServiceSpec, health_payload: dict[str, Any]) -> bool:
        if "loaded" in health_payload:
            return bool(health_payload["loaded"])
        if "loaded_models" in health_payload and isinstance(health_payload["loaded_models"], list):
            return len(health_payload["loaded_models"]) > 0
        if spec.id == "timeseries" and isinstance(health_payload.get("models"), dict):
            return any(
                isinstance(m, dict) and m.get("loaded")
                for m in health_payload["models"].values()
            )
        # OpenAI /v1/models endpoint returns {"data": [...]} when ready & loaded
        if spec.id.startswith("qwen35-") and "data" in health_payload:
            return True
        return True

    async def _execute_evictions(self, actions: list[EvictionAction]) -> None:
        for action in actions:
            if action.action == "unload":
                await self._unload_unlocked(action.service_id, reason=action.reason)
            else:
                await self._stop_unlocked(action.service_id, reason=action.reason)

    async def _stop_unlocked(self, service_id: str, reason: str = "stopped") -> ServiceDTO:
        entry = self._get_entry(service_id)
        proc = entry.process
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    await asyncio.to_thread(proc.wait, 5)
                except (subprocess.TimeoutExpired, TimeoutError, OSError):
                    proc.kill()
                    await asyncio.to_thread(proc.wait, 3)
            except (OSError, subprocess.SubprocessError) as exc:
                logger.debug("Failed stopping %s cleanly: %s", service_id, exc)
        entry.process = None
        entry.pid = None
        entry.loaded = False
        entry.status = "stopped"
        entry.error = None
        self._close_log_handle(entry)
        await self._emit_status(entry, reason=reason)
        return entry.to_dto()

    async def _unload_unlocked(
        self,
        service_id: str,
        payload: dict[str, Any] | None = None,
        reason: str = "unloaded",
    ) -> ServiceDTO:
        entry = self._get_entry(service_id)
        self._reconcile_process(entry)
        if not entry.spec.supports_unload or not entry.spec.unload_url:
            return await self._stop_unlocked(service_id, reason=reason)

        if entry.status == "stopped":
            return entry.to_dto()

        req_body = payload if payload is not None else {}
        try:
            status_code, _ = await self._http_requester(
                "POST", entry.spec.unload_url, req_body, 15.0
            )
            if status_code >= 400:
                return await self._stop_unlocked(service_id, reason=reason)
        except (httpx.HTTPError, OSError, TimeoutError):
            return await self._stop_unlocked(service_id, reason=reason)

        entry.loaded = False
        entry.status = "unloaded"
        entry.error = None
        await self._emit_status(entry, reason=reason)
        return entry.to_dto()

    async def _preload_unlocked(
        self,
        service_id: str,
        payload: dict[str, Any] | None = None,
    ) -> ServiceDTO:
        entry = self._get_entry(service_id)
        if not entry.spec.load_url:
            return entry.to_dto()
        req_body = payload
        if req_body is None and service_id == "tts":
            req_body = {"model": "cosyvoice3"}
        elif req_body is None:
            req_body = {}

        status_code, resp = await self._http_requester(
            "POST", entry.spec.load_url, req_body, 120.0
        )
        if status_code >= 400:
            err = resp.get("detail") or resp.get("error") or f"HTTP {status_code}"
            entry.status = "error"
            entry.error = f"Preload failed: {err}"
            await self._emit_status(entry, reason="preload_error")
            raise RuntimeError(entry.error)

        entry.loaded = True
        entry.status = "ready"
        entry.error = None
        entry.last_used_epoch = self._time_fn()
        await self._emit_status(entry, reason="preloaded")
        return entry.to_dto()

    async def _start_unlocked(self, service_id: str, *, preload: bool = False) -> ServiceDTO:
        entry = self._get_entry(service_id)
        self._reconcile_process(entry)

        # If already managed & healthy, optionally preload and return
        if entry.status in {"ready", "unloaded"} and (
            entry.process is None or entry.process.poll() is None
        ):
            ok, health_payload = await self._probe_health(entry.spec, timeout=1.5)
            if ok:
                entry.loaded = self._infer_loaded_from_health(entry.spec, health_payload)
                entry.status = (
                    "ready" if entry.loaded or not entry.spec.supports_unload else "unloaded"
                )
                entry.last_used_epoch = self._time_fn() if entry.loaded else entry.last_used_epoch
                if preload and not entry.loaded and entry.spec.load_url:
                    plan = self.memory_guard.plan_evictions(
                        entry.spec,
                        [e.to_usage() for e in self._entries.values()],
                    )
                    await self._execute_evictions(plan.actions)
                    return await self._preload_unlocked(service_id)
                return entry.to_dto()

        # Check if an external instance is already serving on the port (no port-group collision)
        ok_ext, ext_payload = await self._probe_health(entry.spec, timeout=1.0)
        if ok_ext and not entry.spec.port_group:
            entry.loaded = self._infer_loaded_from_health(entry.spec, ext_payload)
            entry.status = (
                "ready" if entry.loaded or not entry.spec.supports_unload else "unloaded"
            )
            entry.last_used_epoch = self._time_fn() if entry.loaded else None
            if preload and not entry.loaded and entry.spec.load_url:
                plan = self.memory_guard.plan_evictions(
                    entry.spec,
                    [e.to_usage() for e in self._entries.values()],
                )
                await self._execute_evictions(plan.actions)
                return await self._preload_unlocked(service_id)
            await self._emit_status(entry, reason="attached_existing")
            return entry.to_dto()

        # Enforce 32GB memory budget and port_group mutual exclusion
        plan = self.memory_guard.plan_evictions(
            entry.spec,
            [e.to_usage() for e in self._entries.values()],
        )
        await self._execute_evictions(plan.actions)

        # Prepare log directory & spawn subprocess
        ensure_home_dirs(self.paths)
        log_path = self.log_path(service_id)
        self._close_log_handle(entry)
        log_handle = log_path.open("a", encoding="utf-8")

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env.update(entry.spec.extra_env)

        entry.status = "starting"
        entry.loaded = False
        entry.error = None
        await self._emit_status(entry, reason="starting")

        try:
            proc = self._spawner(
                list(entry.spec.cmd),
                str(self.config.research_cli_root),
                env,
                log_handle,
            )
        except Exception as exc:
            log_handle.close()
            entry.status = "error"
            entry.error = f"Failed to spawn {service_id}: {exc}"
            await self._emit_status(entry, reason="spawn_error")
            raise

        entry.process = proc
        entry.pid = getattr(proc, "pid", None)
        entry.log_handle = log_handle

        # Poll spec.health_url until HTTP 200 or timeout / premature exit
        deadline = time.monotonic() + entry.spec.startup_timeout_sec
        last_health: dict[str, Any] = {}
        ready = False
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                rc = proc.poll()
                entry.process = None
                entry.pid = None
                entry.loaded = False
                entry.status = "error"
                self._close_log_handle(entry)
                tail_hint = self.get_logs(service_id, tail=6).strip()
                if tail_hint:
                    last_lines = " | ".join(
                        ln.strip() for ln in tail_hint.splitlines()[-3:] if ln.strip()
                    )
                    entry.error = f"Service {service_id} exited during startup (code {rc}): {last_lines}"
                else:
                    entry.error = f"Service {service_id} exited during startup (code {rc})"
                await self._emit_status(entry, reason="startup_exit")
                raise RuntimeError(entry.error)

            ok, health_payload = await self._probe_health(entry.spec, timeout=1.5)
            if ok:
                last_health = health_payload
                ready = True
                break
            await asyncio.sleep(self._poll_interval_sec)

        if not ready:
            await self._stop_unlocked(service_id, reason="startup_timeout")
            entry.status = "error"
            entry.error = f"Timed out waiting for {entry.spec.health_url}"
            await self._emit_status(entry, reason="startup_timeout")
            raise TimeoutError(entry.error)

        entry.loaded = self._infer_loaded_from_health(entry.spec, last_health)
        entry.status = (
            "ready" if entry.loaded or not entry.spec.supports_unload else "unloaded"
        )
        entry.error = None
        entry.last_used_epoch = self._time_fn() if entry.loaded else None

        if preload and not entry.loaded and entry.spec.load_url:
            return await self._preload_unlocked(service_id)

        await self._emit_status(
            entry, reason="ready" if entry.status == "ready" else "started_unloaded"
        )
        return entry.to_dto()

    async def start(self, service_id: str, *, preload: bool = False) -> ServiceDTO:
        """Start a service (enforcing MemoryGuard) and wait for its health_url."""
        async with self._startup_lock:
            return await self._start_unlocked(service_id, preload=preload)

    async def lazy_start(self, service_id: str) -> ServiceDTO:
        """Ensure service is running and ready before inference; starts if stopped/unloaded."""
        async with self._startup_lock:
            entry = self._get_entry(service_id)
            self._reconcile_process(entry)
            if entry.status == "ready":
                ok, health_payload = await self._probe_health(entry.spec, timeout=1.0)
                if ok:
                    entry.loaded = self._infer_loaded_from_health(entry.spec, health_payload)
                    if entry.loaded or not entry.spec.supports_unload:
                        entry.last_used_epoch = self._time_fn()
                        return entry.to_dto()
                    entry.status = "unloaded"
            if entry.status == "unloaded":
                ok, health_payload = await self._probe_health(entry.spec, timeout=1.0)
                if ok:
                    entry.loaded = self._infer_loaded_from_health(entry.spec, health_payload)
                    if entry.loaded:
                        entry.status = "ready"
                        entry.last_used_epoch = self._time_fn()
                        await self._emit_status(entry, reason="lazy_ready")
                        return entry.to_dto()
                    # Ensure budget before reloading into memory
                    plan = self.memory_guard.plan_evictions(
                        entry.spec,
                        [e.to_usage() for e in self._entries.values()],
                    )
                    await self._execute_evictions(plan.actions)
                    if entry.spec.load_url:
                        return await self._preload_unlocked(service_id)
                    entry.status = "ready"
                    entry.loaded = True
                    entry.last_used_epoch = self._time_fn()
                    await self._emit_status(entry, reason="lazy_ready")
                    return entry.to_dto()
            return await self._start_unlocked(service_id, preload=True)

    async def stop(self, service_id: str) -> ServiceDTO:
        """Stop a running service process and release its memory."""
        async with self._startup_lock:
            return await self._stop_unlocked(service_id, reason="stopped")

    async def preload(
        self,
        service_id: str,
        payload: dict[str, Any] | None = None,
    ) -> ServiceDTO:
        """Start service if needed and preload its weights into unified memory."""
        async with self._startup_lock:
            entry = self._get_entry(service_id)
            self._reconcile_process(entry)
            if entry.status in {"stopped", "error"}:
                return await self._start_unlocked(service_id, preload=True)
            if entry.spec.load_url:
                plan = self.memory_guard.plan_evictions(
                    entry.spec,
                    [e.to_usage() for e in self._entries.values()],
                )
                await self._execute_evictions(plan.actions)
                return await self._preload_unlocked(service_id, payload=payload)
            entry.loaded = True
            entry.status = "ready"
            entry.last_used_epoch = self._time_fn()
            await self._emit_status(entry, reason="preloaded")
            return entry.to_dto()

    async def unload(
        self,
        service_id: str,
        payload: dict[str, Any] | None = None,
    ) -> ServiceDTO:
        """Unload weights via /unload (or stop process if hot-unload is unsupported)."""
        async with self._startup_lock:
            return await self._unload_unlocked(service_id, payload=payload, reason="unloaded")

    @asynccontextmanager
    async def track_request(self, service_id: str) -> AsyncIterator[ServiceDTO]:
        """Context manager that ensures lazy_start and marks the service busy during inference."""
        dto = await self.lazy_start(service_id)
        entry = self._get_entry(service_id)
        entry.active_requests += 1
        entry.last_used_epoch = self._time_fn()
        try:
            yield dto
        finally:
            entry.active_requests = max(0, entry.active_requests - 1)
            entry.last_used_epoch = self._time_fn()

    def log_path(self, service_id: str) -> Path:
        self._get_entry(service_id)
        return self.paths.logs_dir / f"service_{service_id}.log"

    def get_logs(self, service_id: str, tail: int = 200) -> str:
        """Return up to the last `tail` lines from MOONLIGHT_HOME/logs/service_<id>.log."""
        path = self.log_path(service_id)
        if not path.is_file():
            return ""
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if tail <= 0:
            return "\n".join(lines)
        return "\n".join(lines[-tail:])

    async def reap_idle_once(self, now: float | None = None) -> list[str]:
        """Unload or stop any idle service whose idle_unload_minutes has elapsed."""
        current = self._time_fn() if now is None else now
        reaped: list[str] = []
        async with self._startup_lock:
            for sid, entry in self._entries.items():
                self._reconcile_process(entry)
                if entry.active_requests > 0:
                    continue
                if not entry.loaded and entry.status not in {"ready"}:
                    continue
                if entry.last_used_epoch is None:
                    continue
                idle_sec = current - entry.last_used_epoch
                threshold_sec = entry.spec.idle_unload_minutes * 60.0
                if idle_sec >= threshold_sec:
                    if entry.spec.supports_unload:
                        await self._unload_unlocked(sid, reason="idle_unload")
                    else:
                        await self._stop_unlocked(sid, reason="idle_unload")
                    reaped.append(sid)
        return reaped

    async def idle_reaper_loop(self, interval_sec: float | None = None) -> None:
        """Background loop periodically reaping idle services."""
        interval = (
            float(interval_sec)
            if interval_sec is not None
            else float(self.config.memory_budget.idle_check_interval_sec)
        )
        while True:
            await asyncio.sleep(interval)
            try:
                await self.reap_idle_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("Idle reaper iteration failed: %s", exc)

    async def shutdown_all(self) -> None:
        """Stop all managed services on daemon shutdown."""
        async with self._startup_lock:
            for sid in list(self._entries.keys()):
                entry = self._entries[sid]
                if entry.process is not None or entry.status != "stopped":
                    await self._stop_unlocked(sid, reason="shutdown")
