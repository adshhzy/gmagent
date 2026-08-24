"""Operational API for the independent task execution dispatcher service."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse

from .storage import create_integration_store
from .task_dispatch_store import TaskDispatchStore
from .task_dispatcher import (
    TaskDispatcherConfig,
    TaskExecutionDispatcher,
)


def create_task_dispatcher_app(
    *,
    integration_store: Any | None = None,
    dispatch_store: TaskDispatchStore | None = None,
    config: TaskDispatcherConfig | None = None,
) -> FastAPI:
    root = Path(__file__).resolve().parents[1]
    owns_integration_store = integration_store is None
    owns_dispatch_store = dispatch_store is None
    resolved_integration_store = integration_store or create_integration_store(
        database_url=os.getenv("GM_AGENT_DATABASE_URL"),
        sqlite_path=os.getenv(
            "GM_AGENT_DB_PATH",
            str(root / "data" / "gmagent.db"),
        ),
    )
    resolved_dispatch_store = dispatch_store or TaskDispatchStore(
        database_url=os.getenv("GM_AGENT_DATABASE_URL"),
        sqlite_path=os.getenv(
            "GM_AGENT_DB_PATH",
            str(root / "data" / "gmagent.db"),
        ),
    )
    dispatcher = TaskExecutionDispatcher(
        integration_store=resolved_integration_store,
        dispatch_store=resolved_dispatch_store,
        config=config or TaskDispatcherConfig.from_env(),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await dispatcher.start()
        try:
            yield
        finally:
            await dispatcher.stop()
            if owns_dispatch_store:
                resolved_dispatch_store.close()
            if owns_integration_store:
                resolved_integration_store.close()

    app = FastAPI(
        title="GM Agent Task Execution Dispatcher",
        version="1.0.0",
        description=(
            "Durably plans Agent Tasks, submits idempotent execution graphs, "
            "and returns execution state to GM Agent."
        ),
        lifespan=lifespan,
    )
    app.state.dispatcher = dispatcher
    app.state.dispatch_store = resolved_dispatch_store

    @app.get("/")
    async def root_endpoint() -> dict[str, Any]:
        return {
            "service": "gm-task-execution-dispatcher",
            "health": "/health",
            "dispatches": "/api/v1/dispatches",
            "docs": "/docs",
        }

    @app.get("/health")
    async def health() -> Any:
        payload = dispatcher.health()
        if not payload["ok"]:
            return JSONResponse(status_code=503, content=payload)
        return payload

    @app.get("/api/v1/dispatches")
    async def list_dispatches(
        status: str | None = None,
        group_key: str | None = Query(default=None, alias="groupKey"),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        return {
            "items": resolved_dispatch_store.list(
                status=status,
                group_key=group_key,
                limit=limit,
            )
        }

    @app.get("/api/v1/dispatches/{dispatch_id}")
    async def get_dispatch(dispatch_id: str) -> dict[str, Any]:
        item = resolved_dispatch_store.get(dispatch_id)
        if item is None:
            raise HTTPException(
                status_code=404,
                detail="dispatch_not_found",
            )
        return item

    return app


__all__ = ["create_task_dispatcher_app"]
