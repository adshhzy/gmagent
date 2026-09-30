"""Read-only map preview without agent initialization or schema migrations."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from .runtime_info import build_visualization_runtime_info
from .service import GroupStateGraphService
from .snapshot_reader import read_committed_graph_snapshot
from .history_api import history_page


_GROUP_COLUMNS = (
    "group_key, tenant_id, platform, group_id, display_name, "
    "group_members_json, metadata_json, model, created_at, updated_at"
)
_STATIC_ASSETS = {
    "agent-tasks.css", "agent-tasks.js", "state-map-panel.js",
    "workstream-layout.js", "workstream-brief.js", "task-center-state.js", "vendor/g6.bundle.js",
    "map-split-pane.js", "business-changes.js", "business-history-loader.js",
    "visualization-replay.js", "visualization-replay.css", "group-reading.js", "replay-navigation.js", "reading-perspective.js",
}


class ReadOnlyVisualizationStore:
    """Only SELECT operations, connected with SQLite's enforced read-only mode.

    Do not use immutable=1: a live database may have committed records in WAL.
    SQLite may acquire reader locks, but this adapter never creates schema,
    restores agent state, schedules jobs, or exposes any mutation operation.
    """

    def __init__(self, path: str | Path) -> None:
        selected = Path(path)
        if not selected.is_absolute() or not selected.is_file():
            raise ValueError("Preview requires an absolute existing SQLite database file")
        self.path = selected.resolve()
        with closing(self._connect()) as connection:
            # Validate the table using read-only SQL; never initialize it.
            connection.execute(f"SELECT {_GROUP_COLUMNS}, snapshot_json FROM group_state LIMIT 0")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        return connection

    @staticmethod
    def _row(row: sqlite3.Row, *, snapshot: bool = False) -> dict[str, Any]:
        result = {
            key: row[key] for key in (
                "group_key", "tenant_id", "platform", "group_id", "display_name",
                "model", "created_at", "updated_at",
            )
        }
        result["group_members"] = json.loads(row["group_members_json"] or "[]")
        result["metadata"] = json.loads(row["metadata_json"] or "{}")
        if snapshot:
            result["snapshot"] = json.loads(row["snapshot_json"] or "{}")
        return result

    def load_group(self, group_key: str) -> dict[str, Any] | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                f"SELECT {_GROUP_COLUMNS}, snapshot_json FROM group_state WHERE group_key = ?",
                (group_key,),
            ).fetchone()
        return self._row(row, snapshot=True) if row is not None else None

    def list_groups(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as connection:
            # The sidebar needs metadata only, not every group's full snapshot.
            rows = connection.execute(
                f"SELECT {_GROUP_COLUMNS} FROM group_state ORDER BY updated_at DESC"
            ).fetchall()
        return [self._row(row) for row in rows]


def _public_group(record: dict[str, Any]) -> dict[str, Any]:
    metadata = record.get("metadata") or {}
    return {
        "groupKey": record["group_key"],
        "tenantId": record["tenant_id"],
        "platform": record["platform"],
        "groupId": record["group_id"],
        "displayName": record.get("display_name") or record["group_id"],
        "memberCount": len(record.get("group_members") or []),
        "profileId": metadata.get("simulatorProfileId"),
        "profileSource": metadata.get("simulatorPresetSource"),
        "profileTitle": metadata.get("simulatorTitle"),
        "model": record.get("model"),
        "createdAt": record.get("created_at"),
        "updatedAt": record.get("updated_at"),
    }


def create_visualization_preview_app(
    *, db_path: str | Path, web_root: str | Path,
) -> FastAPI:
    """Serve existing committed maps; full collaboration APIs are unavailable."""
    web_path = Path(web_root).resolve()
    store = ReadOnlyVisualizationStore(db_path)
    service = GroupStateGraphService()
    runtime = {**build_visualization_runtime_info(store, web_path), "readOnlyPreview": True}
    app = FastAPI(
        title="GM Agent Read-only Visualization Preview",
        docs_url=None, redoc_url=None, openapi_url=None,
    )
    app.state.visualization_store = store
    app.state.visualization_graph_service = service

    @app.middleware("http")
    async def reject_mutations(request: Request, call_next: Any) -> Response:
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            return JSONResponse(
                status_code=405, content={"detail": "visualization_preview_read_only"},
                headers={"Allow": "GET, HEAD, OPTIONS"},
            )
        return await call_next(request)

    @app.get("/healthz")
    def health() -> dict[str, Any]:
        return {"status": "ok", "service": "visualization-preview", "readOnlyPreview": True}

    @app.get("/readyz")
    def readiness(response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        try:
            with closing(store._connect()) as connection:
                connection.execute("SELECT group_key FROM group_state LIMIT 1").fetchall()
        except sqlite3.Error:
            raise HTTPException(503, "visualization_database_unavailable") from None
        if runtime["status"] != "ok":
            raise HTTPException(503, "visualization_build_mismatch")
        return {"status": "ready", "sourceId": runtime["sourceId"], "buildId": runtime["buildId"], "readOnlyPreview": True}

    @app.get("/api/v1/visualization/info")
    def info(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return runtime

    @app.get("/api/v1/groups")
    def groups(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return {"groups": [_public_group(record) for record in store.list_groups()]}

    @app.get("/api/v1/visualization/replay")
    def replay(response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        cases = {}
        for record in store.list_groups():
            frame = record["metadata"].get("replay")
            if not isinstance(frame, dict) or frame.get("synthetic") is not True or frame.get("liveModel") is not True:
                continue
            case = cases.setdefault(frame["caseId"], {"id": frame["caseId"], "title": frame["title"], "frames": []})
            case["frames"].append({**frame, "groupKey": record["group_key"]})
        if not cases:
            raise HTTPException(404, "recorded_replay_not_found")
        for case in cases.values():
            case["frames"].sort(key=lambda item: item["turn"])
        return {"sourceId": runtime["sourceId"], "cases": sorted(cases.values(), key=lambda item: item["id"])}

    @app.get("/visualization-replay", include_in_schema=False)
    def replay_page() -> FileResponse:
        return FileResponse(web_path / "visualization-replay.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/groups/{group_key}/replay-review")
    def replay_review(group_key: str, response: Response, expected_source_id: str = Query(alias="expectedSourceId")) -> dict:
        if expected_source_id != runtime["sourceId"]:
            raise HTTPException(409, "visualization_source_changed")
        from .replay_review import replay_record_review
        try:
            current = store.load_group(group_key)
            if current is None:
                raise ValueError("group_not_found")
            frame = current.get("metadata", {}).get("replay") or {}
            previous = None
            if isinstance(frame.get("turn"), int) and frame["turn"] > 1:
                candidates = [record for record in store.list_groups()
                              if (other := record["metadata"].get("replay") or {}).get("caseId") == frame.get("caseId")
                              and other.get("turn") == frame["turn"] - 1]
                if len(candidates) != 1:
                    raise ValueError("previous_replay_frame_missing_or_ambiguous")
                previous = store.load_group(candidates[0]["group_key"])
            result = replay_record_review(current, previous)
        except (KeyError, ValueError) as exc:
            raise HTTPException(404, str(exc)) from None
        response.headers["Cache-Control"] = "no-store"
        return {**result, "sourceId": runtime["sourceId"]}

    @app.get("/api/v1/groups/{group_key}/state-graph", response_model=None)
    def state_graph(
        group_key: str, request: Request, response: Response,
        scope: str = Query(default="active", pattern="^(active|all|attention)$"),
        include_evidence: bool = Query(default=False, alias="includeEvidence"),
        max_nodes: int = Query(default=150, ge=20, le=500, alias="maxNodes"),
        representation: str = Query(default="workstreams", pattern="^workstreams$"),
        expected_source_id: str | None = Query(default=None, alias="expectedSourceId"),
        history_mode: str = Query(default="full", alias="historyMode", pattern="^(full|deferred)$"),
        replay_frame: bool = Query(default=False, alias="replayFrame"),
    ) -> Any:
        if expected_source_id and expected_source_id != runtime["sourceId"]:
            raise HTTPException(status_code=409, detail="visualization_source_changed")
        try:
            record = store.load_group(group_key) if replay_frame else None
            selected_store = SimpleNamespace(load_group=lambda _: record) if replay_frame else store
            snapshot = read_committed_graph_snapshot(selected_store, group_key)
        except KeyError:
            raise HTTPException(status_code=404, detail="group_not_found") from None
        token = service.state_token(snapshot)
        version = service.projection_version(representation)
        etag = (
            f'"graph-1.4.{version}.{runtime["buildId"]}.{runtime["sourceId"]}.'
            f'{token}.{scope}.{int(include_evidence)}.{max_nodes}.{history_mode}.{int(replay_frame)}"'
        )
        headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
        if request.headers.get("If-None-Match") == etag:
            return Response(status_code=304, headers=headers)
        graph = service.project(
            snapshot, scope=scope, include_evidence=include_evidence,
            max_nodes=max_nodes, representation=representation, state_token=token, history_mode=history_mode,
        )
        response.headers.update(headers)
        payload = graph.model_dump(by_alias=True)
        if replay_frame:
            from .replay_graph import project_replay_frame
            try:
                payload = project_replay_frame(payload, snapshot, record["metadata"].get("replay"), max_nodes=max_nodes)
            except ValueError as exc:
                raise HTTPException(404, str(exc)) from None
        return {**payload, "runtime": runtime}

    @app.get("/api/v1/groups/{group_key}/business-history")
    def business_history(
        group_key: str, response: Response,
        workstream_id: str = Query(alias="workstreamId"),
        expected_source_id: str = Query(alias="expectedSourceId"),
        expected_state_token: str = Query(alias="expectedStateToken"),
        cursor: str | None = Query(default=None, max_length=4096),
        limit: int = Query(default=20, ge=1, le=50),
    ) -> dict:
        response.headers["Cache-Control"] = "no-store"
        return history_page(store, service, runtime, group_key, workstream_id,
                            expected_source_id=expected_source_id, expected_state_token=expected_state_token,
                            cursor=cursor, limit=limit)

    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse("/agent-tasks?view=map", status_code=307)

    @app.get("/agent-tasks", include_in_schema=False)
    @app.get("/agent-tasks.html", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(web_path / "agent-tasks.html", headers={"Cache-Control": "no-store, max-age=0"})

    @app.get("/{asset:path}", include_in_schema=False)
    def asset(asset: str) -> FileResponse:
        if asset not in _STATIC_ASSETS or not (web_path / asset).is_file():
            raise HTTPException(status_code=404, detail="not_found")
        return FileResponse(web_path / asset, headers={"Cache-Control": "no-store, max-age=0"})

    return app
