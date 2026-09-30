"""Hand-authored fixtures through the real V6 effect and graph projection.

These are deterministic integration tests, not a claim about LLM accuracy.
"""
from copy import deepcopy

import pytest

from gmagent.visualization.service import GroupStateGraphService
from gmagent.visualization.workstreams import business_change_index
from scripts.build_business_changes_demo import build_demo_snapshot, main


def project(snapshot, **kwargs):
    return GroupStateGraphService(cache_size=0).project(snapshot, representation="workstreams", **kwargs)


def workstreams(graph):
    return [node for node in graph.nodes if node.kind == "workstream"]


def test_fixture_commits_eight_business_versions_without_execution_or_ack_event():
    snapshot = build_demo_snapshot()
    original = deepcopy(snapshot)
    assert snapshot["agentTasks"] == []
    assert {t["id"]: len(t["business_state"]["events"]) for t in snapshot["tasks"]} == {
        "budget": 4, "cutover": 2, "delivery": 2,
    }
    assert all(t["revision"] == 0 for t in snapshot["tasks"])
    graph = project(snapshot, scope="all", include_evidence=True)
    assert len(workstreams(graph)) == 3
    assert graph.summary["businessChanges"] == 8
    assert graph.summary["workstreamsWithBusinessHistory"] == 3
    assert snapshot == original
    versions = [v for n in workstreams(graph) for v in n.data["businessState"]["history"]["versions"]]
    assert len(versions) == 8
    assert not any("business_demo_08" in v["evidenceMessageIds"] for v in versions)
    assert all(v["evidenceAvailable"] and v["material"] for v in versions)


def test_current_facts_do_not_revive_completed_cancelled_or_withdrawn_values():
    graph = project(build_demo_snapshot(), scope="all")
    nodes = {node.label: node for node in workstreams(graph)}
    budget = nodes["活动报价与票据"].data["businessState"]
    assert "9000" in budget["currentSummary"]["text"]
    assert budget["nextStep"] is None
    assert budget["factLifecycle"]["nextStep"]["lifecycleStatus"] == "cancelled"
    earlier = budget["history"]["versions"][1]
    assert "9000" in earlier["state"]["currentSummary"]["text"]
    assert earlier["state"]["nextStep"] is None
    assert earlier["state"]["factLifecycle"]["nextStep"]["lifecycleStatus"] == "completed"
    assert "电子发票已同步" not in str(earlier)
    delivery = nodes["测试机到货安排"].data["businessState"]
    assert delivery["currentSummary"] is None
    assert delivery["factLifecycle"]["summary"]["text"] == ""
    assert delivery["nextStep"] is None
    cutover = nodes["CRM 上线准备"].data["businessState"]
    assert not [gate for gate in cutover["gates"] if gate["status"] == "active"]
    assert "上线评审" in cutover["nextStep"]["text"]


def test_unread_identity_is_independent_of_attention_scope_and_canvas_budget():
    snapshot = build_demo_snapshot()
    graphs = [project(snapshot, scope="all"), project(snapshot, scope="attention"),
              project(snapshot, scope="all", max_nodes=1)]
    indices = [next(n for n in graph.nodes if n.kind == "group").data["businessChangeIndex"] for graph in graphs]
    assert len(indices[0]) == 8
    assert indices[0] == indices[1] == indices[2]
    assert not workstreams(graphs[2])
    assert all(set(entry) == {"workstreamId", "eventId", "revision"} for entry in indices[0])


@pytest.mark.parametrize("key,value", [("kind", "legacy_baseline"), ("material", False), ("evidenceAvailable", False)])
def test_unread_index_excludes_baseline_noise_and_unverifiable_versions(key, value):
    nodes = workstreams(project(build_demo_snapshot(), scope="all"))
    version = nodes[0].data["businessState"]["history"]["versions"][0]
    old_id = version["id"]
    version[key] = value
    index = business_change_index(nodes)
    assert len(index) == 7
    assert old_id not in {entry["eventId"] for entry in index}


def test_demo_writer_refuses_original_database_and_outside_workspace(tmp_path):
    for path in ("data/gmagent.db", str(tmp_path / "new.db")):
        with pytest.raises(SystemExit) as exc:
            main(["--output", path])
        assert exc.value.code == 2
    assert not (tmp_path / "new.db").exists()
