"""Live Capability Testing Orchestrator (Quick Check, Per-Card Smoke Test, Full Live Test)."""

from __future__ import annotations

import importlib.util
import io
import logging
import math
import subprocess
import sys
import time
import uuid
import wave
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from moonlight.capabilities.doctor import DoctorReport, run_doctor
from moonlight.capabilities.skills import SkillsScanner
from moonlight.capabilities.studios import StudiosManager
from moonlight.config import MoonlightConfig, MoonlightPaths, load_config, redact_secrets
from moonlight.dispatch.adapters import CLIRegistry
from moonlight.events import EventBus
from moonlight.knowledge.vault import KnowledgeEngine
from moonlight.runtime.router import ModelRouter
from moonlight.services.supervisor import HttpRequester, ServiceSupervisor

CapabilityCategory = Literal[
    "doctor",
    "service",
    "cli",
    "skill",
    "studio",
    "kb",
    "evolution",
    "provider",
]

CLICommandRunner = Callable[[list[str], float], tuple[bool, str]]
logger = logging.getLogger(__name__)

DEFAULT_FULL_SERVICE_SEQUENCE: tuple[str, ...] = (
    "qwen35-9b",
    "mflux-image",
    "qwen35-4b",
    "timeseries",
    "embedding",
    "stt",
    "tts",
)


class CapabilityTestItem(BaseModel):
    """Single capability verification outcome."""

    id: str
    category: str
    name: str = ""
    ok: bool
    status: Literal["running", "completed"] = "completed"
    latency_ms: float = 0.0
    metrics: dict[str, Any] = Field(default_factory=dict)
    preview: str = ""
    error: str | None = None


class CapabilityTestEvent(BaseModel):
    """Streaming WS event envelope aligned with SPEC.md §3.11 (/ws/tests/{run_id})."""

    type: Literal["test.started", "test.item", "test.completed"]
    run_id: str
    total: int | None = None
    id: str | None = None
    category: str | None = None
    status: Literal["running", "completed"] | None = None
    ok: bool | None = None
    latency_ms: float | None = None
    metrics: dict[str, Any] | None = None
    preview: str | None = None
    error: str | None = None
    summary: dict[str, Any] | None = None

    def to_ws_payload(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class CapabilityTestReport(BaseModel):
    """Summary report for Quick Check or collected Full Live Test."""

    run_id: str
    mode: Literal["quick", "full", "single"]
    status: Literal["passed", "partial", "failed"]
    total: int
    passed: int
    failed: int
    duration_ms: float
    results: list[CapabilityTestItem] = Field(default_factory=list)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return round(dot / (na * nb), 4)


def _build_silent_wav_bytes(duration_sec: float = 0.25, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    n_frames = int(sample_rate * duration_sec)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return buf.getvalue()


def _default_cli_runner(argv: list[str], timeout_sec: float) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        raw = (proc.stdout or proc.stderr or "").strip()
        first_line = raw.splitlines()[0].strip() if raw else ""
        if proc.returncode == 0:
            return True, first_line or "ok"
        return False, first_line or f"exit code {proc.returncode}"
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout_sec}s"
    except OSError as exc:
        return False, str(exc)


class CapabilityTester:
    """Orchestrates Quick Check, Per-Card Smoke Tests, and sequential 32GB-safe Full Live Tests."""

    def __init__(
        self,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
        *,
        supervisor: ServiceSupervisor | None = None,
        cli_registry: CLIRegistry | None = None,
        skills_scanner: SkillsScanner | None = None,
        studios_manager: StudiosManager | None = None,
        model_router: ModelRouter | None = None,
        knowledge_engine: KnowledgeEngine | None = None,
        http_requester: HttpRequester | None = None,
        cli_runner: CLICommandRunner | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self.event_bus = event_bus or EventBus()
        self.supervisor = supervisor or ServiceSupervisor(
            self.config,
            paths=self.paths,
            event_bus=self.event_bus,
            http_requester=http_requester,
        )
        self.cli_registry = cli_registry or CLIRegistry(paths=self.paths)
        self.skills_scanner = skills_scanner or SkillsScanner(config=self.config, paths=self.paths)
        self.studios_manager = studios_manager or StudiosManager(config=self.config, paths=self.paths)
        self.model_router = model_router or ModelRouter(self.config, paths=self.paths)
        self.knowledge_engine = knowledge_engine or KnowledgeEngine(config=self.config, paths=self.paths)
        self._custom_http_requester = http_requester
        self._cli_runner = cli_runner or _default_cli_runner

    def _redact(self, text: str) -> str:
        secrets = self.config.get_secret_values(paths=self.paths)
        return redact_secrets(text, secrets)

    async def _http_request(
        self,
        method: str,
        url: str,
        json_body: dict[str, Any] | None = None,
        timeout: float = 15.0,
    ) -> tuple[int, dict[str, Any]]:
        if self._custom_http_requester is not None:
            return await self._custom_http_requester(method, url, json_body, timeout)
        if self.supervisor._http_requester is not None:
            return await self.supervisor._http_requester(method, url, json_body, timeout)
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.request(method, url, json=json_body)
            try:
                payload = resp.json()
                if not isinstance(payload, dict):
                    payload = {"data": payload}
            except ValueError:
                payload = {}
            return resp.status_code, payload

    # ------------------------------------------------------------------
    # Quick Check (<5s, zero GPU)
    # ------------------------------------------------------------------

    def _check_doctor_item(self, *, probe_clis: bool = False) -> tuple[CapabilityTestItem, DoctorReport]:
        t0 = time.perf_counter()
        report = run_doctor(paths=self.paths, config=self.config, probe_clis=probe_clis)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        error_items = [
            f"{grp_id}:{item.name}"
            for grp_id, grp in report.groups.items()
            for item in grp.items
            if item.status == "error"
        ]
        return (
            CapabilityTestItem(
                id="doctor",
                category="doctor",
                name="Environment & Hardware Doctor",
                ok=report.ok,
                latency_ms=elapsed_ms,
                metrics=dict(report.summary),
                preview=(
                    f"{report.summary.get('ok', 0)}/{report.summary.get('total', 0)} checks ok; "
                    f"RAM {report.hardware.get('total_ram_gb', 0)} GB"
                ),
                error="; ".join(error_items) if error_items else None,
            ),
            report,
        )

    def _check_skills_summary(self) -> CapabilityTestItem:
        t0 = time.perf_counter()
        skills = self.skills_scanner.scan(include_content=False)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        ready_count = sum(1 for s in skills if s.ready)
        not_ready = [s.name for s in skills if not s.ready]
        return CapabilityTestItem(
            id="skills",
            category="skill",
            name="Local Skills Readiness",
            ok=len(skills) > 0,
            latency_ms=elapsed_ms,
            metrics={
                "total": len(skills),
                "ready": ready_count,
                "missing_deps_skills": not_ready[:10],
            },
            preview=f"{ready_count}/{len(skills)} skills ready",
            error=None if skills else "No skills discovered",
        )

    def _check_studios_summary(self) -> CapabilityTestItem:
        t0 = time.perf_counter()
        studios = self.studios_manager.list_studios()
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        ports = [s.port for s in studios]
        unique_ports = len(ports) == len(set(ports))
        reassigned = [
            f"{s.id}:{s.port_reassigned_from}->{s.port}"
            for s in studios
            if s.port_reassigned_from is not None
        ]
        return CapabilityTestItem(
            id="studios",
            category="studio",
            name="Web Studios Metadata",
            ok=len(studios) > 0 and unique_ports,
            latency_ms=elapsed_ms,
            metrics={
                "total": len(studios),
                "unique_ports": unique_ports,
                "reassigned_ports": reassigned,
            },
            preview=f"{len(studios)} studios discovered (unique_ports={unique_ports})",
            error=None if (studios and unique_ports) else "No studios found or port collision detected",
        )

    def _check_kb_readability(self, mount_name: str | None = None) -> CapabilityTestItem:
        t0 = time.perf_counter()
        try:
            mount = self.knowledge_engine.get_mount(mount_name)
            vault_root = Path(mount.path).expanduser()
            index_path = vault_root / mount.index_file
            if not vault_root.is_dir():
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return CapabilityTestItem(
                    id=mount.name,
                    category="kb",
                    name=f"Knowledge Base ({mount.name})",
                    ok=False,
                    latency_ms=elapsed_ms,
                    preview="",
                    error=f"Vault directory not found: {vault_root}",
                )
            idx = self.knowledge_engine.get_index(mount.name)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            note_count = len(idx.get("notes", []))
            index_readable = index_path.is_file()
            return CapabilityTestItem(
                id=mount.name,
                category="kb",
                name=f"Knowledge Base ({mount.name})",
                ok=index_readable or note_count > 0,
                latency_ms=elapsed_ms,
                metrics={
                    "mount": mount.name,
                    "note_count": note_count,
                    "index_readable": index_readable,
                },
                preview=f"{note_count} notes indexed (index_readable={index_readable})",
                error=None if (index_readable or note_count > 0) else f"Missing index {index_path}",
            )
        except Exception as exc:  # noqa: BLE001
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return CapabilityTestItem(
                id=mount_name or "default",
                category="kb",
                name="Knowledge Base",
                ok=False,
                latency_ms=elapsed_ms,
                error=self._redact(str(exc)),
            )

    def _check_evolution_importability(self, target_id: str = "all") -> CapabilityTestItem:
        t0 = time.perf_counter()
        rc_root = self.config.research_cli_root.expanduser()
        rsi_src = self.config.rsi_cli_root.expanduser() / "src"

        checks: dict[str, bool] = {}
        errors: list[str] = []

        if target_id in {"all", "", "skill-optimizer"}:
            so_ok = (rc_root / "skills" / "skill-optimizer" / "SKILL.md").is_file()
            checks["skill-optimizer"] = so_ok
            if not so_ok:
                errors.append("skill-optimizer SKILL.md missing")

        if target_id in {"all", "", "harness_rl"}:
            hr_dir = rc_root / "harness_rl"
            hr_ok = hr_dir.is_dir() and ((hr_dir / "__init__.py").is_file() or any(hr_dir.glob("*.py")))
            checks["harness_rl"] = hr_ok
            if not hr_ok:
                errors.append("harness_rl package directory missing")

        if target_id in {"all", "", "rsi-cli"}:
            rsi_pkg_dir = rsi_src / "rsi_cli"
            rsi_ok = False
            if rsi_pkg_dir.is_dir():
                src_str = str(rsi_src)
                added = False
                if src_str not in sys.path:
                    sys.path.insert(0, src_str)
                    added = True
                try:
                    spec = importlib.util.find_spec("rsi_cli")
                    rsi_ok = spec is not None
                except (ImportError, ValueError):
                    rsi_ok = False
                finally:
                    if added and src_str in sys.path:
                        sys.path.remove(src_str)
            checks["rsi-cli"] = rsi_ok
            if not rsi_ok:
                errors.append("rsi_cli package not importable")

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        all_ok = bool(checks) and all(checks.values())
        return CapabilityTestItem(
            id=target_id or "all",
            category="evolution",
            name="Self-Evolution Backends",
            ok=all_ok,
            latency_ms=elapsed_ms,
            metrics={"backends": checks},
            preview=", ".join(f"{k}={'ok' if v else 'missing'}" for k, v in checks.items()),
            error="; ".join(errors) if errors else None,
        )

    async def run_quick_check(
        self,
        *,
        run_id: str | None = None,
        check_providers: bool = False,
        probe_clis: bool = False,
        provider_ids: list[str] | None = None,
    ) -> CapabilityTestReport:
        """Run fast (<5s, zero GPU) verification across doctor, skills, studios, KB, evolution, and optional providers."""
        t0 = time.perf_counter()
        rid = run_id or uuid.uuid4().hex
        results: list[CapabilityTestItem] = []

        doctor_item, _ = self._check_doctor_item(probe_clis=probe_clis)
        results.append(doctor_item)
        results.append(self._check_skills_summary())
        results.append(self._check_studios_summary())
        results.append(self._check_kb_readability())
        results.append(self._check_evolution_importability())

        if check_providers:
            target_providers = provider_ids or [
                pid
                for pid, prov in self.config.providers.items()
                if prov.enabled
                and prov.kind != "local_mlx"
                and bool(self.config.provider_api_key(pid, paths=self.paths))
            ]
            for pid in target_providers:
                results.append(await self.run_card_smoke_test("provider", pid))

        passed = sum(1 for item in results if item.ok)
        failed = len(results) - passed
        status: Literal["passed", "partial", "failed"] = (
            "passed" if failed == 0 else ("failed" if passed == 0 else "partial")
        )
        return CapabilityTestReport(
            run_id=rid,
            mode="quick",
            status=status,
            total=len(results),
            passed=passed,
            failed=failed,
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            results=results,
        )

    # ------------------------------------------------------------------
    # Per-Card Smoke Test
    # ------------------------------------------------------------------

    async def _smoke_test_service(self, service_id: str) -> CapabilityTestItem:
        t0 = time.perf_counter()
        if service_id not in self.supervisor.registry:
            return CapabilityTestItem(
                id=service_id,
                category="service",
                name=service_id,
                ok=False,
                latency_ms=0.0,
                error=f"Unknown service: {service_id}",
            )

        spec = self.supervisor.registry[service_id]
        base = spec.base_url.rstrip("/")

        try:
            async with self.supervisor.track_request(service_id):
                if service_id in {"qwen35-9b", "qwen35-4b"}:
                    t_req = time.perf_counter()
                    code, data = await self._http_request(
                        "POST",
                        f"{base}/v1/chat/completions",
                        {
                            "model": spec.model_name,
                            "messages": [{"role": "user", "content": "Reply with OK"}],
                            "max_tokens": 8,
                            "temperature": 0.0,
                        },
                        30.0,
                    )
                    req_ms = round((time.perf_counter() - t_req) * 1000.0, 2)
                    if code >= 400:
                        raise RuntimeError(f"HTTP {code}: {data}")
                    choices = data.get("choices") or []
                    text = ""
                    if choices and isinstance(choices[0], dict):
                        msg = choices[0].get("message") or {}
                        text = str(msg.get("content") or choices[0].get("text") or "").strip()
                    usage = data.get("usage") or {}
                    comp_tokens = int(usage.get("completion_tokens") or max(1, len(text.split())))
                    tok_s = round(comp_tokens / max(req_ms / 1000.0, 0.001), 2)
                    return CapabilityTestItem(
                        id=service_id,
                        category="service",
                        name=spec.name,
                        ok=True,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        metrics={
                            "ttft_ms": req_ms,
                            "completion_tokens": comp_tokens,
                            "tokens_per_sec": tok_s,
                            "est_memory_gb": spec.est_memory_gb,
                        },
                        preview=text[:120] or "OK",
                    )

                if service_id == "embedding":
                    code, data = await self._http_request(
                        "POST",
                        f"{base}/v1/embeddings",
                        {
                            "model": spec.model_name,
                            "input": [
                                "Apple Silicon MLX inference",
                                "Local Apple Silicon model",
                            ],
                        },
                        20.0,
                    )
                    if code >= 400:
                        raise RuntimeError(f"HTTP {code}: {data}")
                    items = data.get("data") or []
                    v0 = items[0].get("embedding", []) if len(items) > 0 else []
                    v1 = items[1].get("embedding", []) if len(items) > 1 else []
                    sim = _cosine_similarity(v0, v1)
                    return CapabilityTestItem(
                        id=service_id,
                        category="service",
                        name=spec.name,
                        ok=len(v0) > 0,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        metrics={"dimension": len(v0), "cosine_similarity": sim},
                        preview=f"dim={len(v0)}, sim={sim}",
                        error=None if v0 else "Empty embedding returned",
                    )

                if service_id == "stt":
                    if self._custom_http_requester is not None or self.supervisor._http_requester is not None:
                        code, data = await self._http_request(
                            "POST",
                            f"{base}/transcribe",
                            {"probe": "synthetic_wav", "language": "auto", "use_itn": True},
                            20.0,
                        )
                    else:
                        wav_bytes = _build_silent_wav_bytes()
                        async with httpx.AsyncClient(timeout=20.0) as client:
                            resp = await client.post(
                                f"{base}/transcribe",
                                files={"file": ("probe.wav", wav_bytes, "audio/wav")},
                                data={"language": "auto", "use_itn": "true"},
                            )
                            code = resp.status_code
                            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                    if code >= 400:
                        raise RuntimeError(f"HTTP {code}: {data}")
                    return CapabilityTestItem(
                        id=service_id,
                        category="service",
                        name=spec.name,
                        ok=bool(data.get("ok", True)),
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        metrics={"elapsed_sec": data.get("elapsed_sec", 0.0)},
                        preview=str(data.get("text", ""))[:120] or "STT probe ok",
                    )

                if service_id == "tts":
                    code, data = await self._http_request(
                        "POST",
                        f"{base}/load",
                        {"model": "cosyvoice3"},
                        30.0,
                    )
                    if code >= 400:
                        raise RuntimeError(f"HTTP {code}: {data}")
                    h_code, h_data = await self._http_request("GET", f"{base}/health", None, 10.0)
                    if h_code >= 400:
                        raise RuntimeError(f"Health HTTP {h_code}: {h_data}")
                    return CapabilityTestItem(
                        id=service_id,
                        category="service",
                        name=spec.name,
                        ok=True,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        metrics={"loaded": True, "model": "cosyvoice3"},
                        preview="CosyVoice3 loaded and healthy",
                    )

                if service_id == "mflux-image":
                    code, data = await self._http_request(
                        "POST",
                        f"{base}/generate",
                        {
                            "prompt": "minimal blue geometric square icon",
                            "preset": "fast",
                            "width": 512,
                            "height": 512,
                            "steps": 4,
                        },
                        120.0,
                    )
                    if code >= 400:
                        raise RuntimeError(f"HTTP {code}: {data}")
                    return CapabilityTestItem(
                        id=service_id,
                        category="service",
                        name=spec.name,
                        ok=bool(data.get("ok", True)),
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        metrics={
                            "width": data.get("width", 512),
                            "height": data.get("height", 512),
                            "steps": data.get("steps", 4),
                            "elapsed_sec": data.get("elapsed_sec"),
                        },
                        preview=str(data.get("output_path") or "Generated 512x512 probe image"),
                    )

                if service_id == "timeseries":
                    code, data = await self._http_request(
                        "POST",
                        f"{base}/timesfm3-mlx/predict",
                        {
                            "series": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0],
                            "horizon": 4,
                            "return_quantiles": False,
                        },
                        30.0,
                    )
                    if code >= 400:
                        raise RuntimeError(f"HTTP {code}: {data}")
                    result = data.get("result", data)
                    forecast = result.get("forecast", [])
                    return CapabilityTestItem(
                        id=service_id,
                        category="service",
                        name=spec.name,
                        ok=isinstance(forecast, list) and len(forecast) > 0,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                        metrics={"horizon": len(forecast), "model": data.get("model", "timesfm3-mlx")},
                        preview=f"forecast={forecast[:4]}",
                        error=None if forecast else "Empty forecast returned",
                    )

                # Fallback generic health check for any extra registered service
                h_code, h_data = await self._http_request("GET", spec.health_url, None, 10.0)
                return CapabilityTestItem(
                    id=service_id,
                    category="service",
                    name=spec.name,
                    ok=h_code == 200,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    metrics=h_data,
                    preview=f"health HTTP {h_code}",
                    error=None if h_code == 200 else f"HTTP {h_code}",
                )
        except Exception as exc:  # noqa: BLE001
            return CapabilityTestItem(
                id=service_id,
                category="service",
                name=spec.name,
                ok=False,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                error=self._redact(str(exc)),
            )

    def _smoke_test_cli(self, cli_name: str) -> CapabilityTestItem:
        t0 = time.perf_counter()
        spec = self.cli_registry.get(cli_name)
        if spec is None:
            return CapabilityTestItem(
                id=cli_name,
                category="cli",
                name=cli_name,
                ok=False,
                latency_ms=0.0,
                error=f"Unknown CLI adapter: {cli_name}",
            )

        binary = self.cli_registry.discover_binary(spec)
        if binary is None:
            return CapabilityTestItem(
                id=spec.name,
                category="cli",
                name=spec.name,
                ok=False,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                metrics={"aliases": list(spec.aliases)},
                error=f"Binary '{spec.binary}' not found in PATH or standard locations",
            )

        health_args = list(spec.health_cmd[1:]) if len(spec.health_cmd) > 1 else list(spec.version_cmd)
        argv = [str(binary), *health_args]
        ok, output = self._cli_runner(argv, 5.0)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return CapabilityTestItem(
            id=spec.name,
            category="cli",
            name=spec.name,
            ok=ok,
            latency_ms=elapsed_ms,
            metrics={"binary": str(binary), "aliases": list(spec.aliases), "cmd": argv},
            preview=self._redact(output)[:200] if ok else "",
            error=None if ok else self._redact(output),
        )

    def _smoke_test_skill(self, skill_name: str) -> CapabilityTestItem:
        t0 = time.perf_counter()
        info = self.skills_scanner.get_skill_info(skill_name)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if info is None:
            return CapabilityTestItem(
                id=skill_name,
                category="skill",
                name=skill_name,
                ok=False,
                latency_ms=elapsed_ms,
                error=f"Skill not found: {skill_name}",
            )
        return CapabilityTestItem(
            id=info.name,
            category="skill",
            name=info.name,
            ok=info.ready,
            latency_ms=elapsed_ms,
            metrics={
                "source": info.source,
                "category": info.category,
                "required_venv": info.required_venv,
                "required_env": list(info.required_env),
                "required_checkpoints": list(info.required_checkpoints),
                "missing_deps": list(info.missing_deps),
                "content_length": len(info.content_md),
            },
            preview=f"ready={info.ready}, source={info.source}, headings={len(info.headings)}",
            error=None if info.ready else f"Missing dependencies: {', '.join(info.missing_deps)}",
        )

    async def _smoke_test_studio(self, studio_id: str) -> CapabilityTestItem:
        t0 = time.perf_counter()
        try:
            dto = self.studios_manager.get_studio(studio_id)
        except KeyError as exc:
            return CapabilityTestItem(
                id=studio_id,
                category="studio",
                name=studio_id,
                ok=False,
                latency_ms=0.0,
                error=str(exc),
            )
        running_ok = False
        if dto.status == "running":
            running_ok = await self.studios_manager.probe_studio_http(studio_id, timeout=1.5)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return CapabilityTestItem(
            id=dto.id,
            category="studio",
            name=dto.name,
            ok=True,
            latency_ms=elapsed_ms,
            metrics={
                "port": dto.port,
                "url": dto.url,
                "module": dto.module,
                "status": dto.status,
                "http_reachable": running_ok,
            },
            preview=f"{dto.url} ({dto.module}, status={dto.status})",
        )

    def _smoke_test_kb(self, target_id: str) -> CapabilityTestItem:
        mount_name = None if target_id in {"", "default", "kb", "obsidian"} else target_id
        item = self._check_kb_readability(mount_name=mount_name)
        if not item.ok:
            return item
        try:
            located = self.knowledge_engine.locate("索引", mount_name=mount_name, top_k=3)
            candidates = located.get("candidates", [])
            item.metrics["locate_candidates"] = len(candidates)
            item.preview = f"{item.preview}; locate returned {len(candidates)} candidate(s)"
        except Exception as exc:  # noqa: BLE001
            item.ok = False
            item.error = self._redact(str(exc))
        return item

    def _smoke_test_evolution(self, target_id: str) -> CapabilityTestItem:
        item = self._check_evolution_importability(target_id=target_id or "all")
        if target_id in {"all", "", "rsi-cli"}:
            try:
                from moonlight.evolution.rsi_bridge import fallback_ast_audit

                audit = fallback_ast_audit("def solve(x):\n    return x + 1\n")
                item.metrics["ast_audit_demo_passed"] = bool(audit.get("passed"))
                if not audit.get("passed"):
                    item.ok = False
                    item.error = "AST audit sanity check failed"
            except Exception as exc:  # noqa: BLE001
                item.ok = False
                item.error = self._redact(str(exc))
        return item

    async def run_card_smoke_test(
        self,
        category: str,
        target_id: str,
    ) -> CapabilityTestItem:
        """Run a focused Smoke Test for a single card in Capabilities Hub."""
        cat = category.strip().lower()
        tid = target_id.strip()

        if cat == "service":
            return await self._smoke_test_service(tid)
        if cat == "cli":
            return self._smoke_test_cli(tid)
        if cat == "skill":
            return self._smoke_test_skill(tid)
        if cat == "studio":
            return await self._smoke_test_studio(tid)
        if cat == "kb":
            return self._smoke_test_kb(tid)
        if cat == "evolution":
            return self._smoke_test_evolution(tid)
        if cat == "provider":
            res = await self.model_router.test_provider_connection(tid)
            return CapabilityTestItem(
                id=tid,
                category="provider",
                name=tid,
                ok=res.ok,
                latency_ms=res.latency_ms,
                metrics={"ttft_ms": res.ttft_ms, "models": res.models[:10]},
                preview=f"{len(res.models)} model(s), {res.latency_ms} ms" if res.ok else "",
                error=self._redact(res.error) if res.error else None,
            )

        return CapabilityTestItem(
            id=tid or cat,
            category=cat,
            name=tid or cat,
            ok=False,
            latency_ms=0.0,
            error=f"Unsupported capability test category: {category!r}",
        )

    # ------------------------------------------------------------------
    # Full Live Test (Async streaming generator, sequential Heavy unload)
    # ------------------------------------------------------------------

    async def _publish_ws_event(self, ev: CapabilityTestEvent) -> None:
        from moonlight.events import EventType, MoonlightEvent

        # Publish on internal bus for WS subscribers if needed
        mev = MoonlightEvent(
            session_id="",
            turn_id=ev.run_id,
            type=EventType.SERVICE_STATUS_CHANGED,
            data=ev.to_ws_payload(),
        )
        await self.event_bus.publish(mev, topics=[f"tests:{ev.run_id}"])

    async def run_full_live_test(
        self,
        run_id: str | None = None,
        *,
        include_services: list[str] | None = None,
        include_clis: list[str] | None = None,
        include_providers: bool = False,
    ) -> AsyncIterator[CapabilityTestEvent]:
        """Execute Quick Check + sequential memory-safe service tests + CLIs, yielding WS events."""
        t0 = time.perf_counter()
        rid = run_id or uuid.uuid4().hex

        service_ids = list(
            include_services
            if include_services is not None
            else [sid for sid in DEFAULT_FULL_SERVICE_SEQUENCE if sid in self.supervisor.registry]
        )
        cli_names = list(
            include_clis
            if include_clis is not None
            else [spec.name for spec in self.cli_registry.list_adapters()]
        )
        provider_ids = (
            [
                pid
                for pid, prov in self.config.providers.items()
                if prov.enabled
                and prov.kind != "local_mlx"
                and bool(self.config.provider_api_key(pid, paths=self.paths))
            ]
            if include_providers
            else []
        )

        steps: list[tuple[str, str]] = [
            ("doctor", "doctor"),
            ("skill", "skills"),
            ("studio", "studios"),
            ("kb", "default"),
            ("evolution", "all"),
            *[("service", sid) for sid in service_ids],
            *[("cli", cname) for cname in cli_names],
            *[("provider", pid) for pid in provider_ids],
        ]

        started_ev = CapabilityTestEvent(type="test.started", run_id=rid, total=len(steps))
        await self._publish_ws_event(started_ev)
        yield started_ev

        passed = 0
        failed = 0

        for cat, tid in steps:
            running_ev = CapabilityTestEvent(
                type="test.item",
                run_id=rid,
                id=tid,
                category=cat,
                status="running",
            )
            await self._publish_ws_event(running_ev)
            yield running_ev

            if cat == "doctor":
                item, _ = self._check_doctor_item(probe_clis=False)
            elif cat == "skill" and tid == "skills":
                item = self._check_skills_summary()
            elif cat == "studio" and tid == "studios":
                item = self._check_studios_summary()
            elif cat == "service":
                try:
                    item = await self._smoke_test_service(tid)
                finally:
                    # 32GB memory safety: unload heavy models and port-group models right after test
                    spec = self.supervisor.registry.get(tid)
                    if spec is not None and (spec.tier == "heavy" or spec.port_group is not None):
                        try:
                            await self.supervisor.unload(tid)
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("Post-test unload failed for %s: %s", tid, exc)
            else:
                item = await self.run_card_smoke_test(cat, tid)

            if item.ok:
                passed += 1
            else:
                failed += 1

            done_ev = CapabilityTestEvent(
                type="test.item",
                run_id=rid,
                id=item.id,
                category=item.category,
                status="completed",
                ok=item.ok,
                latency_ms=item.latency_ms,
                metrics=item.metrics,
                preview=item.preview,
                error=item.error,
            )
            await self._publish_ws_event(done_ev)
            yield done_ev

        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        summary = {
            "total": len(steps),
            "passed": passed,
            "failed": failed,
            "duration_ms": duration_ms,
        }
        completed_ev = CapabilityTestEvent(
            type="test.completed",
            run_id=rid,
            summary=summary,
        )
        await self._publish_ws_event(completed_ev)
        yield completed_ev

    async def collect_full_live_test(
        self,
        run_id: str | None = None,
        **kwargs: Any,
    ) -> CapabilityTestReport:
        """Collect all streaming events from `run_full_live_test` into a CapabilityTestReport."""
        t0 = time.perf_counter()
        rid = run_id or uuid.uuid4().hex
        items: list[CapabilityTestItem] = []
        async for ev in self.run_full_live_test(run_id=rid, **kwargs):
            if ev.type == "test.item" and ev.status == "completed":
                items.append(
                    CapabilityTestItem(
                        id=ev.id or "",
                        category=ev.category or "",
                        name=ev.id or "",
                        ok=bool(ev.ok),
                        status="completed",
                        latency_ms=float(ev.latency_ms or 0.0),
                        metrics=dict(ev.metrics or {}),
                        preview=ev.preview or "",
                        error=ev.error,
                    )
                )
        passed = sum(1 for i in items if i.ok)
        failed = len(items) - passed
        status: Literal["passed", "partial", "failed"] = (
            "passed" if failed == 0 else ("failed" if passed == 0 else "partial")
        )
        return CapabilityTestReport(
            run_id=rid,
            mode="full",
            status=status,
            total=len(items),
            passed=passed,
            failed=failed,
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            results=items,
        )
