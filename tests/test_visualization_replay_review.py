from copy import deepcopy
import json

import pytest

from gmagent.visualization.replay_review import replay_record_review


def record(turn):
    return {"group_key": f"g{turn}", "metadata": {"replay": {"synthetic": True, "liveModel": True, "caseId": "case",
            "turn": turn, "sourceGroupKey": "original", "message": {"id": f"m{turn}"}}},
            "snapshot": {"messages": [{"id": f"m{i}", "text": f"line{i}"} for i in range(1, turn + 1)],
                         "tasks": [{"id": "t", "title": "预算", "objective": "145 万" if turn == 2 else "148 万",
                                    "status": "active", "revision": turn, "modelConfig": {"secret": "NEVER_EXPORT"}}]}}


def test_replay_review_compares_saved_fields_without_modifying_or_exporting_internal_data():
    previous, current = record(1), record(2)
    backup = deepcopy((previous, current))
    diff = replay_record_review(current, previous)
    assert diff["changes"][0]["fields"] == [{"field": "objective", "label": "讨论目标", "before": "148 万", "after": "145 万"}]
    assert "NEVER_EXPORT" not in json.dumps(diff)
    assert (previous, current) == backup
    current["snapshot"]["tasks"][0]["objective"] = "148 万"
    assert replay_record_review(current, previous)["changes"] == []


@pytest.mark.parametrize("invalid", ["missing", "other_case", "other_source", "future", "changed_prefix", "not_synthetic"])
def test_review_refuses_wrong_or_unverifiable_adjacent_frame(invalid):
    previous, current = record(1), record(2)
    if invalid == "missing": previous = None
    elif invalid == "other_case": previous["metadata"]["replay"]["caseId"] = "other"
    elif invalid == "other_source": previous["metadata"]["replay"]["sourceGroupKey"] = "other"
    elif invalid == "future": current["snapshot"]["messages"].append({"id": "future"})
    elif invalid == "changed_prefix": current["snapshot"]["messages"][0]["text"] = "changed"
    else: current["metadata"]["replay"]["synthetic"] = False
    with pytest.raises(ValueError): replay_record_review(current, previous)


def test_first_frame_has_no_fabricated_previous_value_and_nested_payload_is_not_exposed():
    current = record(1)
    current["snapshot"]["tasks"][0]["dependencies"] = {"secret": "DO_NOT_EXPORT"}
    result = replay_record_review(current)
    assert all(field["before"] is None for field in result["changes"][0]["fields"])
    assert "DO_NOT_EXPORT" not in json.dumps(result)
