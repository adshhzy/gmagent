"""Business observations remain evidence-bound through the real map projector."""
from copy import deepcopy

import pytest

from gmagent.visualization.business_state_readmodel import normalize_business_state
from gmagent.visualization.service import GroupStateGraphService


def sample():
    provenance = {"command_id": "command-1", "source_message_id": "m1", "observed_at": "2026-09-10T10:00:00+08:00", "revision": 1}

    def fact(value):
        return {"value": value, "evidence_message_ids": ["m1"], "provenance": deepcopy(provenance)}

    business = {"commit": provenance, "summary": fact("演练已通过，准备继续，最终放行等待 UAT。"),
                "progress": fact("in_progress"), "next_step": fact("外贸区复验通过后召开放行会。"),
                "gates": [{"id": "uat", "status": "active", "scope": "stage", "stage": "切换放行",
                           "reason": fact("税率回写 P0 尚未验收"), "release_condition": fact("外贸区复验通过"),
                           "waiting_for": fact("外贸区"), "evidence_message_ids": ["m1"], "provenance": provenance}]}
    return {"group": {"groupKey": "business-state-test", "displayName": "切换筹备"},
            "tasks": [{"id": "t1", "title": "切换准备", "status": "active", "business_state": business,
                       "updated_from_message_id": "m2", "evidence_message_ids": ["m2"]}],
            "messages": [{"id": "m1", "text": "演练已通过，准备继续，最终放行等待 UAT。", "timestamp": "2026-09-10T10:00:00+08:00"},
                         {"id": "m2", "text": "收到，我再核对一下。", "timestamp": "2026-09-10T10:01:00+08:00"}]}


def graph(snapshot, **kwargs):
    return GroupStateGraphService(cache_size=0).project(snapshot, representation="workstreams", **kwargs)


def work(result):
    return next(node for node in result.nodes if node.kind == "workstream")


def test_stage_gate_keeps_work_running_and_is_in_attention_scope():
    state = sample()
    original = deepcopy(state)
    node = work(graph(state, scope="attention", include_evidence=True))
    assert node.data["progressStatus"]["value"] == "running"
    assert node.data["executionStatus"]["value"] == "not_requested"
    assert node.data["blockingReason"] is None
    brief = node.data["businessState"]
    assert brief["currentSummary"]["text"].startswith("演练已通过")
    assert brief["hasNewerDiscussion"] is True
    assert brief["gates"][0]["scope"] == "stage"
    assert brief["gates"][0]["releaseCondition"] == "外贸区复验通过"
    assert {item["id"] for item in node.data["evidence"]} == {"m1", "m2"}
    assert state == original


def test_uncommitted_observation_never_becomes_a_current_fact():
    state = sample()
    del state["tasks"][0]["business_state"]["commit"]
    node = work(graph(state))
    assert node.data["businessState"] is None
    assert node.data["progressStatus"]["value"] == "unknown"
    assert any("尚无已接受" in value for value in node.data["statusWarnings"])


@pytest.mark.parametrize("mutation", ["withdrawn", "absent", "empty_ids"])
def test_evidence_loss_does_not_present_a_supported_business_summary(mutation):
    state = sample()
    if mutation == "withdrawn":
        state["messages"][0]["metadata"] = {"lifecycleStatus": "withdrawn"}
    elif mutation == "absent":
        state["messages"] = state["messages"][1:]
    else:
        for field in ("summary", "progress", "next_step"):
            state["tasks"][0]["business_state"][field]["evidence_message_ids"] = []
    node = work(graph(state, include_evidence=True))
    assert node.data["businessState"]["currentSummary"]["evidenceAvailable"] is False
    assert node.data["progressStatus"]["value"] == "unknown"
    assert node.data["statusWarnings"]
    if mutation != "empty_ids":
        assert "m1" not in {item["id"] for item in node.data["evidence"]}


def test_workstream_blocker_has_reason_then_resolution_replaces_legacy_reason():
    state = sample()
    raw = state["tasks"][0]["business_state"]
    raw["progress"]["value"] = "blocked"
    raw["gates"][0]["scope"] = "workstream"
    node = work(graph(state))
    assert node.data["progressStatus"]["value"] == "blocked"
    assert node.data["blockingReason"] == "税率回写 P0 尚未验收"
    state["tasks"][0]["blocking_reason"] = "旧税率卡点"
    raw["progress"]["value"] = "in_progress"
    raw["gates"][0]["status"] = "resolved"
    node = work(graph(state))
    assert node.data["blockingReason"] is None
    assert node.data["businessState"]["gates"][0]["status"] == "resolved"
    assert not any(node.kind == "workstream" for node in graph(state, scope="attention").nodes)
    assert state["tasks"][0]["blocking_reason"] == "旧税率卡点"


def test_terminal_record_is_not_revived_and_conflict_is_explained():
    state = sample()
    state["tasks"][0]["status"] = "cancelled"
    node = work(graph(state, scope="all"))
    assert node.data["progressStatus"]["value"] == "cancelled"
    assert node.data["businessState"]["conflicts"]


def test_summary_only_observation_does_not_clear_existing_blocker():
    state = sample()
    task = state["tasks"][0]
    task.update(status="blocked", blocking_reason="已提交原因")
    task["business_state"]["progress"] = None
    node = work(graph(state))
    assert node.data["blockingReason"] == "已提交原因"


def test_new_discussion_marker_compares_instants_not_time_strings():
    state = sample()
    state["messages"][1]["timestamp"] = "2026-09-10T01:59:00Z"
    result, _ = normalize_business_state(state["tasks"][0], {item["id"]: item for item in state["messages"]})
    assert result["hasNewerDiscussion"] is False


def test_not_started_is_explicit_and_not_a_gm_execution_state():
    state = sample()
    state["tasks"][0]["business_state"]["progress"]["value"] = "not_started"
    node = work(graph(state))
    assert node.data["progressStatus"]["value"] == "not_started"
    assert node.data["progressStatus"]["label"] == "尚未开始"
    assert node.data["executionStatus"]["value"] == "not_requested"


def test_gate_wide_citation_does_not_launder_an_unsupported_reason():
    state = sample()
    state["tasks"][0]["business_state"]["gates"][0]["reason"]["evidence_message_ids"] = []
    node = work(graph(state))
    assert node.data["businessState"]["gates"][0]["evidenceAvailable"] is False
