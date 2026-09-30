from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gmagent.visualization.preview import ReadOnlyVisualizationStore, create_visualization_preview_app
from gmagent.visualization.runtime_info import FRONTEND_VERSION
from scripts.run_visualization import build_launch_config


WEB_ROOT = Path(__file__).resolve().parents[1] / "web"


@pytest.fixture
def database(tmp_path: Path) -> Path:
    database = tmp_path / "existing-group-state.db"
    snapshot = {
        "schemaVersion": "6.0",
        "candidates": [{"id": "c1", "title": "会场预约", "status": "merged", "target_task_id": "t1"}],
        "tasks": [{"id": "t1", "title": "会场预约", "status": "active", "source_candidate_id": "c1",
                   "evidence_message_ids": ["m1"], "scope": ["我明天下午去看一下。"]}],
        "messages": [{"id": "m1", "author": "小林", "text": "我明天下午去看一下。"}],
    }
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("""
            CREATE TABLE group_state (
                group_key TEXT PRIMARY KEY, tenant_id TEXT, platform TEXT,
                group_id TEXT, display_name TEXT, group_members_json TEXT,
                metadata_json TEXT, snapshot_json TEXT, model TEXT,
                created_at TEXT, updated_at TEXT
            )
        """)
        connection.execute(
            "INSERT INTO group_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("grp_test", "test", "gm-chat-simulator", "hc", "HC Developer Day",
             '[{"name": "小林"}]', '{"simulatorPresetSource":"synthetic"}',
             json.dumps(snapshot, ensure_ascii=False), "test-model",
             "2026-09-01T10:00:00Z", "2026-09-01T10:05:00Z"),
        )
        connection.commit()
    return database


def test_preview_reads_committed_graph_without_database_or_schema_mutations(database: Path) -> None:
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    app = create_visualization_preview_app(db_path=database, web_root=WEB_ROOT)
    with TestClient(app) as client:
        assert client.get("/healthz").json()["readOnlyPreview"] is True
        info = client.get("/api/v1/visualization/info").json()
        assert info["readOnlyPreview"] is True
        assert info["frontendVersion"] == FRONTEND_VERSION
        assert info["status"] == "ok"
        assert str(database) not in json.dumps(info)
        groups = client.get("/api/v1/groups").json()["groups"]
        assert len(groups) == 1
        assert groups[0]["groupKey"] == "grp_test"
        assert groups[0]["memberCount"] == 1
        response = client.get(
            "/api/v1/groups/grp_test/state-graph?scope=all&includeEvidence=true&representation=workstreams"
        )
        assert response.status_code == 200
        graph = response.json()
        assert graph["groupKey"] == "grp_test"
        assert len([node for node in graph["nodes"] if node["kind"] == "workstream"]) == 1
        assert any(node["kind"] == "message" for node in graph["nodes"])
        assert graph["runtime"] == info
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    assert tables == [("group_state",)]


def test_read_only_adapter_enforces_sqlite_write_rejection(database: Path) -> None:
    store = ReadOnlyVisualizationStore(database)
    with closing(store._connect()) as connection:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM group_state")
    assert store.load_group("grp_test")["snapshot"]["tasks"][0]["id"] == "t1"


def test_sidebar_metadata_does_not_decode_snapshot(database: Path) -> None:
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("UPDATE group_state SET snapshot_json='not valid json'")
        connection.commit()
    rows = ReadOnlyVisualizationStore(database).list_groups()
    assert rows[0]["group_key"] == "grp_test"
    assert "snapshot" not in rows[0]


def test_preview_refuses_mutations_and_does_not_offer_collaboration_api(database: Path) -> None:
    with TestClient(create_visualization_preview_app(db_path=database, web_root=WEB_ROOT)) as client:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            response = client.request(method, "/api/v1/groups/grp_test/reset")
            assert response.status_code == 405
            assert response.json()["detail"] == "visualization_preview_read_only"
        assert client.get("/api/v1/groups/grp_test/state").status_code == 404
        assert client.get("/api/task-dispatches").status_code == 404


def test_preview_checks_etag_before_reprojecting(database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_visualization_preview_app(db_path=database, web_root=WEB_ROOT)
    with TestClient(app) as client:
        url = "/api/v1/groups/grp_test/state-graph?scope=all"
        response = client.get(url)
        assert response.status_code == 200
        def unexpected_projection(*args, **kwargs):
            pytest.fail("Conditional request must not recompute graph")
        monkeypatch.setattr(app.state.visualization_graph_service, "project", unexpected_projection)
        cached = client.get(url, headers={"If-None-Match": response.headers["ETag"]})
        assert cached.status_code == 304
        assert cached.content == b""


def test_preview_missing_group_and_changed_source_are_explicit(database: Path) -> None:
    with TestClient(create_visualization_preview_app(db_path=database, web_root=WEB_ROOT)) as client:
        missing = client.get("/api/v1/groups/not-found/state-graph")
        assert missing.status_code == 404
        assert missing.json()["detail"] == "group_not_found"
        mismatch = client.get("/api/v1/groups/grp_test/state-graph?expectedSourceId=other-source")
        assert mismatch.status_code == 409
        assert mismatch.json()["detail"] == "visualization_source_changed"
        assert client.get("/api/v1/groups/grp_test/state-graph?representation=records").status_code == 422


def test_preview_serves_only_whitelisted_static_files(database: Path) -> None:
    with TestClient(create_visualization_preview_app(db_path=database, web_root=WEB_ROOT)) as client:
        assert client.get("/agent-tasks").status_code == 200
        assert client.get("/state-map-panel.js").status_code == 200
        assert client.get("/workstream-brief.js").status_code == 200
        assert client.get("/group-reading.js").status_code == 200
        assert client.get("/replay-navigation.js").status_code == 200
        assert client.get("/reading-perspective.js").status_code == 200
        changes = client.get(f"/business-changes.js?v={FRONTEND_VERSION}")
        assert changes.status_code == 200
        assert "createBusinessReadTracker" in changes.text
        splitter = client.get(f"/map-split-pane.js?v={FRONTEND_VERSION}")
        assert splitter.status_code == 200
        assert splitter.headers["cache-control"] == "no-store, max-age=0"
        assert client.get("/vendor/g6.bundle.js").status_code == 200
        assert client.get("/.env").status_code == 404
        assert client.get("/server.py").status_code == 404
        assert client.get("/vendor/../agent-tasks.html").status_code == 200  # normalized public page
        assert client.get("/%2e%2e/server.py").status_code == 404


def test_preview_requires_existing_source_and_does_not_create_it(tmp_path: Path) -> None:
    missing = tmp_path / "missing.db"
    with pytest.raises(ValueError, match="existing SQLite"):
        ReadOnlyVisualizationStore(missing)
    assert not missing.exists()


def test_read_only_launcher_flag_disables_workers(database: Path) -> None:
    config = build_launch_config(
        code_root=WEB_ROOT.parent, db_path=database, read_only=True, inherited_environment={},
    )
    assert config.read_only is True
    assert config.environment["GM_AGENT_ASYNC_PROCESSING_ENABLED"] == "false"


def test_readyz_and_history_assets_fail_closed_on_wrong_source(database):
    with TestClient(create_visualization_preview_app(db_path=database, web_root=WEB_ROOT)) as client:
        assert client.get("/readyz").status_code == 200
        assert client.get("/business-history-loader.js").status_code == 200
        assert client.get("/visualization-replay").status_code == 200
        assert client.get("/visualization-replay.js").status_code == 200
        assert client.get("/visualization-replay.css").status_code == 200
        assert client.get("/api/v1/visualization/replay").status_code == 404
        query = {"workstreamId": "workstream:task:t1", "expectedSourceId": "wrong", "expectedStateToken": "old"}
        assert client.get("/api/v1/groups/grp_test/business-history", params=query).status_code == 409
    with pytest.raises(ValueError, match="expected-source-id"):
        build_launch_config(code_root=WEB_ROOT.parent, db_path=database, read_only=True, expected_source_id="wrong", inherited_environment={})


def test_recorded_replay_manifest_and_snapshots_are_read_only(tmp_path):
    from scripts.replay_visualization import recording_database
    from scripts.benchmark_visualization_history import fixture
    db = tmp_path / "replay.db"
    snapshot = fixture(3, tracks=1)
    snapshot["group"]["members"] = []
    frame = {"turn": 1, "snapshot": snapshot, "message": {"id": "m-2", "timestamp": "2026-09-11T09:01:00+08:00", "text": "合成样本", "author": "林晨"}, "checks": [], "error": None, "physicalCalls": 1, "latencyMs": 1}
    recording_database(db, [{"id": "test", "title": "合成样本", "frames": [frame]}], run_meta={"model": "recorded-fixture", "synthetic": True, "liveModel": True})
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with TestClient(create_visualization_preview_app(db_path=db, web_root=WEB_ROOT)) as client:
        manifest = client.get("/api/v1/visualization/replay").json()
        group_key = manifest["cases"][0]["frames"][0]["groupKey"]
        graph = client.get(f"/api/v1/groups/{group_key}/state-graph?scope=all&historyMode=deferred").json()
        replay = client.get(f"/api/v1/groups/{group_key}/state-graph?scope=all&includeEvidence=true&historyMode=deferred&replayFrame=true").json()
        assert replay["replay"]["currentMessageNodeId"] == "message:m-2"
        assert replay["replay"]["visibleTranscriptCount"] == 3
        assert "replay" not in graph
        node = next(node for node in graph["nodes"] if node["kind"] == "workstream")
        query = {"workstreamId": node["id"], "expectedSourceId": manifest["sourceId"], "expectedStateToken": graph["stateToken"]}
        history = client.get(f"/api/v1/groups/{group_key}/business-history", params=query)
        assert history.status_code == 200
        assert len(history.json()["versions"]) == 3
        assert client.post(f"/api/v1/groups/{group_key}/reset").status_code == 405
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_replay_review_endpoint_checks_identity_adjacency_and_remains_read_only(database):
    with closing(sqlite3.connect(database)) as connection:
        for turn in (1, 2):
            metadata = {"replay": {"synthetic": True, "liveModel": True, "caseId": "demo", "turn": turn,
                                   "sourceGroupKey": "origin", "message": {"id": f"m{turn}"}}}
            snapshot = {"messages": [{"id": f"m{i}", "text": f"line{i}"} for i in range(1, turn + 1)],
                        "tasks": [{"id": "t1", "title": "预算", "objective": f"{turn}万元", "revision": turn}]}
            connection.execute("INSERT INTO group_state SELECT ?, tenant_id, platform, group_id, display_name, group_members_json, ?, ?, model, created_at, updated_at FROM group_state WHERE group_key='grp_test'",
                               (f"frame{turn}", json.dumps(metadata), json.dumps(snapshot)))
        connection.commit()
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    with TestClient(create_visualization_preview_app(db_path=database, web_root=WEB_ROOT)) as client:
        source = client.get("/api/v1/visualization/info").json()["sourceId"]
        url = "/api/v1/groups/frame2/replay-review"
        assert client.get(url).status_code == 422
        assert client.get(url, params={"expectedSourceId": "wrong"}).status_code == 409
        params = {"expectedSourceId": source}
        response = client.get(url, params=params)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        review = response.json()
        assert (review["sourceId"], review["caseId"], review["turn"], review["messageId"]) == (source, "demo", 2, "m2")
        assert review["changes"][0]["fields"] == [{"field": "objective", "label": "讨论目标", "before": "1万元", "after": "2万元"}]
        assert client.get("/api/v1/groups/missing/replay-review", params=params).status_code == 404
        assert client.get("/api/v1/groups/grp_test/replay-review", params=params).status_code == 404
        assert client.post(url, params=params).status_code == 405
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
