from copy import deepcopy
import pytest

from gmagent.visualization.replay_graph import project_replay_frame
from gmagent.visualization.service import GroupStateGraphService
from scripts.benchmark_visualization_history import fixture


def inputs():
    snapshot = fixture(1, tracks=1)
    snapshot["messages"].append({"id": "m-new", "text": "先别算周四，新交期还没定。", "author": "周宁", "timestamp": "2026-09-01T00:01:00+00:00"})
    graph = GroupStateGraphService().project(snapshot, scope="all", representation="workstreams", include_evidence=True).model_dump(by_alias=True)
    frame = {"synthetic": True, "liveModel": True, "turn": 2, "message": {"id": "m-new"}}
    return snapshot, graph, frame


def test_new_unaccepted_utterance_is_visible_but_never_fabricates_evidence_or_state():
    snapshot, graph, frame = inputs()
    original = deepcopy((snapshot, graph))
    assert not any(node["id"] == "message:m-new" for node in graph["nodes"])
    replay = project_replay_frame(graph, snapshot, frame)
    assert replay["replay"]["visibleTranscriptCount"] == 2
    assert replay["replay"]["updatedWorkstreamIds"] == []
    assert replay["replay"]["currentMessageNodeId"] == "message:m-new"
    current = next(node for node in replay["nodes"] if node["id"] == "message:m-new")
    assert current["data"]["replayUnlinked"] and current["data"]["replayCurrent"]
    assert current["data"]["workstreamIds"] == []
    assert not any(edge["source"] == current["id"] or edge["target"] == current["id"] for edge in replay["relationEdges"] + replay["layoutEdges"])
    assert [node for node in graph["nodes"] if node["kind"] == "workstream"] == [node for node in replay["nodes"] if node["kind"] == "workstream"]
    assert (snapshot, graph) == original


def test_updated_event_is_classified_without_reinterpreting_text():
    snapshot = fixture(2, tracks=1)
    graph = GroupStateGraphService().project(snapshot, scope="all", representation="workstreams", include_evidence=True, history_mode="deferred").model_dump(by_alias=True)
    replay = project_replay_frame(graph, snapshot, {"synthetic": True, "liveModel": True, "turn": 2, "message": {"id": "m-1"}})
    assert replay["replay"]["updatedWorkstreamIds"] == ["workstream:task:task-0"]
    assert replay["replay"]["currentMessageLinked"] is True


def test_historical_record_diffs_are_separate_from_business_fact_events():
    snapshot, graph, frame = inputs()
    frame.update(recordingKind="historical_receipts", archive={"sourceRecordChanges": [{"type": "task", "id": "task-0"}]})
    replay = project_replay_frame(graph, snapshot, frame)["replay"]
    assert replay["changeBasis"] == "saved_task_records"
    assert replay["historicalRecordChangeCount"] == 1
    assert replay["historicalUpdatedWorkstreamIds"] == ["workstream:task:task-0"]
    assert replay["updatedWorkstreamIds"] == [], "historical task changes must not invent modern accepted business events"


def test_source_unavailable_is_not_recreated_from_metadata():
    snapshot, graph, frame = inputs()
    snapshot["messages"][-1]["withdrawn"] = True
    frame["message"]["text"] = "Do not resurrect this body"
    replay = project_replay_frame(graph, snapshot, frame)
    assert replay["replay"]["currentMessageAvailable"] is False
    assert replay["replay"]["currentMessageNodeId"] is None
    assert not any(node["id"] == "message:m-new" for node in replay["nodes"])


def test_future_snapshot_and_non_recording_sources_are_rejected():
    snapshot, graph, frame = inputs()
    snapshot["messages"].append({"id": "future", "text": "未来消息", "timestamp": "2026-09-01T00:02:00Z"})
    with pytest.raises(ValueError, match="not_at_frame"):
        project_replay_frame(graph, snapshot, frame)
    with pytest.raises(ValueError, match="not_found"):
        project_replay_frame(graph, snapshot, {**frame, "synthetic": False})


def test_budget_retains_current_message_and_reports_omitted_transcript():
    snapshot, graph, frame = inputs()
    replay = project_replay_frame(graph, snapshot, frame, max_nodes=3)
    assert len(replay["nodes"]) == 3
    assert replay["replay"]["omittedTranscriptCount"] == 1
    assert replay["replay"]["currentMessageAvailable"]
