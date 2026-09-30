from copy import deepcopy

import pytest

from gmagent.visualization.reading_context import actor_identity, member_directory
from gmagent.visualization.service import GroupStateGraphService


def fixture():
    return {"schemaVersion": "6.0", "group": {"groupKey": "reading-test", "members": [
        {"id": "u-app", "displayName": "唐宁-App", "aliases": ["唐宁"], "metadata": {"private": "NOT_PUBLIC"}},
        {"id": "u-ship", "displayName": "袁哲-履约", "aliases": ["袁哲"]}]},
        "tasks": [{"id": "app", "title": "App 复审", "status": "active", "owner": "唐宁", "evidence_message_ids": ["m1"]},
                  {"id": "ship", "title": "设备出库", "status": "active", "owner": {"id": "u-ship"}, "evidence_message_ids": ["m1"],
                   "dependencies": [{"task_id": "app", "status": "active", "reason": "复审未通过", "waiting_for": "App 审核结果",
                                     "release_condition": "审核通过且产品放行", "scope": "stage", "stage": "正式出库",
                                     "evidence_message_ids": ["m2"]}]}],
        "messages": [{"id": "m1", "author": "唐宁-App", "text": "今晚提交复审", "timestamp": "2026-09-01T09:00:00Z"},
                     {"id": "m2", "author": {"id": "u-ship"}, "text": "打包可以继续，正式出库等 App 审核通过及产品放行", "timestamp": "2026-09-01T09:01:00Z"}]}


def project(state, **kwargs):
    return GroupStateGraphService().project(state, representation="workstreams", scope="all", include_evidence=True, **kwargs)


def ship(graph):
    return next(node for node in graph.nodes if node.kind == "workstream" and node.record_ref.id == "ship")


def test_explicit_dependency_exposes_field_provenance_and_keeps_business_status_unchanged():
    state = fixture()
    before = deepcopy(state)
    graph = project(state)
    link = ship(graph).data["dependencyLinks"][0]
    assert link["verified"] is True
    assert (link["reason"], link["stage"], link["releaseCondition"]) == ("复审未通过", "正式出库", "审核通过且产品放行")
    assert link["evidenceMessageIds"] == ["m2"]
    assert "m2" in ship(graph).data["evidenceMessageIds"]
    assert next(edge for edge in graph.relation_edges if edge.kind == "depends_on").source == ship(graph).id
    assert ship(graph).data["progressStatus"]["value"] == "unknown", "a dependency is not a whole-work status change"
    assert state == before


@pytest.mark.parametrize("mode", ["missing", "withdrawn", "resolved", "cancelled", "terminal", "target_terminal", "no_state", "bad_target"])
def test_unverifiable_or_closed_dependency_is_never_an_active_impact(mode):
    state = fixture()
    dep = state["tasks"][1]["dependencies"][0]
    if mode == "missing": dep["evidence_message_ids"] = ["missing"]
    elif mode == "withdrawn": state["messages"][1]["withdrawn"] = True
    elif mode in {"resolved", "cancelled"}: dep["status"] = mode
    elif mode == "terminal": state["tasks"][1]["status"] = "completed"
    elif mode == "target_terminal": state["tasks"][0]["status"] = "completed"
    elif mode == "no_state": dep.pop("status")
    else: dep["task_id"] = "external"
    graph = project(state)
    link = ship(graph).data["dependencyLinks"][0]
    assert link["verified"] is False
    if mode in {"missing", "withdrawn"}: assert link["reason"] == ""
    if mode in {"resolved", "cancelled", "terminal"}: assert not any(edge.kind == "depends_on" for edge in graph.relation_edges)


def test_free_text_shared_evidence_and_duplicate_closed_refs_do_not_invent_dependencies():
    state = fixture()
    state["tasks"][1]["dependencies"] = ["App 复审", "等唐宁审核", {"id": "a-condition-id", "text": "App 复审"}]
    assert ship(project(state)).data["dependencyLinks"] == []
    state["tasks"][1]["dependencies"] = ["app", {"task_id": "app", "status": "resolved"}]
    assert not any(edge.kind == "depends_on" for edge in project(state).relation_edges)


def test_member_matching_requires_an_explicit_id_or_a_unique_recorded_alias():
    directory = member_directory([{ "id": "a", "displayName": "王晨", "aliases": ["小王"] },
                                  { "id": "b", "displayName": "王晨", "aliases": ["王老师"] }])
    assert actor_identity("王晨", directory) == {"memberId": "", "basis": "ambiguous"}
    assert actor_identity("小王", directory)["memberId"] == "a"
    assert actor_identity("王", directory)["memberId"] == ""
    assert actor_identity({"id": "missing", "displayName": "小王"}, directory)["memberId"] == ""
    assert member_directory([{"id": "same", "name": "甲"}, {"id": "same", "name": "乙"}]) == {}


def test_reading_member_metadata_is_minimal_and_speaking_does_not_assign_ownership():
    state = fixture()
    state["tasks"][0]["participants"] = ["袁哲", "未匹配的人"]
    graph = project(state)
    root = next(node for node in graph.nodes if node.kind == "group")
    assert root.data["readingMembers"] == [{"id": "u-app", "label": "唐宁-App"}, {"id": "u-ship", "label": "袁哲-履约"}]
    assert ship(graph).data["ownerIdentity"]["memberId"] == "u-ship"
    assert ship(graph).data["discussionMemberIds"] == ["u-app", "u-ship"]
    assert "NOT_PUBLIC" not in graph.model_dump_json()
    app = next(node for node in graph.nodes if node.kind == "workstream" and node.record_ref.id == "app")
    assert app.data["participantMemberIds"] == ["u-ship"]


def test_dependency_target_is_retained_as_reference_when_outside_node_budget():
    state = fixture()
    state["tasks"][1]["created_at"] = "2026-01-01"
    state["tasks"][0]["created_at"] = "2026-02-01"
    graph = project(state, max_nodes=2)
    assert ship(graph).data["dependencyLinks"][0]["targetWorkstreamId"]
    assert not any(edge.kind == "depends_on" for edge in graph.relation_edges)


def test_releasing_one_stage_does_not_release_another_dependency_on_the_same_task():
    state = fixture()
    closed = deepcopy(state["tasks"][1]["dependencies"][0])
    closed.update({"stage": "打包", "status": "resolved"})
    state["tasks"][1]["dependencies"].insert(0, closed)
    links = ship(project(state)).data["dependencyLinks"]
    assert links[0]["verified"] is False
    assert links[1]["verified"] is True


def test_native_string_dependency_binds_only_to_its_own_field_fact_not_the_latest_message():
    state = fixture()
    task = state["tasks"][1]
    task["dependencies"] = ["app"]
    task["updated_from_message_id"] = "m1"
    assert ship(project(state)).data["dependencyLinks"][0]["verified"] is False
    task["field_items"] = [{"field": "dependency", "value": "app", "status": "active", "source_message_id": "m2"}]
    link = ship(project(state)).data["dependencyLinks"][0]
    assert link["verified"] is True
    assert link["source"] == "task.field_items"
    assert link["evidenceMessageIds"] == ["m2"]
    assert link["reason"] == "", "field-level task reference is not a reason or release condition"
    task["field_items"][0]["value"] = "App 复审"
    assert ship(project(state)).data["dependencyLinks"][0]["verified"] is False
    task["field_items"][0].update({"value": "app", "status": "resolved"})
    assert not any(edge.kind == "depends_on" for edge in project(state).relation_edges)
