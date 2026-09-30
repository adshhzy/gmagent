from copy import deepcopy
import pytest
from fastapi import HTTPException
from gmagent.visualization.business_history import project_business_history
from gmagent.visualization.business_state_readmodel import normalize_business_state
from gmagent.visualization.history_api import history_page
from gmagent.visualization.service import GroupStateGraphService
from scripts.benchmark_visualization_history import fixture


class Store:
    def __init__(self, snapshot):
        self.snapshot = snapshot
    def load_group(self, group_key):
        if group_key != "perf-synthetic":
            return None
        return {"snapshot": self.snapshot, "group_key": group_key, "display_name": "test", "group_members": [],
                "tenant_id": "test", "platform": "test", "group_id": group_key}


def test_deferred_current_state_and_unread_index_equal_full_without_mutation():
    snapshot = fixture(50, tracks=2)
    before = deepcopy(snapshot)
    service = GroupStateGraphService()
    full = service.project(snapshot, representation="workstreams", scope="all").model_dump(by_alias=True)
    lazy = service.project(snapshot, representation="workstreams", scope="all", history_mode="deferred").model_dump(by_alias=True)
    assert full["nodes"][0]["data"]["businessChangeIndex"] == lazy["nodes"][0]["data"]["businessChangeIndex"]
    for a, b in zip(full["nodes"][1:], lazy["nodes"][1:]):
        ah, bh = a["data"]["businessState"].pop("history"), b["data"]["businessState"].pop("history")
        assert a == b
        assert len(ah["versions"]) == bh["totalVersions"] == 25
        assert bh["versions"] == [] and bh["deferred"]
    assert snapshot == before


def test_page_versions_equal_full_including_temporally_bound_evidence():
    snapshot = fixture(50, tracks=1)
    raw = snapshot["tasks"][0]["business_state"]
    messages = {item["id"]: item for item in snapshot["messages"]}
    full = project_business_history(raw, messages, source_kind="task", normalize=normalize_business_state)
    pages, cursor = [], None
    while True:
        page = project_business_history(raw, messages, source_kind="task", normalize=normalize_business_state, limit=7, before_revision=cursor)
        pages = page["versions"] + pages
        cursor = page["nextBeforeRevision"]
        if cursor is None:
            break
    assert pages == full["versions"]


def test_history_endpoint_cursors_bind_source_group_track_and_snapshot():
    store, service = Store(fixture(25, tracks=1)), GroupStateGraphService()
    # The snapshot reader adds public group metadata. Derive token identically.
    from gmagent.visualization.snapshot_reader import read_committed_graph_snapshot
    snapshot = read_committed_graph_snapshot(store, "perf-synthetic")
    token = service.state_token(snapshot)
    kwargs = dict(expected_source_id="source-test", expected_state_token=token, limit=5)
    def page(**overrides):
        return history_page(store, service, {"sourceId": "source-test"}, "perf-synthetic", "workstream:task:task-0", **{**kwargs, **overrides})
    first = page()
    assert [v["revision"] for v in first["versions"]] == [21, 22, 23, 24, 25]
    assert [v["revision"] for v in page(cursor=first["nextCursor"])["versions"]] == [16, 17, 18, 19, 20]
    for override, status in [({"expected_source_id": "other"}, 409), ({"expected_state_token": "old"}, 409), ({"cursor": "!invalid"}, 400)]:
        with pytest.raises(HTTPException) as error:
            page(**override)
        assert error.value.status_code == status
    store.snapshot["messages"][0]["text"] = "Changed"
    with pytest.raises(HTTPException) as error:
        page(cursor=first["nextCursor"])
    assert error.value.status_code == 409


def test_deferred_never_normalizes_versions_and_invalid_events_not_indexed():
    snapshot = fixture(10, tracks=1)
    raw = snapshot["tasks"][0]["business_state"]
    raw["events"][2]["command_id"] = "forged"
    messages = {item["id"]: item for item in snapshot["messages"]}
    def forbidden(*args, **kwargs):
        raise AssertionError("Deferred mode materialized a historical state")
    history = project_business_history(raw, messages, source_kind="task", normalize=forbidden, mode="deferred")
    assert history["totalVersions"] == 9
    assert len(history["changeIndex"]) == 9
