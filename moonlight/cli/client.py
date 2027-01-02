"""DaemonClient supporting live HTTP/WS daemon connections, auto-start, and in-process ASGI mode."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from types import TracebackType
from typing import Any, Self

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from moonlight.config import (
    MoonlightConfig,
    MoonlightPaths,
    ensure_home_dirs,
    load_config,
)


class DaemonClientError(RuntimeError):
    """Raised when a Daemon API call returns an HTTP error or fails to connect."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"Daemon HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


def is_inprocess_env() -> bool:
    return os.environ.get("MOONLIGHT_CLI_INPROCESS", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


class DaemonClient:
    """Unified HTTP + ASGI client for Moonlight Daemon."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        config: MoonlightConfig | None = None,
        paths: MoonlightPaths | None = None,
        app: FastAPI | None = None,
        client: httpx.Client | None = None,
        inprocess: bool | None = None,
        auto_start: bool = True,
        timeout_sec: float = 30.0,
    ) -> None:
        self.paths = paths or MoonlightPaths.from_env()
        self.config = config or load_config(paths=self.paths, readonly=True)
        self.host = self.config.daemon.host
        self.port = self.config.daemon.port
        self.base_url = (base_url or f"http://{self.host}:{self.port}").rstrip("/")
        self.timeout_sec = timeout_sec

        self._injected_client = client
        self._app = app
        self.inprocess = (
            inprocess
            if inprocess is not None
            else (app is not None or client is not None or is_inprocess_env())
        )
        self.auto_start = auto_start and not self.inprocess
        self._test_client: TestClient | None = None
        self._http_client: httpx.Client | None = None

    def _ensure_app(self) -> FastAPI:
        if self._app is None:
            from moonlight.daemon.app import create_app

            self._app = create_app(
                config=self.config,
                paths=self.paths,
                start_idle_reaper=False,
            )
        return self._app

    def make_async_client(self) -> httpx.AsyncClient:
        """Return an httpx.AsyncClient (using ASGITransport when inprocess=True)."""
        if self.inprocess:
            app = self._ensure_app()
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://moonlight.local",
                timeout=self.timeout_sec,
            )
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=self.timeout_sec,
        )

    def _get_client(self) -> httpx.Client:
        if self._injected_client is not None:
            return self._injected_client
        if self.inprocess:
            if self._test_client is None:
                app = self._ensure_app()
                tc = TestClient(app)
                tc.__enter__()
                self._test_client = tc
            return self._test_client

        if self.auto_start:
            self.ensure_daemon_running()

        if self._http_client is None:
            self._http_client = httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout_sec,
            )
        return self._http_client

    def close(self) -> None:
        if self._test_client is not None:
            try:
                self._test_client.__exit__(None, None, None)
            finally:
                self._test_client = None
        if self._http_client is not None:
            try:
                self._http_client.close()
            finally:
                self._http_client = None

    def __enter__(self) -> Self:
        self._get_client()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def is_daemon_healthy(self, timeout: float = 1.0) -> bool:
        if self.inprocess or self._injected_client is not None:
            try:
                resp = self._get_client().get("/health")
                return resp.status_code == 200
            except (httpx.HTTPError, RuntimeError, OSError):
                return False
        try:
            with httpx.Client(base_url=self.base_url, timeout=timeout) as c:
                resp = c.get("/health")
                return resp.status_code == 200
        except httpx.HTTPError:
            return False

    def ensure_daemon_running(self, timeout_sec: float = 15.0) -> None:
        if self.inprocess or is_inprocess_env() or self._injected_client is not None:
            return
        if self.is_daemon_healthy(timeout=1.0):
            return

        ensure_home_dirs(self.paths)
        log_path = self.paths.logs_dir / "daemon.log"
        log_fh = log_path.open("a", encoding="utf-8")
        try:
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "moonlight.daemon.app:create_app",
                    "--factory",
                    "--host",
                    self.host,
                    "--port",
                    str(self.port),
                ],
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=True,
                env=os.environ.copy(),
            )
        finally:
            log_fh.close()

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if self.is_daemon_healthy(timeout=0.8):
                return
            time.sleep(0.25)
        raise DaemonClientError(503, f"Timed out waiting for Moonlight Daemon at {self.base_url}")

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        client = self._get_client()
        resp = client.request(method, path, **kwargs)
        if resp.status_code >= 400:
            detail = resp.text
            try:
                data = resp.json()
                detail = str(data.get("detail") or data.get("error") or data)
            except ValueError:
                pass
            raise DaemonClientError(resp.status_code, detail)
        if not resp.text:
            return {}
        return resp.json()

    # ------------------------------------------------------------------
    # System & Config
    # ------------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/health")

    def doctor(self, *, probe_clis: bool = True) -> dict[str, Any]:
        return self._request("GET", "/api/v1/doctor", params={"probe_clis": probe_clis})

    def system_memory(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/system/memory")

    def get_config(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/config")

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", "/api/v1/config", json=patch)

    # ------------------------------------------------------------------
    # Sessions & Turn Streaming
    # ------------------------------------------------------------------

    def list_sessions(
        self,
        *,
        cwd: str | None = None,
        include_archived: bool = False,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if cwd:
            params["cwd"] = cwd
        if include_archived:
            params["include_archived"] = True
        return self._request("GET", "/api/v1/sessions", params=params)

    def create_session(
        self,
        *,
        title: str = "New Session",
        cwd: str | None = None,
        engine: str | None = None,
        mode: str | None = None,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"title": title}
        if cwd is not None:
            payload["cwd"] = cwd
        if engine is not None:
            payload["engine"] = engine
        if mode is not None:
            payload["mode"] = mode
        if model_override is not None:
            payload["model_override"] = model_override
        return self._request("POST", "/api/v1/sessions", json=payload)

    def get_session(self, session_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/sessions/{session_id}")

    def update_session(self, session_id: str, **patch: Any) -> dict[str, Any]:
        return self._request("PATCH", f"/api/v1/sessions/{session_id}", json=patch)

    def send_message(
        self,
        session_id: str,
        content: str,
        *,
        mode: str | None = None,
        engine: str | None = None,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"content": content}
        if mode is not None:
            payload["mode"] = mode
        if engine is not None:
            payload["engine"] = engine
        if model_override is not None:
            payload["model_override"] = model_override
        return self._request("POST", f"/api/v1/sessions/{session_id}/messages", json=payload)

    def respond_approval(
        self,
        session_id: str,
        approval_id: str,
        decision: str,
        reason: str = "",
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/api/v1/sessions/{session_id}/approvals/{approval_id}",
            json={"decision": decision, "reason": reason},
        )

    def compact_session(self, session_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/sessions/{session_id}/compact")

    def cancel_session(self, session_id: str, turn_id: str | None = None) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/api/v1/sessions/{session_id}/cancel",
            json={"turn_id": turn_id} if turn_id else {},
        )

    def stream_session_events_sse(
        self,
        session_id: str,
        *,
        turn_id: str | None = None,
        stop_on_terminal: bool = True,
    ) -> Iterator[dict[str, Any]]:
        """Stream SSE events from GET /api/v1/sessions/{id}/events."""
        client = self._get_client()
        with client.stream(
            "GET",
            f"/api/v1/sessions/{session_id}/events",
            params={"replay": True},
        ) as resp:
            if resp.status_code >= 400:
                raise DaemonClientError(resp.status_code, resp.text)
            for raw_line in resp.iter_lines():
                line = raw_line.strip()
                if not line or line.startswith(":") or not line.startswith("data:"):
                    continue
                payload_str = line[len("data:") :].strip()
                if not payload_str:
                    continue
                try:
                    ev = json.loads(payload_str)
                except json.JSONDecodeError:
                    continue
                if turn_id and ev.get("turn_id") and ev.get("turn_id") != turn_id:
                    continue
                yield ev
                if stop_on_terminal and ev.get("type") in {
                    "turn.completed",
                    "turn.failed",
                    "turn.cancelled",
                }:
                    break

    def run_turn_and_stream(
        self,
        session_id: str,
        content: str,
        *,
        mode: str | None = None,
        engine: str | None = None,
        model_override: str | None = None,
        approval_callback: Any | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Send a message and yield every MoonlightEvent until terminal turn completion."""
        client = self._get_client()

        # Use TestClient WebSocket directly when running in-process or via TestClient
        if isinstance(client, TestClient):
            with client.websocket_connect(f"/ws/sessions/{session_id}") as ws:
                if engine is not None:
                    self.update_session(session_id, engine=engine)
                msg_payload: dict[str, Any] = {"type": "message.send", "content": content}
                if mode is not None:
                    msg_payload["mode"] = mode
                if model_override is not None:
                    msg_payload["model_override"] = model_override
                ws.send_json(msg_payload)
                while True:
                    ev = ws.receive_json()
                    if not isinstance(ev, dict) or ev.get("type") == "pong":
                        continue
                    yield ev
                    ev_type = ev.get("type")
                    if ev_type == "tool.approval_required" and approval_callback is not None:
                        aid = str((ev.get("data") or {}).get("approval_id") or "")
                        decision, reason = approval_callback(ev)
                        ws.send_json(
                            {
                                "type": "approval.respond",
                                "approval_id": aid,
                                "decision": decision,
                                "reason": reason,
                            }
                        )
                    elif ev_type in {"turn.completed", "turn.failed", "turn.cancelled"}:
                        break
            return

        # Live daemon HTTP + SSE fallback (works reliably across sync httpx)
        start_resp = self.send_message(
            session_id,
            content,
            mode=mode,
            engine=engine,
            model_override=model_override,
        )
        turn_id = start_resp["turn_id"]
        for ev in self.stream_session_events_sse(
            session_id, turn_id=turn_id, stop_on_terminal=True
        ):
            yield ev
            if ev.get("type") == "tool.approval_required" and approval_callback is not None:
                aid = str((ev.get("data") or {}).get("approval_id") or "")
                decision, reason = approval_callback(ev)
                self.respond_approval(session_id, aid, decision, reason)

    # ------------------------------------------------------------------
    # Capabilities, Services, CLIs, Tasks, Providers, KB, Memory, Evolution
    # ------------------------------------------------------------------

    def list_services(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/v1/services")

    def service_action(self, service_id: str, action: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/services/{service_id}/{action}")

    def get_service_logs(self, service_id: str, lines: int = 200) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/services/{service_id}/logs", params={"lines": lines})

    def invoke_service(
        self,
        service_id: str,
        instruction: str = "",
        params: dict[str, Any] | None = None,
        execution_mode: str = "code",
    ) -> dict[str, Any]:
        payload = {
            "instruction": instruction,
            "params": params or {},
            "execution_mode": execution_mode,
        }
        client = self._get_client()
        if isinstance(client, TestClient):
            return self._request("POST", f"/api/v1/services/{service_id}/invoke", json=payload)
        return self._request(
            "POST",
            f"/api/v1/services/{service_id}/invoke",
            json=payload,
            timeout=900.0,
        )

    def list_clis(self, *, probe: bool = False) -> list[dict[str, Any]]:
        return self._request("GET", "/api/v1/clis", params={"probe": probe})

    def list_skills(self, *, include_content: bool = False) -> list[dict[str, Any]]:
        return self._request(
            "GET",
            "/api/v1/skills",
            params={"include_content": include_content},
        )

    def list_studios(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/v1/studios")

    def studio_action(self, studio_id: str, action: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/studios/{studio_id}/{action}")

    def run_capability_test(
        self,
        *,
        mode: str = "quick",
        category: str | None = None,
        target_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"mode": mode}
        if category:
            payload["category"] = category
        if target_id:
            payload["target_id"] = target_id
        return self._request("POST", "/api/v1/capabilities/test", json=payload)

    def collect_full_capability_test(self, run_id: str) -> list[dict[str, Any]]:
        client = self._get_client()
        events: list[dict[str, Any]] = []
        if isinstance(client, TestClient):
            with client.websocket_connect(f"/ws/tests/{run_id}") as ws:
                while True:
                    msg = ws.receive_json()
                    events.append(msg)
                    if msg.get("type") == "test.completed":
                        break
            return events
        from websockets.sync.client import connect as ws_connect

        ws_url = self.base_url.replace("http://", "ws://").replace("https://", "wss://")
        with ws_connect(f"{ws_url}/ws/tests/{run_id}") as ws:
            while True:
                msg = json.loads(ws.recv())
                events.append(msg)
                if msg.get("type") == "test.completed":
                    break
        return events

    def dispatch(
        self,
        cli_name: str,
        prompt_or_args: str | list[str],
        *,
        cwd: str | None = None,
        session_id: str | None = None,
        background: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "cli_name": cli_name,
            "prompt_or_args": prompt_or_args,
            "background": background,
        }
        if cwd:
            payload["cwd"] = cwd
        if session_id:
            payload["session_id"] = session_id
        return self._request("POST", "/api/v1/dispatch", json=payload)

    def list_tasks(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/v1/tasks")

    def get_task(self, task_id: str) -> dict[str, Any]:
        return self._request("GET", f"/api/v1/tasks/{task_id}")

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/tasks/{task_id}/cancel")

    def list_providers(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/v1/providers")

    def test_provider(self, provider_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/providers/{provider_id}/test")

    def import_env_providers(self) -> dict[str, Any]:
        return self._request("POST", "/api/v1/providers/import-env")

    def get_routing(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/routing")

    def update_routing(self, routing: dict[str, Any]) -> dict[str, Any]:
        return self._request("PUT", "/api/v1/routing", json=routing)

    def list_kb_mounts(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/v1/kb/mounts")

    def get_kb_index(self, mount: str | None = None) -> dict[str, Any]:
        params = {"mount": mount} if mount else {}
        return self._request("GET", "/api/v1/kb/index", params=params)

    def search_kb(self, query: str, mount: str | None = None, top_k: int = 10) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/kb/search",
            json={"query": query, "mount": mount, "top_k": top_k},
        )

    def reindex_kb(self, mount: str | None = None) -> dict[str, Any]:
        return self._request("POST", "/api/v1/kb/reindex", json={"mount": mount})

    def append_kb_daily(
        self,
        entry: str,
        section: str = "done",
        date: str | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/kb/daily",
            json={"entry": entry, "section": section, "date": date},
        )

    def list_memories(
        self,
        *,
        layer: str | None = None,
        query: str | None = None,
        cwd: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if layer:
            params["layer"] = layer
        if query:
            params["query"] = query
        if cwd:
            params["cwd"] = cwd
        return self._request("GET", "/api/v1/memories", params=params)

    def add_memory(
        self,
        *,
        title: str,
        content: str,
        layer: str = "episodic",
        scope_cwd: str = "",
        pinned: bool = False,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/memories",
            json={
                "layer": layer,
                "title": title,
                "content": content,
                "scope_cwd": scope_cwd,
                "pinned": pinned,
            },
        )

    def update_memory(self, memory_id: str, **patch: Any) -> dict[str, Any]:
        return self._request("PATCH", f"/api/v1/memories/{memory_id}", json=patch)

    def delete_memory(self, memory_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/api/v1/memories/{memory_id}")

    def list_proposals(self, tier: str | None = None) -> list[dict[str, Any]]:
        params = {"tier": tier} if tier else {}
        return self._request("GET", "/api/v1/evolution/proposals", params=params)

    def get_rsi_status(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/evolution/rsi")

    def trigger_reflect(self, session_id: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/evolution/reflect",
            json={"session_id": session_id},
        )

    def trigger_skill_opt(self, skill_name: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/evolution/skill-opt",
            json={"skill_name": skill_name},
        )

    def trigger_rsi(self, project: str = "default", mode: str = "rsi") -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/evolution/rsi",
            json={"project": project, "mode": mode},
        )

    def act_on_proposal(self, proposal_id: str, action: str) -> dict[str, Any]:
        return self._request("POST", f"/api/v1/evolution/proposals/{proposal_id}/{action}")

    # Automations

    def list_automations(self, *, enabled_only: bool = False) -> dict[str, Any]:
        params = {"enabled_only": "true"} if enabled_only else {}
        return self._request("GET", "/api/v1/automations", params=params)

    def create_automation(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/api/v1/automations", json=payload)

    def update_automation(self, automation_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        return self._request("PATCH", f"/api/v1/automations/{automation_id}", json=patch)

    def delete_automation(self, automation_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/api/v1/automations/{automation_id}")

    def run_automation(self, automation_id: str, *, wait: bool = False) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/api/v1/automations/{automation_id}/run",
            json={"wait": wait},
        )

    def list_automation_runs(self, automation_id: str, *, limit: int = 30) -> list[dict[str, Any]]:
        return self._request(
            "GET",
            f"/api/v1/automations/{automation_id}/runs",
            params={"limit": limit},
        )
