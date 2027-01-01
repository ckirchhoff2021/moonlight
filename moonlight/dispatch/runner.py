"""Asynchronous external CLI TaskRunner with streaming logs, artifacts, and graceful cancellation."""

from __future__ import annotations

import asyncio
import os
import signal
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from moonlight.config import (
    MoonlightConfig,
    MoonlightPaths,
    load_config,
    redact_secrets,
)
from moonlight.dispatch.adapters import BuiltCommand, CLIRegistry
from moonlight.dispatch.parsers import (
    ExtractedArtifact,
    StreamChunk,
    detect_obsidian_closed_error,
    discover_extra_output_roots,
    extract_artifacts_from_text,
    is_artifact_path_allowed,
    parse_media_cli_json,
    parse_ndjson_line,
    parse_text_progress_line,
)
from moonlight.events import EventBus, EventType, MoonlightEvent
from moonlight.storage.db import ArtifactRecord, Storage, TaskRecord


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class TaskRunner:
    """Executes external CLI tasks asynchronously, streams progress, persists tasks/artifacts."""

    def __init__(
        self,
        storage: Storage,
        event_bus: EventBus,
        *,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
        adapters: CLIRegistry | None = None,
    ) -> None:
        self.storage = storage
        self.event_bus = event_bus
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self.adapters = adapters or CLIRegistry(paths=self.paths)

        self._active_procs: dict[str, asyncio.subprocess.Process] = {}
        self._active_tasks: dict[str, asyncio.Task[TaskRecord]] = {}
        self._cancelled_ids: set[str] = set()
        self._cancel_requested = self._cancelled_ids

    def _get_secrets(self) -> list[str]:
        return self.config.get_secret_values(paths=self.paths)

    def _redact(self, text: str) -> str:
        return redact_secrets(text, self._get_secrets())

    async def _emit(
        self,
        event_type: EventType,
        *,
        session_id: str | None,
        data: dict[str, Any],
    ) -> None:
        ev = MoonlightEvent(
            session_id=session_id or "",
            turn_id="",
            type=event_type,
            data=data,
        )
        topics = [f"task:{data['task_id']}"] if "task_id" in data else None
        await self.event_bus.publish(ev, topics=topics)

    async def submit(
        self,
        *,
        cli_name: str,
        prompt_or_args: str | list[str],
        cwd: str | Path | None = None,
        session_id: str | None = None,
        source: str = "user",
        background: bool = False,
        extra_args: list[str] | None = None,
        autonomous: bool = False,
        mode: str | None = None,
        model: str | None = None,
        env_overrides: dict[str, str] | None = None,
        timeout_sec: float | None = None,
        task_id: str | None = None,
    ) -> TaskRecord:
        """Build CLI command, create DB task record, and run either foreground or background."""
        built = self.adapters.build_command(
            cli_name,
            prompt_or_args,
            extra_args=extra_args,
            autonomous=autonomous,
            mode=mode,
            model=model,
        )
        resolved_cwd = str(Path(cwd or ".").expanduser().resolve())
        tid = task_id or uuid.uuid4().hex
        self.paths.logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.paths.logs_dir / f"task_{tid}.log"

        redacted_cmd = [self._redact(part) for part in built.argv]
        task = self.storage.create_task(
            task_id=tid,
            session_id=session_id,
            source=source,
            cli_name=built.cli_name,
            command=redacted_cmd,
            cwd=resolved_cwd,
            status="queued",
            stdout_log_path=str(log_path),
        )

        await self._emit(
            EventType.DISPATCH_TASK_CREATED,
            session_id=session_id,
            data={
                "task_id": task.id,
                "cli_name": built.cli_name,
                "command": redacted_cmd,
                "cwd": resolved_cwd,
                "source": source,
                "background": background,
                "status": "queued",
            },
        )

        coro = self._execute_task(
            task_id=task.id,
            built=built,
            cwd=resolved_cwd,
            session_id=session_id,
            log_path=log_path,
            env_overrides=env_overrides,
            timeout_sec=timeout_sec,
        )
        async_task = asyncio.create_task(coro, name=f"moonlight-task-{task.id}")
        self._active_tasks[task.id] = async_task

        if background:
            # Yield once so the subprocess starts scheduling promptly
            await asyncio.sleep(0)
            return self.storage.get_task(task.id) or task

        return await async_task

    async def wait(self, task_id: str, timeout: float | None = None) -> TaskRecord | None:
        """Wait for an in-flight background task to finish."""
        async_task = self._active_tasks.get(task_id)
        if async_task is None:
            return self.storage.get_task(task_id)
        if timeout is None:
            return await async_task
        return await asyncio.wait_for(asyncio.shield(async_task), timeout=timeout)

    async def cancel(
        self,
        task_id: str,
        *,
        step_timeout_sec: float = 3.0,
    ) -> TaskRecord | None:
        """Gracefully cancel a running or queued task via SIGINT (3s) -> SIGTERM (3s) -> SIGKILL."""
        task = self.storage.get_task(task_id)
        if task is None:
            return None

        self._cancelled_ids.add(task_id)
        proc = self._active_procs.get(task_id)

        if proc is not None and proc.returncode is None:
            await self._terminate_process_gracefully(proc, step_timeout_sec=step_timeout_sec)

        async_task = self._active_tasks.get(task_id)
        if async_task is not None and not async_task.done():
            try:
                await asyncio.wait_for(async_task, timeout=max(0.2, step_timeout_sec))
            except TimeoutError:
                late_proc = self._active_procs.get(task_id)
                if late_proc is not None and late_proc.returncode is None:
                    await self._terminate_process_gracefully(
                        late_proc, step_timeout_sec=step_timeout_sec
                    )
                if not async_task.done():
                    async_task.cancel()
                    try:
                        await async_task
                    except asyncio.CancelledError:
                        pass

        updated = self.storage.get_task(task_id)
        if updated is not None and updated.status in {"queued", "running"}:
            updated = self.storage.update_task(
                task_id,
                status="cancelled",
                summary=updated.summary or "Task cancelled by user",
                finished_at=_utc_now(),
            )
            await self._emit(
                EventType.DISPATCH_TASK_COMPLETED,
                session_id=updated.session_id if updated else task.session_id,
                data={
                    "task_id": task_id,
                    "cli_name": task.cli_name,
                    "status": "cancelled",
                    "exit_code": updated.exit_code if updated else None,
                    "summary": updated.summary if updated else "Task cancelled by user",
                    "artifacts": updated.artifacts if updated else [],
                },
            )
        return updated

    async def _terminate_process_gracefully(
        self,
        proc: asyncio.subprocess.Process,
        *,
        step_timeout_sec: float = 3.0,
    ) -> None:
        if proc.returncode is not None:
            return

        # Step 1: SIGINT
        try:
            proc.send_signal(signal.SIGINT)
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=step_timeout_sec)
            return
        except TimeoutError:
            pass

        if proc.returncode is not None:
            return

        # Step 2: SIGTERM
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=step_timeout_sec)
            return
        except TimeoutError:
            pass

        if proc.returncode is not None:
            return

        # Step 3: SIGKILL
        try:
            proc.kill()
        except ProcessLookupError:
            return
        await proc.wait()

    async def _execute_task(
        self,
        *,
        task_id: str,
        built: BuiltCommand,
        cwd: str,
        session_id: str | None,
        log_path: Path,
        env_overrides: dict[str, str] | None,
        timeout_sec: float | None,
    ) -> TaskRecord:
        started_at = _utc_now()
        self.storage.update_task(task_id, status="running", started_at=started_at)

        env = os.environ.copy()
        resolved_env, _ = self.config.resolve_env_all(paths=self.paths)
        env.update(resolved_env)
        if built.extra_env:
            env.update(built.extra_env)
        if env_overrides:
            env.update(env_overrides)

        stdout_lines: list[str] = []
        stderr_lines: list[str] = []
        stream_chunks: list[StreamChunk] = []
        exit_code: int | None = None
        spawn_error: str | None = None

        if task_id in self._cancelled_ids:
            finished = self.storage.update_task(
                task_id,
                status="cancelled",
                summary="Task cancelled before execution",
                finished_at=_utc_now(),
            )
            await self._emit(
                EventType.DISPATCH_TASK_COMPLETED,
                session_id=session_id,
                data={
                    "task_id": task_id,
                    "cli_name": built.cli_name,
                    "status": "cancelled",
                    "exit_code": None,
                    "summary": "Task cancelled before execution",
                    "artifacts": [],
                    "stdout_log_path": str(log_path),
                },
            )
            self._active_tasks.pop(task_id, None)
            self._cancelled_ids.discard(task_id)
            assert finished is not None
            return finished

        try:
            proc = await asyncio.create_subprocess_exec(
                *built.argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
            )
            self._active_procs[task_id] = proc
        except OSError as exc:
            spawn_error = self._redact(f"Failed to launch {built.cli_name}: {exc}")
            log_path.write_text(spawn_error + "\n", encoding="utf-8")
            final_status = "cancelled" if task_id in self._cancelled_ids else "failed"
            summary_msg = (
                "Task cancelled by user" if final_status == "cancelled" else spawn_error
            )
            finished = self.storage.update_task(
                task_id,
                status=final_status,
                exit_code=-1,
                summary=summary_msg,
                finished_at=_utc_now(),
            )
            await self._emit(
                EventType.DISPATCH_TASK_COMPLETED,
                session_id=session_id,
                data={
                    "task_id": task_id,
                    "cli_name": built.cli_name,
                    "status": final_status,
                    "exit_code": -1,
                    "summary": summary_msg,
                    "artifacts": [],
                },
            )
            self._active_tasks.pop(task_id, None)
            self._cancelled_ids.discard(task_id)
            assert finished is not None
            return finished

        if task_id in self._cancelled_ids:
            await self._terminate_process_gracefully(proc)
            self._active_procs.pop(task_id, None)
            finished = self.storage.update_task(
                task_id,
                status="cancelled",
                exit_code=proc.returncode,
                summary="Task cancelled by user",
                finished_at=_utc_now(),
            )
            await self._emit(
                EventType.DISPATCH_TASK_COMPLETED,
                session_id=session_id,
                data={
                    "task_id": task_id,
                    "cli_name": built.cli_name,
                    "status": "cancelled",
                    "exit_code": proc.returncode,
                    "summary": "Task cancelled by user",
                    "artifacts": [],
                    "stdout_log_path": str(log_path),
                },
            )
            self._active_tasks.pop(task_id, None)
            self._cancelled_ids.discard(task_id)
            assert finished is not None
            return finished

        secrets = self._get_secrets()
        log_lock = asyncio.Lock()

        with log_path.open("w", encoding="utf-8") as log_file:

            async def _drain_stream(
                stream: asyncio.StreamReader | None,
                stream_name: str,
                collector: list[str],
            ) -> None:
                if stream is None:
                    return
                while True:
                    raw_line = await stream.readline()
                    if not raw_line:
                        break
                    decoded = raw_line.decode("utf-8", errors="replace")
                    redacted = redact_secrets(decoded, secrets)
                    collector.append(redacted)
                    async with log_lock:
                        log_file.write(f"[{stream_name}] {redacted}")
                        if not redacted.endswith("\n"):
                            log_file.write("\n")
                        log_file.flush()

                    stripped = redacted.rstrip("\r\n")
                    chunk: StreamChunk | None
                    if stream_name == "stdout" and built.output_format == "ndjson":
                        chunk = parse_ndjson_line(
                            stripped,
                            built.cli_name,
                            base_cwd=Path(cwd),
                            outputs_root=self.config.outputs_root,
                        )
                    else:
                        chunk = parse_text_progress_line(stripped)

                    if chunk is not None:
                        stream_chunks.append(chunk)
                        await self._emit(
                            EventType.DISPATCH_TASK_PROGRESS,
                            session_id=session_id,
                            data={
                                "task_id": task_id,
                                "cli_name": built.cli_name,
                                "stream": stream_name,
                                "line": stripped,
                                "chunk": chunk.model_dump(mode="json"),
                            },
                        )

            try:
                drain_coro = asyncio.gather(
                    _drain_stream(proc.stdout, "stdout", stdout_lines),
                    _drain_stream(proc.stderr, "stderr", stderr_lines),
                    proc.wait(),
                )
                if timeout_sec is not None:
                    await asyncio.wait_for(drain_coro, timeout=timeout_sec)
                else:
                    await drain_coro
                exit_code = proc.returncode
            except TimeoutError:
                await self._terminate_process_gracefully(proc)
                exit_code = proc.returncode
                spawn_error = f"Task timed out after {timeout_sec}s"
            except asyncio.CancelledError:
                await self._terminate_process_gracefully(proc)
                self._cancelled_ids.add(task_id)
                exit_code = proc.returncode
            finally:
                self._active_procs.pop(task_id, None)

        stdout_text = "".join(stdout_lines)
        stderr_text = "".join(stderr_lines)
        combined_text = "\n".join(part for part in (stdout_text, stderr_text) if part)

        extracted_artifacts: list[ExtractedArtifact] = []
        summary = ""

        extra_roots = discover_extra_output_roots()
        if built.output_format == "json" and stdout_text.strip():
            parsed_json = parse_media_cli_json(
                stdout_text,
                base_cwd=Path(cwd),
                outputs_root=self.config.outputs_root,
                extra_roots=extra_roots,
            )
            summary = parsed_json.summary
            extracted_artifacts.extend(parsed_json.artifacts)
            if not parsed_json.ok and parsed_json.error:
                summary = f"{summary} ({parsed_json.error})" if summary else parsed_json.error
        else:
            for chunk in stream_chunks:
                if chunk.artifacts:
                    extracted_artifacts.extend(chunk.artifacts)
            # Pick last meaningful result/text chunk as summary if NDJSON
            for chunk in reversed(stream_chunks):
                if chunk.stream_type in {"result", "text", "error"} and chunk.text.strip():
                    summary = chunk.text.strip()
                    break

        extracted_artifacts.extend(
            extract_artifacts_from_text(
                combined_text,
                base_cwd=Path(cwd),
                outputs_root=self.config.outputs_root,
                extra_roots=extra_roots,
            )
        )

        # Deduplicate artifacts by path, enforce realpath containment, and persist to SQLite
        persisted_artifacts: list[ArtifactRecord] = []
        seen_paths: set[str] = set()
        cwd_path = Path(cwd)
        for item in extracted_artifacts:
            if item.path in seen_paths:
                continue
            if not is_artifact_path_allowed(
                item.path,
                base_cwd=cwd_path,
                outputs_root=self.config.outputs_root,
                extra_roots=extra_roots,
            ):
                continue
            seen_paths.add(item.path)
            art_rec = self.storage.create_artifact(
                session_id=session_id,
                task_id=task_id,
                kind=item.kind,
                path=item.path,
                mime_type=item.mime_type,
                title=item.title or Path(item.path).name,
                metadata=item.metadata,
            )
            persisted_artifacts.append(art_rec)
            await self._emit(
                EventType.ARTIFACT_CREATED,
                session_id=session_id,
                data={
                    "task_id": task_id,
                    "artifact": art_rec.model_dump(mode="json"),
                },
            )

        was_cancelled = task_id in self._cancelled_ids
        if was_cancelled:
            final_status = "cancelled"
            summary = summary or "Task cancelled by user"
        elif spawn_error:
            final_status = "failed"
            summary = spawn_error
        elif exit_code == 0:
            final_status = "succeeded"
            if not summary:
                summary = f"{built.cli_name} completed successfully"
        else:
            final_status = "failed"
            if built.cli_name == "obsidian" and detect_obsidian_closed_error(combined_text):
                summary = (
                    "Obsidian desktop app is closed or unreachable; "
                    "fall back to KnowledgeEngine direct file operations."
                )
            elif not summary:
                tail = (stderr_text or stdout_text).strip().splitlines()
                summary = tail[-1] if tail else f"{built.cli_name} exited with code {exit_code}"

        summary = self._redact(summary)[:2000]
        artifact_dicts = [a.model_dump(mode="json") for a in persisted_artifacts]

        finished = self.storage.update_task(
            task_id,
            status=final_status,  # type: ignore[arg-type]
            exit_code=exit_code,
            summary=summary,
            artifacts=artifact_dicts,
            finished_at=_utc_now(),
        )

        await self._emit(
            EventType.DISPATCH_TASK_COMPLETED,
            session_id=session_id,
            data={
                "task_id": task_id,
                "cli_name": built.cli_name,
                "status": final_status,
                "exit_code": exit_code,
                "summary": summary,
                "artifacts": artifact_dicts,
                "stdout_log_path": str(log_path),
            },
        )

        self._active_tasks.pop(task_id, None)
        self._cancelled_ids.discard(task_id)
        assert finished is not None
        return finished

    def get_logs(self, task_id: str, *, tail_lines: int = 200) -> str:
        """Read task log file (redacted)."""
        task = self.storage.get_task(task_id)
        log_path = (
            Path(task.stdout_log_path)
            if task and task.stdout_log_path
            else self.paths.logs_dir / f"task_{task_id}.log"
        )
        if not log_path.is_file():
            return ""
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if tail_lines > 0:
            lines = lines[-tail_lines:]
        return self._redact("\n".join(lines))
