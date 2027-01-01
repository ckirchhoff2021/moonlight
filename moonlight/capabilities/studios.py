"""Web Studios discovery, port-conflict resolution, and uvicorn process lifecycle manager."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Literal

import httpx
from pydantic import BaseModel

from moonlight.config import (
    DEFAULT_RESEARCH_CLI_ROOT,
    MoonlightConfig,
    MoonlightPaths,
    ensure_home_dirs,
    load_config,
)

StudioStatus = Literal["stopped", "running", "error"]
StudioGroup = Literal["gateways", "content-media", "knowledge-ai", "science-learning", "3d-interactive"]

logger = logging.getLogger(__name__)

StudioSpawner = Callable[[list[str], str, dict[str, str], Any], Any]
StudioHttpProbe = Callable[[str, float], Awaitable[tuple[int, dict[str, Any]]]]


class StudioMetadata(BaseModel):
    """Static catalog defaults for known research-cli web studios."""

    id: str
    name: str
    group: StudioGroup
    default_port: int
    intended_default_port: int
    description: str


KNOWN_STUDIO_CATALOG: dict[str, StudioMetadata] = {
    "media_lab": StudioMetadata(
        id="media_lab",
        name="Media Lab · 本地多媒体与智能实验室",
        group="gateways",
        default_port=8888,
        intended_default_port=8888,
        description="多媒体与 3D 创作统一网关（含 Asset Hub、.env 配置中心及 10 个子工坊挂载）。",
    ),
    "ai_lab": StudioMetadata(
        id="ai_lab",
        name="AI Lab · 本地智能与科研学习中心",
        group="gateways",
        default_port=8889,
        intended_default_port=8889,
        description="本地智能与学科学习统一网关（挂载 LocalMind、知识库、语音伙伴、数学与英语工坊）。",
    ),
    "drama_studio": StudioMetadata(
        id="drama_studio",
        name="Drama Studio · AI 短剧创作工坊",
        group="content-media",
        default_port=8899,
        intended_default_port=8899,
        description="从创意、剧本、角色定妆、分镜、配音到镜头视频拼接成片的全流程工坊。",
    ),
    "image_studio": StudioMetadata(
        id="image_studio",
        name="Image Studio · AI 图像工坊",
        group="content-media",
        default_port=8900,
        intended_default_port=8900,
        description="文生图、图生图、参考图风格迁移与类 PS 图像编辑工坊。",
    ),
    "podcast_studio": StudioMetadata(
        id="podcast_studio",
        name="Podcast Studio · AI 播客工坊",
        group="content-media",
        default_port=8901,
        intended_default_port=8901,
        description="多主播脚本生成、音色库试听、长文本分段合成与整期音频拼接。",
    ),
    "math_studio": StudioMetadata(
        id="math_studio",
        name="Math Studio · 曲线曲面工作室",
        group="science-learning",
        default_port=8903,
        intended_default_port=8903,
        description="AI 文本转数学图形、参数曲线/曲面可视化与画廊保存。",
    ),
    "english_studio": StudioMetadata(
        id="english_studio",
        name="English Studio · 英语进阶工作室",
        group="science-learning",
        default_port=8904,
        intended_default_port=8904,
        description="进阶拼读、闪卡 + SRS 间隔重复记忆、单词游戏与 AI 记忆法。",
    ),
    "timeseries_studio": StudioMetadata(
        id="timeseries_studio",
        name="TimesFM Studio · 时序预测工作台",
        group="science-learning",
        default_port=8905,
        intended_default_port=8905,
        description="代理本地时序推理服务（TimesFM 3.0 MLX / 2.5 / Chronos-2）的可视化工作台。",
    ),
    "picturebook_studio": StudioMetadata(
        id="picturebook_studio",
        name="Picture Book Studio · 绘本创作工坊",
        group="content-media",
        default_port=8906,
        intended_default_port=8906,
        description="AI 故事分页、角色与画风锁定、单页重绘、翻页阅读与 MD/HTML 导出。",
    ),
    "speech_studio": StudioMetadata(
        id="speech_studio",
        name="Speech Studio · 本地 MLX 语音实验室",
        group="content-media",
        default_port=8907,
        intended_default_port=8907,
        description="托管并代理本地 SenseVoiceSmall STT 与 CosyVoice2/3 声音复刻服务。",
    ),
    "voice_companion": StudioMetadata(
        id="voice_companion",
        name="EchoMate · 全离线本地语音伙伴",
        group="content-media",
        default_port=8908,
        intended_default_port=8908,
        description="整合 SenseVoiceSmall + Qwen3.5 OptiQ + 本地 TTS 的端到端离线语音对话。",
    ),
    "knowledge_studio": StudioMetadata(
        id="knowledge_studio",
        name="Knowledge Studio · 私人知识库",
        group="knowledge-ai",
        default_port=8909,
        intended_default_port=8909,
        description="Local-first 结构化个人知识库，支持混合检索、Embedding 向量化与本地存储。",
    ),
    "threejs_studio": StudioMetadata(
        id="threejs_studio",
        name="Three.js Studio · 物理玩具沙盒 & AI+3D 实验室",
        group="3d-interactive",
        default_port=8910,
        intended_default_port=8910,
        description="支持手势追踪、音效互动、AI 3D 导演与场景画廊。",
    ),
    "gallery3d_studio": StudioMetadata(
        id="gallery3d_studio",
        name="3D 虚拟美术馆 · Personal AI Museum",
        group="3d-interactive",
        default_port=8911,
        intended_default_port=8911,
        description="自动扫描 outputs/ 中的图片作品并构建可漫游的 3D 展厅。",
    ),
    "billiards_studio": StudioMetadata(
        id="billiards_studio",
        name="AI 3D 霓虹桌球 · Billiards Studio",
        group="3d-interactive",
        default_port=8912,
        intended_default_port=8912,
        description="支持经典 8 球、9 球、星际桌球与 LLM 驱动的 AI 创意花式摆球。",
    ),
    "music_viz_studio": StudioMetadata(
        id="music_viz_studio",
        name="3D 音乐可视化宇宙 · Music Viz Studio",
        group="3d-interactive",
        default_port=8913,
        intended_default_port=8913,
        description="基于 WebGL / Three.js 的实时 3D 音频频谱与粒子可视化。",
    ),
    "local_ai_hub": StudioMetadata(
        id="local_ai_hub",
        name="LocalMind · Apple Silicon 全栈本地 AI 工作台",
        group="knowledge-ai",
        default_port=8909,  # Upstream README default collides with knowledge_studio; auto-reassigned to 8914!
        intended_default_port=8909,
        description="统一内存监控、本地 MLX 引擎托管与离线 RAG 工作台（自动重分配至 8914 避免与 knowledge_studio:8909 冲突）。",
    ),
}

class ExternalStudioSpec(BaseModel):
    """Configuration for a standalone Python HTTP studio outside research-cli/web."""

    id: str
    name: str
    group: StudioGroup = "content-media"
    default_port: int = 8915
    description: str = ""
    script_path: Path
    working_dir: Path | None = None
    python_bin: Path | None = None


DEFAULT_EXTERNAL_STUDIOS: tuple[ExternalStudioSpec, ...] = (
    ExternalStudioSpec(
        id="aigc-content-show",
        name="aigc-content-show · Multi-Source AIGC Gallery",
        group="content-media",
        default_port=8915,
        description=(
            "Local multi-source AIGC media & document gallery (images, videos, Markdown, HTML) "
            "with live SSE directory sync and dynamic folder management."
        ),
        script_path=Path("/Users/chenxiang/Downloads/opus/_web/server.py"),
        working_dir=Path("/Users/chenxiang/Downloads/opus/_web"),
    ),
)

_STUDIO_DISPLAY_ORDER: tuple[str, ...] = (
    "media_lab",
    "ai_lab",
    "aigc-content-show",
    "drama_studio",
    "image_studio",
    "podcast_studio",
    "picturebook_studio",
    "speech_studio",
    "voice_companion",
    "knowledge_studio",
    "local_ai_hub",
    "math_studio",
    "english_studio",
    "timeseries_studio",
    "threejs_studio",
    "gallery3d_studio",
    "billiards_studio",
    "music_viz_studio",
)


class StudioSpec(BaseModel):
    """Discovered studio specification."""

    id: str
    name: str
    group: str
    port: int
    url: str
    description: str
    module: str
    entrypoint_path: str
    launch_kind: Literal["uvicorn", "python_script"] = "uvicorn"
    working_dir: str = ""
    python_bin: str = ""
    port_reassigned_from: int | None = None


class StudioDTO(BaseModel):
    """Studio status payload aligned with SPEC.md §3.11."""

    id: str
    name: str
    group: str
    port: int
    url: str
    description: str
    status: StudioStatus = "stopped"
    pid: int | None = None
    module: str = ""
    port_reassigned_from: int | None = None
    error: str | None = None


@dataclass
class _StudioEntry:
    spec: StudioSpec
    status: StudioStatus = "stopped"
    pid: int | None = None
    process: Any = None
    log_handle: IO[str] | None = None
    error: str | None = None

    def to_dto(self) -> StudioDTO:
        return StudioDTO(
            id=self.spec.id,
            name=self.spec.name,
            group=self.spec.group,
            port=self.spec.port,
            url=self.spec.url,
            description=self.spec.description,
            status=self.status,
            pid=self.pid,
            module=self.spec.module,
            port_reassigned_from=self.spec.port_reassigned_from,
            error=self.error,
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


async def _default_http_probe(url: str, timeout: float) -> tuple[int, dict[str, Any]]:
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(url)
        try:
            data = resp.json()
            if not isinstance(data, dict):
                data = {"data": data}
        except ValueError:
            data = {}
        return resp.status_code, data


def _resolve_studio_module(studio_dir: Path) -> tuple[str, Path] | None:
    """Inspect a studio directory and determine its uvicorn ASGI module path."""
    sid = studio_dir.name
    candidates = (
        (studio_dir / "app.py", f"web.{sid}.app"),
        (studio_dir / "backend" / "server.py", f"web.{sid}.backend.server"),
        (studio_dir / "server.py", f"web.{sid}.server"),
    )
    for file_path, module_path in candidates:
        if file_path.is_file():
            return module_path, file_path
    return None


class StudiosManager:
    """Discovers research-cli Web Studios and manages their uvicorn processes."""

    def __init__(
        self,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
        *,
        research_cli_root: Path | None = None,
        external_studios: list[ExternalStudioSpec] | None = None,
        spawner: StudioSpawner | None = None,
        http_probe: StudioHttpProbe | None = None,
        poll_interval_sec: float = 0.2,
        startup_timeout_sec: float = 15.0,
    ) -> None:
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self.research_cli_root = (
            research_cli_root
            or self.config.research_cli_root
            or Path(os.environ.get("RESEARCH_CLI_ROOT", str(DEFAULT_RESEARCH_CLI_ROOT))).expanduser()
        )
        if external_studios is not None:
            self._external_studios: list[ExternalStudioSpec] = list(external_studios)
        else:
            # Automatically include host standalone studios when running against the host research-cli root
            is_default_host_root = (
                self.research_cli_root.expanduser().resolve()
                == DEFAULT_RESEARCH_CLI_ROOT.expanduser().resolve()
            )
            self._external_studios = list(DEFAULT_EXTERNAL_STUDIOS) if is_default_host_root else []
        self._spawner = spawner or _default_spawner
        self._http_probe = http_probe or _default_http_probe
        self._poll_interval_sec = poll_interval_sec
        self._startup_timeout_sec = startup_timeout_sec
        self._lock = asyncio.Lock()
        self._entries: dict[str, _StudioEntry] = {}
        self.discover()

    def discover(self) -> list[StudioSpec]:
        """Scan RESEARCH_CLI_ROOT/web/ read-only and resolve unique ports."""
        web_dir = self.research_cli_root / "web"
        discovered_raw: dict[str, tuple[str, Path]] = {}

        if web_dir.is_dir():
            for child in sorted(web_dir.iterdir(), key=lambda p: p.name):
                if not child.is_dir() or child.name.startswith((".", "__")):
                    continue
                resolved = _resolve_studio_module(child)
                if resolved is not None:
                    discovered_raw[child.name] = resolved

        external_by_id: dict[str, ExternalStudioSpec] = {}
        for ext in self._external_studios:
            script = ext.script_path.expanduser()
            if script.is_file():
                external_by_id[ext.id] = ext

        all_discovered_ids = set(discovered_raw.keys()) | set(external_by_id.keys())

        # Order known studios first (preserving knowledge_studio before local_ai_hub so
        # knowledge_studio keeps 8909 and local_ai_hub is reassigned cleanly to 8914)
        ordered_ids = [sid for sid in _STUDIO_DISPLAY_ORDER if sid in all_discovered_ids]
        for sid in sorted(all_discovered_ids):
            if sid not in ordered_ids:
                ordered_ids.append(sid)

        used_ports: set[int] = set()
        next_dynamic_port = 8914
        specs: list[StudioSpec] = []

        for sid in ordered_ids:
            if sid in external_by_id:
                ext = external_by_id[sid]
                desired_port = ext.default_port
                name = ext.name
                group = ext.group
                description = ext.description
                module_path = ext.script_path.expanduser().name
                entrypoint_path = ext.script_path.expanduser().resolve()
                launch_kind: Literal["uvicorn", "python_script"] = "python_script"
                working_dir = str((ext.working_dir or entrypoint_path.parent).expanduser().resolve())
                python_bin = str(ext.python_bin.expanduser()) if ext.python_bin else sys.executable
            else:
                module_path, entrypoint_path = discovered_raw[sid]
                launch_kind = "uvicorn"
                working_dir = str(self.research_cli_root)
                python_bin = str(self.research_cli_root / ".venv" / "bin" / "python")
                meta = KNOWN_STUDIO_CATALOG.get(sid)
                if meta is not None:
                    desired_port = meta.default_port
                    name = meta.name
                    group = meta.group
                    description = meta.description
                else:
                    desired_port = next_dynamic_port
                    name = sid.replace("_", " ").title()
                    group = "content-media"
                    description = f"Web Studio at web/{sid}"

            assigned_port = desired_port
            reassigned_from: int | None = None
            if assigned_port in used_ports:
                reassigned_from = desired_port
                candidate = 8914
                while candidate in used_ports:
                    candidate += 1
                assigned_port = candidate
            used_ports.add(assigned_port)
            while next_dynamic_port in used_ports:
                next_dynamic_port += 1

            spec = StudioSpec(
                id=sid,
                name=name,
                group=group,
                port=assigned_port,
                url=f"http://127.0.0.1:{assigned_port}",
                description=description,
                module=module_path,
                entrypoint_path=str(entrypoint_path),
                launch_kind=launch_kind,
                working_dir=working_dir,
                python_bin=python_bin,
                port_reassigned_from=reassigned_from,
            )
            specs.append(spec)

            existing = self._entries.get(sid)
            if existing is not None:
                existing.spec = spec
            else:
                self._entries[sid] = _StudioEntry(spec=spec)

        # Prune entries no longer present on disk (if stopped)
        for sid in list(self._entries.keys()):
            if sid not in all_discovered_ids and self._entries[sid].status == "stopped":
                self._entries.pop(sid, None)

        return specs

    def _get_entry(self, studio_id: str) -> _StudioEntry:
        if studio_id not in self._entries:
            self.discover()
        if studio_id not in self._entries:
            available = ", ".join(self._entries.keys())
            raise KeyError(f"Unknown studio {studio_id!r}. Available: {available}")
        return self._entries[studio_id]

    @staticmethod
    def _close_log_handle(entry: _StudioEntry) -> None:
        if entry.log_handle is not None:
            try:
                entry.log_handle.close()
            except OSError:
                pass
            entry.log_handle = None

    def _reconcile_process(self, entry: _StudioEntry) -> None:
        if entry.process is not None:
            rc = entry.process.poll()
            if rc is not None:
                entry.process = None
                entry.pid = None
                self._close_log_handle(entry)
                if rc == 0:
                    entry.status = "stopped"
                    entry.error = None
                else:
                    entry.status = "error"
                    entry.error = f"Studio exited unexpectedly with code {rc}"

    def list_studios(self) -> list[StudioDTO]:
        """Return ordered StudioDTO list for all discovered studios."""
        self.discover()
        ordered_ids = [sid for sid in _STUDIO_DISPLAY_ORDER if sid in self._entries]
        for sid in sorted(self._entries):
            if sid not in ordered_ids:
                ordered_ids.append(sid)
        result: list[StudioDTO] = []
        for sid in ordered_ids:
            entry = self._entries[sid]
            self._reconcile_process(entry)
            result.append(entry.to_dto())
        return result

    def get_studio(self, studio_id: str) -> StudioDTO:
        """Return StudioDTO for a single studio."""
        entry = self._get_entry(studio_id)
        self._reconcile_process(entry)
        return entry.to_dto()

    def build_launch_command(self, studio_id: str) -> list[str]:
        """Build the launch argv for either a research-cli uvicorn studio or standalone Python script."""
        entry = self._get_entry(studio_id)
        if entry.spec.launch_kind == "python_script":
            python_bin = entry.spec.python_bin or sys.executable
            return [
                str(python_bin),
                entry.spec.entrypoint_path,
                "--host",
                "127.0.0.1",
                "--port",
                str(entry.spec.port),
            ]
        python_bin = entry.spec.python_bin or str(self.research_cli_root / ".venv" / "bin" / "python")
        return [
            str(python_bin),
            "-m",
            "uvicorn",
            f"{entry.spec.module}:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(entry.spec.port),
        ]

    async def probe_studio_http(self, studio_id: str, timeout: float = 1.5) -> bool:
        """Check whether the studio HTTP server responds on `/health` or `/`."""
        entry = self._get_entry(studio_id)
        for suffix in ("/health", "/"):
            try:
                code, _ = await self._http_probe(f"{entry.spec.url}{suffix}", timeout)
                if code < 500:
                    return True
            except (httpx.HTTPError, OSError, TimeoutError):
                continue
        return False

    async def start_studio(self, studio_id: str) -> StudioDTO:
        """Launch a Web Studio under RESEARCH_CLI_ROOT and wait until HTTP reachable."""
        async with self._lock:
            entry = self._get_entry(studio_id)
            self._reconcile_process(entry)

            if (
                entry.status == "running"
                and (entry.process is None or entry.process.poll() is None)
                and await self.probe_studio_http(studio_id, timeout=1.0)
            ):
                return entry.to_dto()

            # Check if an external instance is already serving on that port
            if await self.probe_studio_http(studio_id, timeout=0.8):
                entry.status = "running"
                entry.error = None
                return entry.to_dto()

            cmd = self.build_launch_command(studio_id)
            ensure_home_dirs(self.paths)
            log_path = self.paths.logs_dir / f"studio_{studio_id}.log"
            self._close_log_handle(entry)
            log_handle = log_path.open("a", encoding="utf-8")

            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            work_dir = entry.spec.working_dir or str(self.research_cli_root)
            if entry.spec.launch_kind == "uvicorn":
                existing_pp = env.get("PYTHONPATH", "")
                rc_str = str(self.research_cli_root)
                env["PYTHONPATH"] = f"{rc_str}{os.pathsep}{existing_pp}" if existing_pp else rc_str

            try:
                proc = self._spawner(cmd, work_dir, env, log_handle)
            except Exception as exc:
                log_handle.close()
                entry.status = "error"
                entry.error = f"Failed to spawn studio {studio_id}: {exc}"
                raise

            entry.process = proc
            entry.pid = getattr(proc, "pid", None)
            entry.log_handle = log_handle
            entry.error = None

            deadline = time.monotonic() + self._startup_timeout_sec
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    rc = proc.poll()
                    entry.process = None
                    entry.pid = None
                    entry.status = "error"
                    entry.error = f"Studio {studio_id} exited during startup (code {rc})"
                    self._close_log_handle(entry)
                    raise RuntimeError(entry.error)
                if await self.probe_studio_http(studio_id, timeout=1.0):
                    ready = True
                    break
                await asyncio.sleep(self._poll_interval_sec)

            if not ready:
                await self._stop_unlocked(studio_id)
                entry.status = "error"
                entry.error = f"Timed out waiting for studio {studio_id} at {entry.spec.url}"
                raise TimeoutError(entry.error)

            entry.status = "running"
            entry.error = None
            return entry.to_dto()

    async def _stop_unlocked(self, studio_id: str) -> StudioDTO:
        entry = self._get_entry(studio_id)
        proc = entry.process
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    await asyncio.to_thread(proc.wait, 3)
                except (subprocess.TimeoutExpired, TimeoutError, OSError):
                    proc.kill()
                    await asyncio.to_thread(proc.wait, 2)
            except (OSError, subprocess.SubprocessError) as exc:
                logger.debug("Failed stopping studio %s: %s", studio_id, exc)
        entry.process = None
        entry.pid = None
        entry.status = "stopped"
        entry.error = None
        self._close_log_handle(entry)
        return entry.to_dto()

    async def stop_studio(self, studio_id: str) -> StudioDTO:
        """Stop a running studio process."""
        async with self._lock:
            return await self._stop_unlocked(studio_id)

    async def shutdown_all(self) -> None:
        """Stop all running studio processes on daemon shutdown."""
        async with self._lock:
            for sid in list(self._entries.keys()):
                entry = self._entries[sid]
                if entry.process is not None or entry.status == "running":
                    await self._stop_unlocked(sid)
