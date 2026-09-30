"""Independent gold and real production-projector -> frontend-observer checks."""
from copy import deepcopy
from pathlib import Path

import pytest

from gmagent.visualization.evaluation.dataset import DatasetError, load_dataset, validate_dataset
from gmagent.visualization.evaluation.metrics import DEFINITIONS, _units, evaluate_checkpoint
from gmagent.visualization.evaluation.runner import evaluate_observations, observe_current

ROOT = Path(__file__).resolve().parents[1]
DATASET_PATH = ROOT / "visualization_eval" / "business_state_cases.json"


@pytest.fixture(scope="module")
def production_run():
    dataset = load_dataset(DATASET_PATH)
    before = deepcopy(dataset)
    observations = observe_current(dataset, code_root=ROOT)
    assert dataset == before
    report = evaluate_observations(dataset, observations)
    return dataset, observations, report


def point_run(production_run, case_id, point_id=None):
    dataset, observations, _ = production_run
    case = next(case for case in dataset["cases"] if case["id"] == case_id)
    point = next((point for point in case["checkpoints"] if point["id"] == point_id), case["checkpoints"][0])
    index = [point for item in dataset["cases"] for point in item["checkpoints"]].index(point)
    item = observations["items"][index]
    return deepcopy(point), deepcopy(item["graph"]), deepcopy(item["observation"])


def work_node(graph):
    return next(node for node in graph["nodes"] if node["kind"] == "workstream")


def observed_brief(observation):
    return observation["briefs"][0]["brief"]


def test_dataset_is_explicitly_draft_and_has_five_cases_eight_checkpoints():
    dataset = load_dataset(DATASET_PATH)
    assert dataset["provenance"]["kind"] == "synthetic"
    assert dataset["provenance"]["annotationStatus"] == "draft_requires_human_review"
    assert len(dataset["cases"]) == 5
    assert sum(len(case["checkpoints"]) for case in dataset["cases"]) == 8
    assert len(DEFINITIONS) == 29
    facts = [fact["field"] for case in dataset["cases"] for point in case["checkpoints"]
             for work in point["gold"]["workstreams"] for fact in work["facts"]]
    assert {"current_summary", "next_step", "gate_reason", "gate_release_condition", "gate_waiting_for"} <= set(facts)


def test_real_production_graph_and_frontend_brief_meet_independent_gold(production_run):
    _, observations, report = production_run
    assert report["caseCount"] == 5 and report["checkpointCount"] == 8
    assert observations["producer"] == "local_production_projection_and_frontend_helpers"
    for name in ("structured_fact_coverage", "critical_fact_coverage", "progress_accuracy", "attention_hit_rate",
                 "card_key_fact_coverage", "evidence_assignment_precision", "evidence_assignment_recall"):
        metric = report["metrics"][name]
        assert metric["denominator"] > 0
        assert metric["numerator"] == metric["denominator"], (name, report["checkpoints"])
    assert report["metrics"]["structured_fact_coverage"]["denominator"] == 34
    assert report["metrics"]["blocker_reason_coverage"]["numerator"] == 1
    assert report["metrics"]["blocker_reason_coverage"]["denominator"] == 1
    assert report["metrics"]["stale_blocker_rate"]["numerator"] == 0
    assert report["metrics"]["stale_blocker_rate"]["denominator"] == 1
    assert report["metrics"]["unsupported_assertion_rate"]["numerator"] == 0
    assert report["metrics"]["unavailable_evidence_rate"]["numerator"] == 0
    # The legacy target metric still scores the old goal summary, not the new
    # current-summary population or the ten independent card content aliases.
    assert report["metrics"]["summary_target_hit_rate"]["denominator"] == 8
    assert report["metrics"]["card_key_fact_coverage"]["denominator"] == 10


def test_stage_gate_does_not_claim_whole_work_blocked(production_run):
    point, graph, observation = point_run(production_run, "preparation_with_stage_gate")
    node = work_node(graph)
    brief = observed_brief(observation)
    assert node["data"]["progressStatus"]["value"] == "running"
    assert not node["data"]["blockingReason"]
    assert brief["attention"]["kind"] == "gate" and brief["attention"]["scope"] == "stage"
    metric = evaluate_checkpoint(point, graph, observation)["metrics"]["blocker_reason_coverage"]
    assert metric["denominator"] == 0 and metric["value"] is None


def test_blocked_then_resolved_removes_old_reason_from_current_brief(production_run):
    _, before_graph, before_observed = point_run(production_run, "whole_work_blocked_then_resolved", "power_unavailable")
    after_point, after_graph, after_observed = point_run(production_run, "whole_work_blocked_then_resolved", "power_restored")
    assert work_node(before_graph)["data"]["blockingReason"] == "配电间封闭，无法接入电源。"
    assert observed_brief(before_observed)["attention"]["scope"] == "workstream"
    assert work_node(after_graph)["data"]["progressStatus"]["value"] == "running"
    assert not work_node(after_graph)["data"]["blockingReason"]
    assert observed_brief(after_observed)["gates"] == []
    assert not any("blocking_reason" in fields or "gate_reason" in fields
                   for fields, _ in _units(work_node(after_graph), observed_brief(after_observed)))
    result = evaluate_checkpoint(after_point, after_graph, after_observed, previously_blocked={"wiring"})
    assert result["metrics"]["stale_blocker_rate"]["numerator"] == 0


def test_acknowledgement_retains_accepted_summary_and_its_original_citation(production_run):
    _, _, first = point_run(production_run, "acknowledgement_does_not_replace_summary", "substantive_update")
    _, _, second = point_run(production_run, "acknowledgement_does_not_replace_summary", "after_acknowledgement")
    before, after = observed_brief(first), observed_brief(second)
    assert after["latest"]["text"] == "收到。"
    assert after["current"] == before["current"]
    assert after["current"]["evidenceIds"] == ["ack_m1"]
    assert after["current"]["source"] == "business_state.current_summary"
    assert after["hasNewerDiscussion"] is True
    assert second["cards"][0]["cardContent"]["summary"] == "三位嘉宾已确认，主持提纲仍在修改。"


def test_withdrawn_summary_is_redacted_and_not_trusted_reading(production_run):
    point, graph, observation = point_run(production_run, "withdrawn_evidence_is_not_trusted", "delivery_evidence_withdrawn")
    node, brief = work_node(graph), observed_brief(observation)
    assert node["data"]["businessState"]["currentSummary"]["text"] == ""
    assert node["data"]["businessState"]["currentSummary"]["evidenceAvailable"] is False
    assert brief["current"]["source"] == "message"
    assert brief["next"] is None
    assert node["data"]["progressStatus"]["value"] == "unknown"
    assert "delivery_m1" not in {item["id"] for item in node["data"]["evidence"]}
    assert not any("current_summary" in fields or "next_step" in fields for fields, _ in _units(node, brief))
    assert evaluate_checkpoint(point, graph, observation)["metrics"]["unsupported_assertion_rate"]["numerator"] == 0


@pytest.mark.parametrize("field,surface", [("current_summary", "current"), ("next_step", "next")])
def test_raw_business_state_without_actual_brief_surface_does_not_count(production_run, field, surface):
    point, graph, observation = point_run(production_run, "preparation_with_stage_gate")
    observed_brief(observation)[surface] = None
    result = evaluate_checkpoint(point, graph, observation)
    failure = next(item for item in result["failures"] if item.get("field") == field)
    assert failure["gapLayer"] == "presentation_or_alignment"
    assert result["metrics"]["structured_fact_coverage"]["numerator"] == 6


@pytest.mark.parametrize("field,surface", [("current_summary", "current"), ("next_step", "next")])
def test_same_text_attributed_to_message_cannot_count_as_accepted_field(production_run, field, surface):
    point, graph, observation = point_run(production_run, "preparation_with_stage_gate")
    observed_brief(observation)[surface]["source"] = "message"
    result = evaluate_checkpoint(point, graph, observation)
    assert any(item.get("field") == field for item in result["failures"])


@pytest.mark.parametrize("key", ["kind", "source", "scope", "reason", "progress"])
def test_structured_blocker_reason_requires_kind_scope_source_binding_and_blocked_progress(production_run, key):
    point, graph, observation = point_run(production_run, "whole_work_blocked_then_resolved")
    attention = observed_brief(observation)["attention"]
    data = work_node(graph)["data"]
    if key == "kind":
        attention["kind"] = "verification"
    elif key == "source":
        attention["source"] = "message"
    elif key == "scope":
        attention["scope"] = "stage"
    elif key == "reason":
        data["blockingReason"] = "与业务原因不相等的机器状态"
    else:
        data["progressStatus"]["value"] = "running"
    result = evaluate_checkpoint(point, graph, observation)
    assert result["metrics"]["blocker_reason_coverage"]["numerator"] == 0
    assert result["metrics"]["blocker_reason_coverage"]["denominator"] == 1


def test_stage_gate_with_coincident_text_and_accidental_blocking_field_still_fails_reason_coverage(production_run):
    point, graph, observation = point_run(production_run, "whole_work_blocked_then_resolved")
    observed_brief(observation)["attention"]["scope"] = "stage"
    assert evaluate_checkpoint(point, graph, observation)["metrics"]["blocker_reason_coverage"]["value"] == 0


def test_undisplayed_gate_waiting_field_cannot_gain_coverage_from_raw_json(production_run):
    point, graph, observation = point_run(production_run, "preparation_with_stage_gate")
    observed_brief(observation)["attention"].pop("waitingFor")
    result = evaluate_checkpoint(point, graph, observation)
    assert any(item.get("field") == "gate_waiting_for" for item in result["failures"])
    assert result["metrics"]["structured_fact_coverage"]["numerator"] == 6


def test_extra_gate_waiting_for_hidden_behind_reason_is_not_a_displayed_assertion():
    brief = {"gates": [{"id": "extra", "scope": "stage", "reason": "仍需复验", "waitingFor": "未渲染的等待对象",
                         "releaseCondition": "复验通过"}]}
    units = _units({}, brief)
    assert (("gate_reason",), "仍需复验") in units
    assert (("gate_release_condition",), "复验通过") in units
    assert not any("gate_waiting_for" in fields for fields, _ in units)


def test_accepted_not_started_is_measured_as_known_progress(production_run):
    point, graph, observation = point_run(production_run, "explicit_not_started")
    node = work_node(graph)
    assert node["data"]["progressStatus"]["value"] == "not_started"
    assert (("progress",), "not_started") in _units(node, observed_brief(observation))
    metric = evaluate_checkpoint(point, graph, observation)["metrics"]["progress_accuracy"]
    assert metric["numerator"] == metric["denominator"] == 1


def test_accepted_summary_wrong_text_is_an_unsupported_assertion(production_run):
    point, graph, observation = point_run(production_run, "acknowledgement_does_not_replace_summary")
    observed_brief(observation)["current"]["text"] = "所有议程均已结束，不需要主持提纲。"
    result = evaluate_checkpoint(point, graph, observation)
    assert result["metrics"]["unsupported_assertion_rate"]["numerator"] == 1
    assert any(item.get("field") == "current_summary" for item in result["failures"])


def test_changed_primary_gate_text_is_measured_not_hidden_by_raw_gate_value(production_run):
    point, graph, observation = point_run(production_run, "preparation_with_stage_gate")
    observed_brief(observation)["attention"]["text"] = "所有验收已经通过，无需等待。"
    result = evaluate_checkpoint(point, graph, observation)
    assert result["metrics"]["unsupported_assertion_rate"]["numerator"] == 1
    assert any(item.get("field") == "gate_reason" for item in result["failures"])


def test_blocker_reason_from_accepted_workstream_gate_is_detected_in_input(production_run):
    point, graph, observation = point_run(production_run, "whole_work_blocked_then_resolved")
    observed_brief(observation)["attention"]["scope"] = "stage"
    result = evaluate_checkpoint(point, graph, observation)
    failure = next(item for item in result["failures"] if item.get("field") == "blocking_reason")
    assert failure["gapLayer"] == "presentation_or_alignment"


def test_gold_cannot_cite_withdrawn_business_field_to_get_a_score():
    dataset = load_dataset(DATASET_PATH)
    point = dataset["cases"][3]["checkpoints"][1]
    gold = point["gold"]["workstreams"][0]
    gold["facts"].append({"id": "invalid-summary", "field": "current_summary", "values": ["旧交期仍有效"],
                          "critical": True, "evidenceIds": ["delivery_m1"]})
    with pytest.raises(DatasetError, match="fact evidence"):
        validate_dataset(dataset)


def test_removing_acceptance_metadata_is_not_mislabeled_a_presentation_gap(production_run):
    point, graph, observation = point_run(production_run, "preparation_with_stage_gate")
    point["snapshot"]["tasks"][0]["business_state"].pop("commit")
    observed_brief(observation)["current"] = None
    result = evaluate_checkpoint(point, graph, observation)
    failure = next(item for item in result["failures"] if item.get("field") == "current_summary")
    assert failure["gapLayer"] == "undetermined_input_or_annotation"


@pytest.mark.parametrize("mutation", [
    "nonexistent_id", "empty_id", "null_id", "no_brief_gate", "duplicate_brief_id",
    "brief_stage", "brief_resolved", "brief_reason_mismatch", "missing_business_state",
    "unaccepted_state", "missing_recorded_gate", "duplicate_recorded_id", "recorded_stage",
    "recorded_resolved", "recorded_evidence_unavailable", "recorded_reason_mismatch",
])
def test_gate_reason_requires_unique_active_record_binding(production_run, mutation):
    point, graph, observation = point_run(production_run, "whole_work_blocked_then_resolved")
    brief = observed_brief(observation)
    data = work_node(graph)["data"]
    attention = brief["attention"]
    gate = brief["gates"][0]
    state = data["businessState"]
    recorded = state["gates"][0]
    if mutation == "nonexistent_id":
        attention["gateId"] = "not-a-real-gate"
        attention["gateIndex"] = 0  # A matching index must not rescue a bad ID.
    elif mutation == "empty_id":
        attention["gateId"] = ""
    elif mutation == "null_id":
        attention["gateId"] = None
    elif mutation == "no_brief_gate":
        brief["gates"] = []
    elif mutation == "duplicate_brief_id":
        brief["gates"].append(deepcopy(gate))
    elif mutation == "brief_stage":
        gate["scope"] = "stage"
    elif mutation == "brief_resolved":
        gate["status"] = "resolved"
    elif mutation == "brief_reason_mismatch":
        gate["reason"] = "内容不一致的另一个问题"
    elif mutation == "missing_business_state":
        data.pop("businessState")
    elif mutation == "unaccepted_state":
        state["status"] = "proposed"
    elif mutation == "missing_recorded_gate":
        state["gates"] = []
    elif mutation == "duplicate_recorded_id":
        state["gates"].append(deepcopy(recorded))
    elif mutation == "recorded_stage":
        recorded["scope"] = "stage"
    elif mutation == "recorded_resolved":
        recorded["status"] = "resolved"
    elif mutation == "recorded_evidence_unavailable":
        recorded["evidenceAvailable"] = False
    else:
        recorded["reason"] = "原始结构化原因与显示不一致"
    result = evaluate_checkpoint(point, graph, observation)
    assert result["metrics"]["blocker_reason_coverage"]["value"] == 0
    assert any(item.get("field") == "blocking_reason" for item in result["failures"])


def test_older_gate_observation_with_explicit_valid_index_remains_compatible(production_run):
    point, graph, observation = point_run(production_run, "whole_work_blocked_then_resolved")
    attention = observed_brief(observation)["attention"]
    attention.pop("gateId")
    attention["gateIndex"] = 0
    result = evaluate_checkpoint(point, graph, observation)
    assert result["metrics"]["blocker_reason_coverage"]["value"] == 1


@pytest.mark.parametrize("index", [-1, 1, True, "0", None])
def test_gate_binding_index_fallback_rejects_invalid_or_ambiguous_indexes(production_run, index):
    point, graph, observation = point_run(production_run, "whole_work_blocked_then_resolved")
    attention = observed_brief(observation)["attention"]
    attention.pop("gateId")
    attention["gateIndex"] = index
    assert evaluate_checkpoint(point, graph, observation)["metrics"]["blocker_reason_coverage"]["value"] == 0
