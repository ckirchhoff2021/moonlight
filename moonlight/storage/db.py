"""SQLite storage layer for Moonlight with WAL mode, RLock thread safety, and secret redaction."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Literal, Self

from pydantic import BaseModel, Field

from moonlight.config import redact_secrets

ApprovalStatus = Literal["pending", "allow_once", "allow_session", "deny"]
TaskStatus = Literal["queued", "running", "succeeded", "failed", "cancelled"]
ProposalTier = Literal["L1", "L2", "L3"]
ProposalStatus = Literal["pending", "approved", "rejected", "rolled_back"]
AutomationScheduleKind = Literal["cron", "interval", "once"]
AutomationActionKind = Literal["agent_prompt", "cli_dispatch", "capability_check"]
AutomationRunStatus = Literal["running", "succeeded", "failed"]


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _new_id() -> str:
    return uuid.uuid4().hex


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return default


class SessionRecord(BaseModel):
    id: str
    title: str
    cwd: str
    engine: str
    mode: str
    model_override: str | None = None
    pinned: bool = False
    archived: bool = False
    token_usage: dict[str, int] = Field(
        default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    )
    created_at: str
    updated_at: str


class MessageRecord(BaseModel):
    id: str
    session_id: str
    turn_id: str = ""
    role: str
    content: str = ""
    thinking: str = ""
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    feedback: int | None = None
    created_at: str


class EventRecord(BaseModel):
    id: int
    session_id: str
    turn_id: str = ""
    type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class ApprovalRecord(BaseModel):
    id: str
    session_id: str
    turn_id: str = ""
    tool_name: str
    action_category: str = "shell"
    args: dict[str, Any] = Field(default_factory=dict)
    command_preview: str = ""
    status: ApprovalStatus = "pending"
    reason: str = ""
    created_at: str
    resolved_at: str | None = None


class TaskRecord(BaseModel):
    id: str
    session_id: str | None = None
    source: str = "user"
    cli_name: str = ""
    command: list[str] = Field(default_factory=list)
    cwd: str = "."
    status: TaskStatus = "queued"
    exit_code: int | None = None
    stdout_log_path: str = ""
    summary: str = ""
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None


class ArtifactRecord(BaseModel):
    id: str
    session_id: str | None = None
    task_id: str | None = None
    kind: str = "file"
    path: str
    mime_type: str = "application/octet-stream"
    title: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class MemoryRecord(BaseModel):
    id: str
    layer: str = "episodic"
    scope_cwd: str = ""
    title: str = ""
    content: str = ""
    source_session_id: str | None = None
    confidence: float = 0.8
    hit_count: int = 0
    pinned: bool = False
    embedding_blob: bytes | None = None
    created_at: str
    updated_at: str


class TraceRecord(BaseModel):
    id: str
    session_id: str = ""
    turn_id: str = ""
    skill_name: str = ""
    engine: str = ""
    model_used: str = ""
    tool_sequence: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    step_count: int = 0
    duration_ms: int = 0
    feedback: int | None = None
    created_at: str


class EvolutionProposalRecord(BaseModel):
    id: str
    tier: ProposalTier
    target_type: str = ""
    target_path: str = ""
    summary: str = ""
    diff_text: str = ""
    metrics_before: dict[str, Any] = Field(default_factory=dict)
    metrics_after: dict[str, Any] = Field(default_factory=dict)
    status: ProposalStatus = "pending"
    snapshot_path: str = ""
    created_at: str
    resolved_at: str | None = None


class AutomationRecord(BaseModel):
    id: str
    name: str
    description: str = ""
    enabled: bool = True
    schedule_kind: AutomationScheduleKind = "cron"
    cron_expr: str = ""
    interval_minutes: int | None = None
    run_at: str | None = None
    action_kind: AutomationActionKind = "agent_prompt"
    prompt: str = ""
    cwd: str = "."
    engine: str = "deepagents"
    mode: str = "accept-edits"
    model_override: str | None = None
    cli_name: str = ""
    cli_args: list[str] = Field(default_factory=list)
    reuse_session: bool = False
    session_id: str | None = None
    max_runs: int | None = None
    run_count: int = 0
    last_run_at: str | None = None
    last_status: str = ""
    last_summary: str = ""
    next_run_at: str | None = None
    created_at: str
    updated_at: str


class AutomationRunRecord(BaseModel):
    id: str
    automation_id: str
    trigger: Literal["schedule", "manual"] = "schedule"
    status: AutomationRunStatus = "running"
    session_id: str | None = None
    task_id: str | None = None
    summary: str = ""
    error: str = ""
    duration_ms: int = 0
    started_at: str
    finished_at: str | None = None


class Storage:
    """Thread-safe SQLite repository covering all 9 Moonlight tables."""

    def __init__(
        self,
        db_path: Path | str,
        secret_values_provider: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._secret_provider = secret_values_provider
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        schema_sql = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")
        with self._lock:
            self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.execute("PRAGMA foreign_keys = ON;")
            self._conn.execute("PRAGMA busy_timeout = 5000;")
            self._conn.executescript(schema_sql)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _redact(self, text: str) -> str:
        secrets = self._secret_provider() if self._secret_provider else None
        return redact_secrets(text, secrets)

    def _redact_value(self, value: Any, secrets: list[str] | None) -> Any:
        if isinstance(value, str):
            return redact_secrets(value, secrets)
        if isinstance(value, dict):
            return {
                (redact_secrets(k, secrets) if isinstance(k, str) else k): self._redact_value(
                    v, secrets
                )
                for k, v in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self._redact_value(item, secrets) for item in value]
        return value

    def _redact_json(self, value: Any) -> str:
        secrets = list(self._secret_provider()) if self._secret_provider else None
        redacted_obj = self._redact_value(value, secrets)
        return redact_secrets(_json_dumps(redacted_obj), secrets)

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------

    def create_session(
        self,
        *,
        session_id: str | None = None,
        title: str = "New Session",
        cwd: str = ".",
        engine: str = "deepagents",
        mode: str = "accept-edits",
        model_override: str | None = None,
        pinned: bool = False,
    ) -> SessionRecord:
        sid = session_id or _new_id()
        now = _utc_now()
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions (
                    id, title, cwd, engine, mode, model_override, pinned, archived,
                    token_usage_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    sid,
                    self._redact(title),
                    cwd,
                    engine,
                    mode,
                    model_override,
                    1 if pinned else 0,
                    _json_dumps(usage),
                    now,
                    now,
                ),
            )
            self._conn.commit()
        rec = self.get_session(sid)
        assert rec is not None
        return rec

    def get_session(self, session_id: str) -> SessionRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return self._row_to_session(row) if row else None

    def list_sessions(
        self,
        *,
        include_archived: bool = False,
        cwd: str | None = None,
        limit: int = 100,
    ) -> list[SessionRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if not include_archived:
            clauses.append("archived = 0")
        if cwd is not None:
            clauses.append("cwd = ?")
            params.append(cwd)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM sessions
            {where}
            ORDER BY pinned DESC, updated_at DESC
            LIMIT ?
        """
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_session(r) for r in rows]

    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        cwd: str | None = None,
        engine: str | None = None,
        mode: str | None = None,
        model_override: str | None = ...,  # type: ignore[assignment]
        pinned: bool | None = None,
        archived: bool | None = None,
        token_usage: dict[str, int] | None = None,
    ) -> SessionRecord | None:
        updates: list[str] = []
        params: list[Any] = []
        if title is not None:
            updates.append("title = ?")
            params.append(self._redact(title))
        if cwd is not None:
            updates.append("cwd = ?")
            params.append(cwd)
        if engine is not None:
            updates.append("engine = ?")
            params.append(engine)
        if mode is not None:
            updates.append("mode = ?")
            params.append(mode)
        if model_override is not ...:
            updates.append("model_override = ?")
            params.append(model_override)
        if pinned is not None:
            updates.append("pinned = ?")
            params.append(1 if pinned else 0)
        if archived is not None:
            updates.append("archived = ?")
            params.append(1 if archived else 0)
        if token_usage is not None:
            updates.append("token_usage_json = ?")
            params.append(_json_dumps(token_usage))

        if not updates:
            return self.get_session(session_id)

        updates.append("updated_at = ?")
        params.append(_utc_now())
        params.append(session_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE sessions SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            self._conn.commit()
        return self.get_session(session_id)

    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            self._conn.commit()
            return cur.rowcount > 0

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> SessionRecord:
        return SessionRecord(
            id=row["id"],
            title=row["title"],
            cwd=row["cwd"],
            engine=row["engine"],
            mode=row["mode"],
            model_override=row["model_override"],
            pinned=bool(row["pinned"]),
            archived=bool(row["archived"]),
            token_usage=_json_loads(
                row["token_usage_json"],
                {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            ),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------

    def add_message(
        self,
        session_id: str,
        *,
        role: str,
        content: str = "",
        thinking: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        turn_id: str = "",
        feedback: int | None = None,
        message_id: str | None = None,
    ) -> MessageRecord:
        mid = message_id or _new_id()
        now = _utc_now()
        redacted_content = self._redact(content)
        redacted_thinking = self._redact(thinking)
        redacted_tool_calls = self._redact_json(tool_calls or [])
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO messages (
                    id, session_id, turn_id, role, content, thinking, tool_calls_json, feedback, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    session_id,
                    turn_id,
                    role,
                    redacted_content,
                    redacted_thinking,
                    redacted_tool_calls,
                    feedback,
                    now,
                ),
            )
            self._conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, session_id),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM messages WHERE id = ?", (mid,)).fetchone()
        assert row is not None
        return self._row_to_message(row)

    def get_message(self, message_id: str) -> MessageRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM messages WHERE id = ?", (message_id,)
            ).fetchone()
        return self._row_to_message(row) if row else None

    def list_messages(self, session_id: str, limit: int = 500) -> list[MessageRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE session_id = ? ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        return [self._row_to_message(r) for r in rows]

    def update_message_feedback(self, message_id: str, feedback: int | None) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE messages SET feedback = ? WHERE id = ?",
                (feedback, message_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> MessageRecord:
        return MessageRecord(
            id=row["id"],
            session_id=row["session_id"],
            turn_id=row["turn_id"],
            role=row["role"],
            content=row["content"],
            thinking=row["thinking"],
            tool_calls=_json_loads(row["tool_calls_json"], []),
            feedback=row["feedback"],
            created_at=row["created_at"],
        )

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    def append_event(
        self,
        session_id: str,
        *,
        event_type: str,
        payload: dict[str, Any] | None = None,
        turn_id: str = "",
        created_at: str | None = None,
    ) -> EventRecord:
        now = created_at or _utc_now()
        payload_json = self._redact_json(payload or {})
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO events (session_id, turn_id, type, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, turn_id, event_type, payload_json, now),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM events WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
        assert row is not None
        return EventRecord(
            id=row["id"],
            session_id=row["session_id"],
            turn_id=row["turn_id"],
            type=row["type"],
            payload=_json_loads(row["payload_json"], {}),
            created_at=row["created_at"],
        )

    def list_events(
        self,
        session_id: str,
        *,
        after_id: int = 0,
        limit: int = 1000,
    ) -> list[EventRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE session_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
                (session_id, after_id, limit),
            ).fetchall()
        return [
            EventRecord(
                id=r["id"],
                session_id=r["session_id"],
                turn_id=r["turn_id"],
                type=r["type"],
                payload=_json_loads(r["payload_json"], {}),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Approvals
    # ------------------------------------------------------------------

    def create_approval(
        self,
        session_id: str,
        *,
        tool_name: str,
        action_category: str = "shell",
        args: dict[str, Any] | None = None,
        command_preview: str = "",
        turn_id: str = "",
        approval_id: str | None = None,
    ) -> ApprovalRecord:
        aid = approval_id or _new_id()
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO approvals (
                    id, session_id, turn_id, tool_name, action_category,
                    args_json, command_preview, status, reason, created_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', '', ?, NULL)
                """,
                (
                    aid,
                    session_id,
                    turn_id,
                    tool_name,
                    action_category,
                    self._redact_json(args or {}),
                    self._redact(command_preview),
                    now,
                ),
            )
            self._conn.commit()
        rec = self.get_approval(aid)
        assert rec is not None
        return rec

    def get_approval(self, approval_id: str) -> ApprovalRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
        return self._row_to_approval(row) if row else None

    def list_approvals(
        self,
        session_id: str | None = None,
        *,
        status: ApprovalStatus | None = None,
    ) -> list[ApprovalRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM approvals {where} ORDER BY created_at DESC", params
            ).fetchall()
        return [self._row_to_approval(r) for r in rows]

    def resolve_approval(
        self,
        approval_id: str,
        *,
        status: ApprovalStatus,
        reason: str = "",
    ) -> ApprovalRecord | None:
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                "UPDATE approvals SET status = ?, reason = ?, resolved_at = ? WHERE id = ?",
                (status, self._redact(reason), now, approval_id),
            )
            self._conn.commit()
        return self.get_approval(approval_id)

    @staticmethod
    def _row_to_approval(row: sqlite3.Row) -> ApprovalRecord:
        return ApprovalRecord(
            id=row["id"],
            session_id=row["session_id"],
            turn_id=row["turn_id"],
            tool_name=row["tool_name"],
            action_category=row["action_category"],
            args=_json_loads(row["args_json"], {}),
            command_preview=row["command_preview"],
            status=row["status"],
            reason=row["reason"],
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def create_task(
        self,
        *,
        source: str = "user",
        cli_name: str = "",
        command: list[str] | None = None,
        cwd: str = ".",
        session_id: str | None = None,
        status: TaskStatus = "queued",
        stdout_log_path: str = "",
        task_id: str | None = None,
    ) -> TaskRecord:
        tid = task_id or _new_id()
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO tasks (
                    id, session_id, source, cli_name, command_json, cwd, status,
                    exit_code, stdout_log_path, summary, artifacts_json,
                    created_at, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, '', '[]', ?, NULL, NULL)
                """,
                (
                    tid,
                    session_id,
                    source,
                    cli_name,
                    self._redact_json(command or []),
                    cwd,
                    status,
                    stdout_log_path,
                    now,
                ),
            )
            self._conn.commit()
        rec = self.get_task(tid)
        assert rec is not None
        return rec

    def get_task(self, task_id: str) -> TaskRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(
        self,
        *,
        session_id: str | None = None,
        status: TaskStatus | None = None,
        cli_name: str | None = None,
        limit: int = 100,
    ) -> list[TaskRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if cli_name is not None:
            clauses.append("cli_name = ?")
            params.append(cli_name)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM tasks {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def update_task(
        self,
        task_id: str,
        *,
        status: TaskStatus | None = None,
        exit_code: int | None = ...,  # type: ignore[assignment]
        stdout_log_path: str | None = None,
        summary: str | None = None,
        artifacts: list[dict[str, Any]] | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> TaskRecord | None:
        updates: list[str] = []
        params: list[Any] = []
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if exit_code is not ...:
            updates.append("exit_code = ?")
            params.append(exit_code)
        if stdout_log_path is not None:
            updates.append("stdout_log_path = ?")
            params.append(stdout_log_path)
        if summary is not None:
            updates.append("summary = ?")
            params.append(self._redact(summary))
        if artifacts is not None:
            updates.append("artifacts_json = ?")
            params.append(self._redact_json(artifacts))
        if started_at is not None:
            updates.append("started_at = ?")
            params.append(started_at)
        if finished_at is not None:
            updates.append("finished_at = ?")
            params.append(finished_at)

        if not updates:
            return self.get_task(task_id)

        params.append(task_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE tasks SET {', '.join(updates)} WHERE id = ?", params
            )
            self._conn.commit()
        return self.get_task(task_id)

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            id=row["id"],
            session_id=row["session_id"],
            source=row["source"],
            cli_name=row["cli_name"],
            command=_json_loads(row["command_json"], []),
            cwd=row["cwd"],
            status=row["status"],
            exit_code=row["exit_code"],
            stdout_log_path=row["stdout_log_path"],
            summary=row["summary"],
            artifacts=_json_loads(row["artifacts_json"], []),
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    # ------------------------------------------------------------------
    # Artifacts
    # ------------------------------------------------------------------

    def create_artifact(
        self,
        *,
        path: str,
        kind: str = "file",
        mime_type: str = "application/octet-stream",
        title: str = "",
        session_id: str | None = None,
        task_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        artifact_id: str | None = None,
    ) -> ArtifactRecord:
        aid = artifact_id or _new_id()
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO artifacts (
                    id, session_id, task_id, kind, path, mime_type, title, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    session_id,
                    task_id,
                    kind,
                    path,
                    mime_type,
                    self._redact(title),
                    self._redact_json(metadata or {}),
                    now,
                ),
            )
            self._conn.commit()
        rec = self.get_artifact(aid)
        assert rec is not None
        return rec

    def get_artifact(self, artifact_id: str) -> ArtifactRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM artifacts WHERE id = ?", (artifact_id,)
            ).fetchone()
        return self._row_to_artifact(row) if row else None

    def list_artifacts(
        self,
        *,
        session_id: str | None = None,
        task_id: str | None = None,
        limit: int = 200,
    ) -> list[ArtifactRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(task_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM artifacts {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_artifact(r) for r in rows]

    @staticmethod
    def _row_to_artifact(row: sqlite3.Row) -> ArtifactRecord:
        return ArtifactRecord(
            id=row["id"],
            session_id=row["session_id"],
            task_id=row["task_id"],
            kind=row["kind"],
            path=row["path"],
            mime_type=row["mime_type"],
            title=row["title"],
            metadata=_json_loads(row["metadata_json"], {}),
            created_at=row["created_at"],
        )

    # ------------------------------------------------------------------
    # Memories
    # ------------------------------------------------------------------

    def create_memory(
        self,
        *,
        title: str,
        content: str,
        layer: str = "episodic",
        scope_cwd: str = "",
        source_session_id: str | None = None,
        confidence: float = 0.8,
        pinned: bool = False,
        embedding_blob: bytes | None = None,
        memory_id: str | None = None,
    ) -> MemoryRecord:
        mid = memory_id or _new_id()
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO memories (
                    id, layer, scope_cwd, title, content, source_session_id,
                    confidence, hit_count, pinned, embedding_blob, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (
                    mid,
                    layer,
                    scope_cwd,
                    self._redact(title),
                    self._redact(content),
                    source_session_id,
                    confidence,
                    1 if pinned else 0,
                    embedding_blob,
                    now,
                    now,
                ),
            )
            self._conn.commit()
        rec = self.get_memory(mid)
        assert rec is not None
        return rec

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memories WHERE id = ?", (memory_id,)
            ).fetchone()
        return self._row_to_memory(row) if row else None

    def list_memories(
        self,
        *,
        layer: str | None = None,
        scope_cwd: str | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> list[MemoryRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if layer is not None:
            clauses.append("layer = ?")
            params.append(layer)
        if scope_cwd is not None:
            clauses.append("(scope_cwd = ? OR scope_cwd = '')")
            params.append(scope_cwd)
        if query:
            clauses.append("(title LIKE ? OR content LIKE ?)")
            like = f"%{query}%"
            params.extend([like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT * FROM memories {where}
                ORDER BY pinned DESC, hit_count DESC, updated_at DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        return [self._row_to_memory(r) for r in rows]

    def update_memory(
        self,
        memory_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        layer: str | None = None,
        confidence: float | None = None,
        pinned: bool | None = None,
        embedding_blob: bytes | None = ...,  # type: ignore[assignment]
    ) -> MemoryRecord | None:
        updates: list[str] = []
        params: list[Any] = []
        if title is not None:
            updates.append("title = ?")
            params.append(self._redact(title))
        if content is not None:
            updates.append("content = ?")
            params.append(self._redact(content))
        if layer is not None:
            updates.append("layer = ?")
            params.append(layer)
        if confidence is not None:
            updates.append("confidence = ?")
            params.append(confidence)
        if pinned is not None:
            updates.append("pinned = ?")
            params.append(1 if pinned else 0)
        if embedding_blob is not ...:
            updates.append("embedding_blob = ?")
            params.append(embedding_blob)

        if not updates:
            return self.get_memory(memory_id)

        updates.append("updated_at = ?")
        params.append(_utc_now())
        params.append(memory_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE memories SET {', '.join(updates)} WHERE id = ?", params
            )
            self._conn.commit()
        return self.get_memory(memory_id)

    def increment_memory_hit(self, memory_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE memories SET hit_count = hit_count + 1 WHERE id = ?",
                (memory_id,),
            )
            self._conn.commit()

    def delete_memory(self, memory_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            self._conn.commit()
            return cur.rowcount > 0

    @staticmethod
    def _row_to_memory(row: sqlite3.Row) -> MemoryRecord:
        return MemoryRecord(
            id=row["id"],
            layer=row["layer"],
            scope_cwd=row["scope_cwd"],
            title=row["title"],
            content=row["content"],
            source_session_id=row["source_session_id"],
            confidence=row["confidence"],
            hit_count=row["hit_count"],
            pinned=bool(row["pinned"]),
            embedding_blob=row["embedding_blob"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # ------------------------------------------------------------------
    # Traces
    # ------------------------------------------------------------------

    def create_trace(
        self,
        *,
        session_id: str = "",
        turn_id: str = "",
        skill_name: str = "",
        engine: str = "",
        model_used: str = "",
        tool_sequence: list[dict[str, Any]] | None = None,
        errors: list[str] | None = None,
        step_count: int = 0,
        duration_ms: int = 0,
        feedback: int | None = None,
        trace_id: str | None = None,
    ) -> TraceRecord:
        tid = trace_id or _new_id()
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO traces (
                    id, session_id, turn_id, skill_name, engine, model_used,
                    tool_sequence_json, errors_json, step_count, duration_ms, feedback, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    session_id,
                    turn_id,
                    skill_name,
                    engine,
                    model_used,
                    self._redact_json(tool_sequence or []),
                    self._redact_json(errors or []),
                    step_count,
                    duration_ms,
                    feedback,
                    now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM traces WHERE id = ?", (tid,)).fetchone()
        assert row is not None
        return self._row_to_trace(row)

    def get_trace(self, trace_id: str) -> TraceRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM traces WHERE id = ?", (trace_id,)
            ).fetchone()
        return self._row_to_trace(row) if row else None

    def list_traces(
        self,
        *,
        session_id: str | None = None,
        skill_name: str | None = None,
        limit: int = 200,
    ) -> list[TraceRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if skill_name is not None:
            clauses.append("skill_name = ?")
            params.append(skill_name)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM traces {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_trace(r) for r in rows]

    def update_trace_feedback(self, trace_id: str, feedback: int | None) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE traces SET feedback = ? WHERE id = ?", (feedback, trace_id)
            )
            self._conn.commit()
            return cur.rowcount > 0

    @staticmethod
    def _row_to_trace(row: sqlite3.Row) -> TraceRecord:
        return TraceRecord(
            id=row["id"],
            session_id=row["session_id"],
            turn_id=row["turn_id"],
            skill_name=row["skill_name"],
            engine=row["engine"],
            model_used=row["model_used"],
            tool_sequence=_json_loads(row["tool_sequence_json"], []),
            errors=_json_loads(row["errors_json"], []),
            step_count=row["step_count"],
            duration_ms=row["duration_ms"],
            feedback=row["feedback"],
            created_at=row["created_at"],
        )

    # ------------------------------------------------------------------
    # Evolution Proposals
    # ------------------------------------------------------------------

    def create_proposal(
        self,
        *,
        tier: ProposalTier,
        target_type: str = "",
        target_path: str = "",
        summary: str = "",
        diff_text: str = "",
        metrics_before: dict[str, Any] | None = None,
        metrics_after: dict[str, Any] | None = None,
        snapshot_path: str = "",
        proposal_id: str | None = None,
    ) -> EvolutionProposalRecord:
        pid = proposal_id or _new_id()
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO evolution_proposals (
                    id, tier, target_type, target_path, summary, diff_text,
                    metrics_before_json, metrics_after_json, status, snapshot_path,
                    created_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, NULL)
                """,
                (
                    pid,
                    tier,
                    target_type,
                    target_path,
                    self._redact(summary),
                    self._redact(diff_text),
                    self._redact_json(metrics_before or {}),
                    self._redact_json(metrics_after or {}),
                    snapshot_path,
                    now,
                ),
            )
            self._conn.commit()
        rec = self.get_proposal(pid)
        assert rec is not None
        return rec

    def get_proposal(self, proposal_id: str) -> EvolutionProposalRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM evolution_proposals WHERE id = ?", (proposal_id,)
            ).fetchone()
        return self._row_to_proposal(row) if row else None

    def list_proposals(
        self,
        *,
        tier: ProposalTier | None = None,
        status: ProposalStatus | None = None,
        limit: int = 200,
    ) -> list[EvolutionProposalRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if tier is not None:
            clauses.append("tier = ?")
            params.append(tier)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM evolution_proposals {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_proposal(r) for r in rows]

    def resolve_proposal(
        self,
        proposal_id: str,
        *,
        status: ProposalStatus,
        snapshot_path: str | None = None,
    ) -> EvolutionProposalRecord | None:
        now = _utc_now()
        with self._lock:
            if snapshot_path is not None:
                self._conn.execute(
                    """
                    UPDATE evolution_proposals
                    SET status = ?, snapshot_path = ?, resolved_at = ?
                    WHERE id = ?
                    """,
                    (status, snapshot_path, now, proposal_id),
                )
            else:
                self._conn.execute(
                    "UPDATE evolution_proposals SET status = ?, resolved_at = ? WHERE id = ?",
                    (status, now, proposal_id),
                )
            self._conn.commit()
        return self.get_proposal(proposal_id)

    @staticmethod
    def _row_to_proposal(row: sqlite3.Row) -> EvolutionProposalRecord:
        return EvolutionProposalRecord(
            id=row["id"],
            tier=row["tier"],
            target_type=row["target_type"],
            target_path=row["target_path"],
            summary=row["summary"],
            diff_text=row["diff_text"],
            metrics_before=_json_loads(row["metrics_before_json"], {}),
            metrics_after=_json_loads(row["metrics_after_json"], {}),
            status=row["status"],
            snapshot_path=row["snapshot_path"],
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )

    # ------------------------------------------------------------------
    # Automations & Runs
    # ------------------------------------------------------------------

    def create_automation(
        self,
        *,
        automation_id: str | None = None,
        name: str,
        description: str = "",
        enabled: bool = True,
        schedule_kind: AutomationScheduleKind = "cron",
        cron_expr: str = "",
        interval_minutes: int | None = None,
        run_at: str | None = None,
        action_kind: AutomationActionKind = "agent_prompt",
        prompt: str = "",
        cwd: str = ".",
        engine: str = "deepagents",
        mode: str = "accept-edits",
        model_override: str | None = None,
        cli_name: str = "",
        cli_args: list[str] | None = None,
        reuse_session: bool = False,
        session_id: str | None = None,
        max_runs: int | None = None,
        next_run_at: str | None = None,
    ) -> AutomationRecord:
        aid = automation_id or _new_id()
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO automations (
                    id, name, description, enabled, schedule_kind, cron_expr,
                    interval_minutes, run_at, action_kind, prompt, cwd, engine, mode,
                    model_override, cli_name, cli_args_json, reuse_session, session_id,
                    max_runs, run_count, last_run_at, last_status, last_summary,
                    next_run_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, '', '', ?, ?, ?)
                """,
                (
                    aid,
                    self._redact(name),
                    self._redact(description),
                    1 if enabled else 0,
                    schedule_kind,
                    cron_expr.strip(),
                    interval_minutes,
                    run_at,
                    action_kind,
                    self._redact(prompt),
                    cwd,
                    engine,
                    mode,
                    model_override,
                    cli_name.strip(),
                    self._redact_json(cli_args or []),
                    1 if reuse_session else 0,
                    session_id,
                    max_runs,
                    next_run_at,
                    now,
                    now,
                ),
            )
            self._conn.commit()
        rec = self.get_automation(aid)
        assert rec is not None
        return rec

    def get_automation(self, automation_id: str) -> AutomationRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM automations WHERE id = ?", (automation_id,)
            ).fetchone()
        return self._row_to_automation(row) if row else None

    def list_automations(self, *, enabled_only: bool = False) -> list[AutomationRecord]:
        sql = "SELECT * FROM automations"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY enabled DESC, updated_at DESC"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [self._row_to_automation(r) for r in rows]

    def update_automation(
        self,
        automation_id: str,
        **fields: Any,
    ) -> AutomationRecord | None:
        allowed_cols = {
            "name",
            "description",
            "enabled",
            "schedule_kind",
            "cron_expr",
            "interval_minutes",
            "run_at",
            "action_kind",
            "prompt",
            "cwd",
            "engine",
            "mode",
            "model_override",
            "cli_name",
            "cli_args",
            "reuse_session",
            "session_id",
            "max_runs",
            "run_count",
            "last_run_at",
            "last_status",
            "last_summary",
            "next_run_at",
        }
        sets: list[str] = []
        params: list[Any] = []
        for k, v in fields.items():
            if k not in allowed_cols:
                continue
            if k == "cli_args":
                sets.append("cli_args_json = ?")
                params.append(self._redact_json(v or []))
            elif k in {"enabled", "reuse_session"}:
                sets.append(f"{k} = ?")
                params.append(1 if v else 0)
            elif k in {"name", "description", "prompt", "last_summary"} and isinstance(v, str):
                sets.append(f"{k} = ?")
                params.append(self._redact(v))
            else:
                sets.append(f"{k} = ?")
                params.append(v)
        if not sets:
            return self.get_automation(automation_id)
        sets.append("updated_at = ?")
        params.append(_utc_now())
        params.append(automation_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE automations SET {', '.join(sets)} WHERE id = ?",
                params,
            )
            self._conn.commit()
        return self.get_automation(automation_id)

    def delete_automation(self, automation_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM automations WHERE id = ?", (automation_id,)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def create_automation_run(
        self,
        *,
        automation_id: str,
        trigger: Literal["schedule", "manual"] = "schedule",
        run_id: str | None = None,
        session_id: str | None = None,
        task_id: str | None = None,
    ) -> AutomationRunRecord:
        rid = run_id or _new_id()
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO automation_runs (
                    id, automation_id, trigger, status, session_id, task_id,
                    summary, error, duration_ms, started_at, finished_at
                ) VALUES (?, ?, ?, 'running', ?, ?, '', '', 0, ?, NULL)
                """,
                (rid, automation_id, trigger, session_id, task_id, now),
            )
            self._conn.commit()
        rec = self.get_automation_run(rid)
        assert rec is not None
        return rec

    def get_automation_run(self, run_id: str) -> AutomationRunRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM automation_runs WHERE id = ?", (run_id,)
            ).fetchone()
        return self._row_to_automation_run(row) if row else None

    def finish_automation_run(
        self,
        run_id: str,
        *,
        status: AutomationRunStatus,
        summary: str = "",
        error: str = "",
        duration_ms: int = 0,
        session_id: str | None = None,
        task_id: str | None = None,
    ) -> AutomationRunRecord | None:
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                UPDATE automation_runs
                SET status = ?,
                    summary = ?,
                    error = ?,
                    duration_ms = ?,
                    session_id = COALESCE(?, session_id),
                    task_id = COALESCE(?, task_id),
                    finished_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    self._redact(summary),
                    self._redact(error),
                    max(0, int(duration_ms)),
                    session_id,
                    task_id,
                    now,
                    run_id,
                ),
            )
            self._conn.commit()
        return self.get_automation_run(run_id)

    def list_automation_runs(
        self,
        automation_id: str | None = None,
        *,
        limit: int = 30,
    ) -> list[AutomationRunRecord]:
        with self._lock:
            if automation_id is not None:
                rows = self._conn.execute(
                    """
                    SELECT * FROM automation_runs
                    WHERE automation_id = ?
                    ORDER BY started_at DESC
                    LIMIT ?
                    """,
                    (automation_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT * FROM automation_runs
                    ORDER BY started_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [self._row_to_automation_run(r) for r in rows]

    @staticmethod
    def _row_to_automation(row: sqlite3.Row) -> AutomationRecord:
        return AutomationRecord(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            enabled=bool(row["enabled"]),
            schedule_kind=row["schedule_kind"],
            cron_expr=row["cron_expr"],
            interval_minutes=row["interval_minutes"],
            run_at=row["run_at"],
            action_kind=row["action_kind"],
            prompt=row["prompt"],
            cwd=row["cwd"],
            engine=row["engine"],
            mode=row["mode"],
            model_override=row["model_override"],
            cli_name=row["cli_name"],
            cli_args=_json_loads(row["cli_args_json"], []),
            reuse_session=bool(row["reuse_session"]),
            session_id=row["session_id"],
            max_runs=row["max_runs"],
            run_count=int(row["run_count"] or 0),
            last_run_at=row["last_run_at"],
            last_status=row["last_status"] or "",
            last_summary=row["last_summary"] or "",
            next_run_at=row["next_run_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_automation_run(row: sqlite3.Row) -> AutomationRunRecord:
        return AutomationRunRecord(
            id=row["id"],
            automation_id=row["automation_id"],
            trigger=row["trigger"],
            status=row["status"],
            session_id=row["session_id"],
            task_id=row["task_id"],
            summary=row["summary"] or "",
            error=row["error"] or "",
            duration_ms=int(row["duration_ms"] or 0),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    # ------------------------------------------------------------------
    # Crash Reconciliation
    # ------------------------------------------------------------------

    def reconcile_stale_state(self) -> dict[str, int]:
        """Mark leftover queued/running tasks, approvals, and automation runs as resolved."""
        now = _utc_now()
        with self._lock:
            task_cur = self._conn.execute(
                """
                UPDATE tasks
                SET status = 'failed',
                    summary = CASE
                        WHEN summary = '' THEN 'Interrupted by daemon restart'
                        ELSE summary || ' (Interrupted by daemon restart)'
                    END,
                    finished_at = ?
                WHERE status IN ('queued', 'running')
                """,
                (now,),
            )
            approval_cur = self._conn.execute(
                """
                UPDATE approvals
                SET status = 'deny',
                    reason = CASE
                        WHEN reason = '' THEN 'Daemon restarted'
                        ELSE reason
                    END,
                    resolved_at = ?
                WHERE status = 'pending'
                """,
                (now,),
            )
            auto_run_cur = self._conn.execute(
                """
                UPDATE automation_runs
                SET status = 'failed',
                    error = CASE
                        WHEN error = '' THEN 'Interrupted by daemon restart'
                        ELSE error
                    END,
                    finished_at = ?
                WHERE status = 'running'
                """,
                (now,),
            )
            self._conn.execute(
                """
                UPDATE automations
                SET last_status = 'failed'
                WHERE last_status = 'running'
                """
            )
            self._conn.commit()
            return {
                "tasks_reconciled": task_cur.rowcount,
                "approvals_reconciled": approval_cur.rowcount,
                "automation_runs_reconciled": auto_run_cur.rowcount,
            }
