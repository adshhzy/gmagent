from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from gmagent.api import create_integration_router
from gmagent.visualization.service import GroupStateGraphService
from gmagent.visualization.snapshot_reader import read_committed_graph_snapshot


def stored_record():
    return {
        "group_key": "group-a", "tenant_id": "tenant-a", "platform": "test",
        "group_id": "a", "display_name": "HC 五线", "group_members": [],
        "snapshot": {"schemaVersion": "6.0", "tasks": [
            {"id": "venue", "title": "会场", "status": "active", "scope": ["没有阻塞"]}
        ]},
    }


def client_for_record(tmp_path: Path):
    record = stored_record()
    store = SimpleNamespace(path=tmp_path / "source.db", load_group=Mock(side_effect=lambda key: record if key == "group-a" else None))
    core = SimpleNamespace(store=store)
    # Any use of mutable runtime hydration would fail on this deliberately small facade.
    app = FastAPI()
    app.include_router(create_integration_router(core))
    return TestClient(app), record


def test_committed_reader_detaches_without_mutating_store():
    record = stored_record()
    before = copy.deepcopy(record)
    store = SimpleNamespace(load_group=lambda key: record)
    result = read_committed_graph_snapshot(store, "group-a")
    result["tasks"][0]["title"] = "changed in caller"
    assert record == before
    assert result["group"]["groupKey"] == "group-a"


def test_workstream_api_reads_committed_row_and_304_skips_projector(tmp_path, monkeypatch):
    client, record = client_for_record(tmp_path)
    before = copy.deepcopy(record)
    url = "/api/v1/groups/group-a/state-graph?representation=workstreams&scope=all"
    with client:
        info = client.get("/api/v1/visualization/info")
        assert info.status_code == 200
        assert info.headers["cache-control"] == "no-store"
        first = client.get(url)
        assert first.status_code == 200
        payload = first.json()
        assert payload["schemaVersion"] == "1.4"
        assert payload["projectionVersion"] == "workstreams-1"
        assert payload["runtime"]["sourceId"] == info.json()["sourceId"]
        monkeypatch.setattr(GroupStateGraphService, "project", Mock(side_effect=AssertionError("304 must not project")))
        second = client.get(url, headers={"If-None-Match": first.headers["etag"]})
        assert second.status_code == 304
        assert record == before


def test_missing_group_source_mismatch_and_representation_validation(tmp_path):
    client, _ = client_for_record(tmp_path)
    with client:
        assert client.get("/api/v1/groups/missing/state-graph?representation=workstreams").status_code == 404
        assert client.get("/api/v1/groups/group-a/state-graph?representation=workstreams&expectedSourceId=other").status_code == 409
        assert client.get("/api/v1/groups/group-a/state-graph?representation=invalid").status_code == 422


def test_integration_history_route_is_read_only_and_etags_include_history_mode(tmp_path):
    from scripts.benchmark_visualization_history import fixture
    client, record = client_for_record(tmp_path)
    record["snapshot"] = fixture(24, tracks=1)
    before = copy.deepcopy(record)
    with client:
        full = client.get("/api/v1/groups/group-a/state-graph?representation=workstreams&scope=all")
        lazy = client.get("/api/v1/groups/group-a/state-graph?representation=workstreams&scope=all&historyMode=deferred", headers={"If-None-Match": full.headers["etag"]})
        assert lazy.status_code == 200 and lazy.headers["etag"] != full.headers["etag"]
        graph = lazy.json()
        node = next(node for node in graph["nodes"] if node["kind"] == "workstream")
        assert node["data"]["businessState"]["history"]["versions"] == []
        params = {"workstreamId": node["id"], "expectedStateToken": graph["stateToken"], "expectedSourceId": graph["runtime"]["sourceId"], "limit": 5}
        history = client.get("/api/v1/groups/group-a/business-history", params=params)
        assert history.status_code == 200 and len(history.json()["versions"]) == 5
        assert history.headers["cache-control"] == "no-store"
        assert client.get("/api/v1/groups/group-a/business-history", params={**params, "limit": 51}).status_code == 422
        assert record == before
