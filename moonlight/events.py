"""Standardized Moonlight event envelope and async pub/sub EventBus."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class EventType(str, Enum):
    """Unified event types emitted across runtime, services, and dispatch."""

    TURN_STARTED = "turn.started"
    TURN_COMPLETED = "turn.completed"
    TURN_FAILED = "turn.failed"
    TURN_CANCELLED = "turn.cancelled"

    ASSISTANT_THINKING_DELTA = "assistant.thinking.delta"
    ASSISTANT_TEXT_DELTA = "assistant.text.delta"

    TOOL_PROPOSED = "tool.proposed"
    TOOL_APPROVAL_REQUIRED = "tool.approval_required"
    TOOL_APPROVED = "tool.approved"
    TOOL_REJECTED = "tool.rejected"
    TOOL_STARTED = "tool.started"
    TOOL_OUTPUT_DELTA = "tool.output.delta"
    TOOL_COMPLETED = "tool.completed"

    DISPATCH_TASK_CREATED = "dispatch.task.created"
    DISPATCH_TASK_PROGRESS = "dispatch.task.progress"
    DISPATCH_TASK_COMPLETED = "dispatch.task.completed"

    ARTIFACT_CREATED = "artifact.created"
    SERVICE_STATUS_CHANGED = "service.status.changed"

    AUTOMATION_RUN_STARTED = "automation.run.started"
    AUTOMATION_RUN_COMPLETED = "automation.run.completed"
    AUTOMATION_RUN_FAILED = "automation.run.failed"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class MoonlightEvent(BaseModel):
    """Canonical event envelope shared by Daemon, Runtime, CLI, and Web UI."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    session_id: str = ""
    turn_id: str = ""
    type: EventType
    timestamp: str = Field(default_factory=_utc_now_iso)
    data: dict[str, Any] = Field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "type": self.type.value,
            "timestamp": self.timestamp,
            "data": self.data,
        }

    def to_ndjson(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)


class _Subscriber:
    def __init__(self, queue: asyncio.Queue[MoonlightEvent], loop: asyncio.AbstractEventLoop):
        self.queue = queue
        self.loop = loop


SyncListener = Callable[[MoonlightEvent], None]


class EventBus:
    """In-process pub/sub event bus supporting async streams and sync observers."""

    def __init__(self, max_queue_size: int = 1024) -> None:
        self._max_queue_size = max_queue_size
        self._lock = threading.RLock()
        self._subscribers: dict[str, set[_Subscriber]] = {}
        self._listeners: list[SyncListener] = []

    def add_listener(self, listener: SyncListener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_listener(self, listener: SyncListener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _topics_for(self, event: MoonlightEvent, explicit_topics: list[str] | None) -> set[str]:
        topics: set[str] = {"*"}
        if event.session_id:
            topics.add(f"session:{event.session_id}")
        if explicit_topics:
            topics.update(explicit_topics)
        return topics

    def publish_sync(
        self, event: MoonlightEvent, topics: list[str] | None = None
    ) -> None:
        """Publish an event from synchronous or background-thread contexts."""
        target_topics = self._topics_for(event, topics)
        with self._lock:
            listeners = list(self._listeners)
            subs: list[_Subscriber] = []
            seen: set[int] = set()
            for topic in target_topics:
                for sub in self._subscribers.get(topic, ()):
                    if id(sub) not in seen:
                        seen.add(id(sub))
                        subs.append(sub)

        for listener in listeners:
            try:
                listener(event)
            except Exception:
                logging.getLogger(__name__).debug("Event listener error", exc_info=True)

        for sub in subs:
            self._enqueue(sub, event)

    async def publish(
        self, event: MoonlightEvent, topics: list[str] | None = None
    ) -> None:
        """Publish an event to matching subscribers and synchronous listeners."""
        self.publish_sync(event, topics=topics)

    @staticmethod
    def _enqueue(sub: _Subscriber, event: MoonlightEvent) -> None:
        def _put() -> None:
            if sub.queue.full():
                try:
                    sub.queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                sub.queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is sub.loop:
            _put()
        elif not sub.loop.is_closed():
            sub.loop.call_soon_threadsafe(_put)

    @asynccontextmanager
    async def subscribe(self, topic: str = "*") -> AsyncIterator[asyncio.Queue[MoonlightEvent]]:
        """Subscribe to a topic (`*` for all events or `session:<id>`)."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[MoonlightEvent] = asyncio.Queue(maxsize=self._max_queue_size)
        sub = _Subscriber(queue=queue, loop=loop)
        with self._lock:
            self._subscribers.setdefault(topic, set()).add(sub)
        try:
            yield queue
        finally:
            with self._lock:
                bucket = self._subscribers.get(topic)
                if bucket is not None:
                    bucket.discard(sub)
                    if not bucket:
                        self._subscribers.pop(topic, None)

    async def iter_events(self, topic: str = "*") -> AsyncIterator[MoonlightEvent]:
        """Yield events continuously for a given topic until cancelled."""
        async with self.subscribe(topic) as queue:
            while True:
                yield await queue.get()
