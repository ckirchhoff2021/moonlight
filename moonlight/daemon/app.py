"""FastAPI Daemon application factory, lifecycle management, and static Web UI hosting."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from moonlight.config import ensure_home_dirs, get_repo_root
from moonlight.daemon.routes import (
    automations,
    capabilities,
    dispatch,
    evolution,
    knowledge_memory,
    openai_compat,
    providers,
    services,
    sessions,
    system,
    workspace,
)
from moonlight.daemon.state import DaemonState, create_daemon_state
from moonlight.tools.workspace import cleanup_background_processes


def create_app(
    *,
    state: DaemonState | None = None,
    manage_lifecycle: bool = True,
    start_idle_reaper: bool = True,
    web_dist_dir: Path | None = None,
    **state_kwargs: Any,
) -> FastAPI:
    """Create and configure the Moonlight FastAPI Daemon app."""
    daemon_state = state or create_daemon_state(
        manage_lifecycle=manage_lifecycle,
        start_idle_reaper=start_idle_reaper,
        **state_kwargs,
    )

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        st: DaemonState = app.state.daemon
        if st.manage_lifecycle:
            ensure_home_dirs(st.paths)
            st.paths.daemon_pid.write_text(f"{os.getpid()}\n", encoding="utf-8")
            st.storage.reconcile_stale_state()
            if st.start_idle_reaper and st.idle_reaper_task is None:
                st.idle_reaper_task = asyncio.create_task(
                    st.supervisor.idle_reaper_loop(),
                    name="moonlight-idle-reaper",
                )
            st.automation_scheduler.start()
        try:
            yield
        finally:
            await st.automation_scheduler.stop()

            if st.idle_reaper_task is not None:
                st.idle_reaper_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await st.idle_reaper_task
                st.idle_reaper_task = None

            for turn in list(st.active_turns.values()):
                if turn.task is not None and not turn.task.done():
                    turn.task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await turn.task
            st.active_turns.clear()

            for test_run in list(st.capability_test_runs.values()):
                if test_run.task is not None and not test_run.task.done():
                    test_run.task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await test_run.task

            if st.manage_lifecycle:
                with contextlib.suppress(Exception):
                    await cleanup_background_processes()
                with contextlib.suppress(Exception):
                    await st.supervisor.shutdown_all()
                with contextlib.suppress(Exception):
                    await st.studios_manager.shutdown_all()
                if st.paths.daemon_pid.is_file():
                    with contextlib.suppress(OSError):
                        pid_txt = st.paths.daemon_pid.read_text(encoding="utf-8").strip()
                        if pid_txt == str(os.getpid()):
                            st.paths.daemon_pid.unlink()

            if st.owns_storage:
                with contextlib.suppress(Exception):
                    st.storage.close()

    app = FastAPI(
        title="Moonlight Daemon",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.daemon = daemon_state

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:4800",
            "http://localhost:4800",
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # API & WebSocket Routers
    app.include_router(system.router)
    app.include_router(sessions.router)
    app.include_router(workspace.router)
    app.include_router(providers.router)
    app.include_router(services.router)
    app.include_router(dispatch.router)
    app.include_router(capabilities.router)
    app.include_router(knowledge_memory.router)
    app.include_router(evolution.router)
    app.include_router(automations.router)
    app.include_router(openai_compat.router)

    # Static Web UI hosting (web/dist)
    dist_dir = (web_dist_dir or (get_repo_root() / "web" / "dist")).resolve()
    if dist_dir.is_dir():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount(
                "/assets",
                StaticFiles(directory=str(assets_dir)),
                name="moonlight-web-assets",
            )

        index_html = dist_dir / "index.html"
        no_cache_headers = {
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        }

        @app.get("/", include_in_schema=False)
        async def serve_index() -> FileResponse:
            if not index_html.is_file():
                raise HTTPException(status_code=404, detail="Web UI index.html not found")
            return FileResponse(str(index_html), media_type="text/html", headers=no_cache_headers)

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa_fallback(full_path: str) -> FileResponse:
            if full_path in {"api", "v1", "ws", "health"} or full_path.startswith(
                ("api/", "v1/", "ws/")
            ):
                raise HTTPException(status_code=404, detail="Not Found")

            candidate = (dist_dir / full_path).resolve()
            if (
                full_path
                and candidate.is_relative_to(dist_dir)
                and candidate.is_file()
            ):
                return FileResponse(str(candidate))
            if index_html.is_file():
                return FileResponse(str(index_html), media_type="text/html", headers=no_cache_headers)
            raise HTTPException(status_code=404, detail="Not Found")

    return app
