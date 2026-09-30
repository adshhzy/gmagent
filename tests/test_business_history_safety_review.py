"""Independent security regressions for business-state version projection."""
from copy import deepcopy
import json

import pytest

from gmagent.visualization.service import GroupStateGraphService
from gmagent.visualization.business_state_readmodel import normalize_business_state
from test_visualization_business_history import apply, change, fact, messages


def node_for(state, *, status="active", **legacy):
    snapshot = {"group": {"groupKey": "history-safety-review"},
                "tasks": [{"id": "t1", "title": "Release", "status": status,
                           "business_state": state, **legacy}], "messages": list(messages().values())}
    graph = GroupStateGraphService(cache_size=0).project(snapshot, representation="workstreams", scope="all")
    return next(node for node in graph.nodes if node.kind == "workstream")


@pytest.mark.parametrize("field", ["progress_status", "business_status"])
@pytest.mark.parametrize("old_value", ["completed", "cancelled", "failed"])
def test_progress_revocation_cannot_resurrect_legacy_terminal_progress(field, old_value):
    state = apply(None, {"progress": fact("in_progress", "m1")}, 1)
    state = apply(state, {"changes": [change("progress", "withdraw", "m2")]}, 2)
    node = node_for(state, **{field: old_value})
    assert node.data["progressStatus"]["value"] == "unknown"
    assert node.data["progressStatus"]["source"] == "task.business_state.progress.withdrawn"
    assert node.terminal is False


@pytest.mark.parametrize("status", ["completed", "cancelled", "failed"])
def test_progress_revocation_does_not_reopen_real_task_terminal(status):
    state = apply(None, {"progress": fact("in_progress", "m1")}, 1)
    state = apply(state, {"changes": [change("progress", "withdraw", "m2")]}, 2)
    node = node_for(state, status=status, progress_status="in_progress")
    assert node.data["progressStatus"]["value"] == status
    assert node.data["progressStatus"]["source"] == "task.status"


@pytest.mark.parametrize("operation", ["complete", "cancel", "withdraw"])
def test_original_message_revocation_does_not_launder_terminal_value_but_keeps_material_lifecycle(operation):
    state = apply(None, {"next_step": fact("Sensitive old next action", "m1")}, 1)
    state = apply(state, {"changes": [change("next_step", operation, "m2")]}, 2)
    evidence = messages()
    evidence["m1"]["metadata"] = {"lifecycleStatus": "withdrawn"}
    result, _ = normalize_business_state({"business_state": state}, evidence)
    assert result["nextStep"] is None
    assert "Sensitive old next action" not in json.dumps(result)
    event = result["history"]["versions"][-1]
    assert event["material"] is True
    assert event["changes"][0]["after"]["text"] == ""


def test_empty_terminal_source_is_not_verifiable_or_material():
    state = apply(None, {"next_step": fact("Contact the supplier", "m1")}, 1)
    state = apply(state, {"changes": [change("next_step", "complete", "m2")]}, 2)
    evidence = messages()
    evidence["m2"]["text"] = "  "
    result, _ = normalize_business_state({"business_state": state}, evidence)
    event = result["history"]["versions"][-1]
    assert event["material"] is False
    assert result["factLifecycle"]["nextStep"]["lifecycleEvidenceAvailable"] is False


def test_history_versions_do_not_overlay_current_task_owner_or_latest_summary():
    state = apply(None, {"summary": fact("Earlier information", "m1")}, 1)
    state = apply(state, {"summary": fact("Later information", "m2")}, 2)
    original = deepcopy(state)
    node = node_for(state, owner="Future person", objective="Future objective")
    first = node.data["businessState"]["history"]["versions"][0]
    assert first["state"]["currentSummary"]["text"] == "Earlier information"
    for later in ("Later information", "Future person", "Future objective"):
        assert later not in json.dumps(first)
    assert state == original


def test_unavailable_source_does_not_admit_ambiguous_same_timestamp_future_evidence():
    state = apply(None, {"summary": fact("Original information", "m1")}, 1)
    snapshot = state["events"][0]["state_after"]
    snapshot["summary"]["value"] = "Future same-timestamp information"
    snapshot["summary"]["evidence_message_ids"] = ["m2"]
    evidence = messages()
    evidence["m2"]["timestamp"] = evidence["m1"]["timestamp"]
    evidence["m2"]["text"] = "Future same-timestamp source"
    evidence["m1"]["metadata"] = {"lifecycleStatus": "withdrawn"}
    result, _ = normalize_business_state({"business_state": state}, evidence)
    first = result["history"]["versions"][0]
    assert first["evidenceAvailable"] is False
    assert first["state"]["currentSummary"]["evidenceAvailable"] is False
    assert "Future same-timestamp" not in json.dumps(first)
