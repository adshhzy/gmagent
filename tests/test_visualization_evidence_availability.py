from copy import deepcopy

import pytest

from gmagent.visualization.evidence_availability import is_readable_message, readable_message_index
from gmagent.visualization.service import GroupStateGraphService


@pytest.mark.parametrize("record", [
    {"status": "withdrawn", "metadata": {"lifecycleStatus": "active"}},
    {"status": "active", "metadata": {"lifecycleStatus": "withdrawn"}},
    {"metadata": {"lifecycleStatus": "active", "lifecycle_status": "deleted"}},
    {"deleted": True}, {"metadata": {"is_withdrawn": True}},
])
def test_any_revocation_marker_vetoes_availability(record):
    assert not is_readable_message(record)


def test_delivery_status_is_not_a_withdrawal_and_input_is_unchanged():
    source = [{"id": "m1", "status": "sent", "text": "准备继续。"}]
    original = deepcopy(source)
    assert readable_message_index(source) == {"m1": source[0]}
    assert source == original


@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_active_record_cannot_resurrect_withdrawn_evidence(reverse):
    source = [{"id": "m1", "text": "已撤回原话", "status": "deleted"},
              {"id": "m1", "text": "旧副本", "status": "active"}]
    if reverse:
        source.reverse()
    assert readable_message_index(source) == {}


def test_conflicting_terminal_work_is_in_attention_scope_without_active_gate():
    commit = {"command_id": "cmd1", "observed_at": "2026-09-10T10:00:00Z", "source_message_id": "m1", "revision": 1}
    state = {"group": {"groupKey": "conflict"}, "tasks": [{
        "id": "t1", "title": "布线", "status": "cancelled",
        "business_state": {"commit": commit, "progress": {"value": "in_progress", "evidence_message_ids": ["m1"], "provenance": commit}, "gates": []},
    }], "messages": [{"id": "m1", "timestamp": "2026-09-10T10:00:00Z", "text": "布线继续。"}]}
    original = deepcopy(state)
    graph = GroupStateGraphService(cache_size=0).project(state, representation="workstreams", scope="attention")
    node = next(node for node in graph.nodes if node.kind == "workstream")
    assert node.data["progressStatus"]["value"] == "cancelled"
    assert node.data["businessState"]["conflicts"]
    assert state == original
