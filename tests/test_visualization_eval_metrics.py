"""Arithmetic and deliberate failure injection, independent of fixture scores."""
from copy import deepcopy
from itertools import permutations
import random

import pytest

from gmagent.visualization.evaluation.metrics import (
    DEFINITIONS, _align, aggregate_metrics, check_thresholds, evaluate_checkpoint, normalize, ratio,
)


def fact(fid, field, value, *, critical=True):
    return {"id": fid, "field": field, "values": [value], "evidenceIds": ["m1"], "critical": critical}


def sample():
    gold = {"id": "budget", "recordRefs": [{"type": "task", "id": "a"}],
            "evidenceIds": ["m1"], "progress": "blocked", "owner": "李清", "deadline": "周五",
            "blocker": {"active": True, "reasonValues": ["报价没回"], "evidenceIds": ["m1"]},
            "attention": {"allowedKinds": ["blocker"], "requiredAny": ["报价没回"]},
            "facts": [fact("goal", "objective", "核对活动预算"), fact("owner", "owner", "李清"),
                      fact("due", "deadline", "周五"), fact("reason", "blocking_reason", "报价没回")]}
    message = {"id": "m1", "text": "我来核对活动预算，周五交。不过报价没回，卡住了。", "author": {"displayName": "李清"}}
    point = {"id": "t1", "snapshot": {"messages": [message, {"id": "m2", "text": "海报我已经发了。"}],
             "tasks": [{"id": "a", "objective": "核对活动预算", "owner": "李清", "deadline": "周五", "blocking_reason": "报价没回"}]},
             "gold": {"claimCoverage": "closed_world", "workstreams": [gold]}}
    node = {"id": "n1", "kind": "workstream", "data": {"recordRefs": deepcopy(gold["recordRefs"]),
            "evidence": [deepcopy(message)], "progressStatus": {"value": "blocked"},
            "executionStatus": {"value": "not_requested"}, "blockingReason": "报价没回"}}
    graph = {"nodes": [node], "layoutEdges": [], "relationEdges": []}
    brief = {"summary": {"source": "task.objective", "text": "核对活动预算"}, "points": [], "arrangements": [],
             "constraints": [], "owner": "李清", "deadline": "周五",
             "attention": {"kind": "blocker", "title": "当前卡点", "text": "报价没回"}}
    observation = {"briefs": [{"nodeId": "n1", "brief": brief}]}
    return point, graph, observation


def score(point=None, graph=None, observation=None, **kwargs):
    return evaluate_checkpoint(point, graph, observation, **kwargs)["metrics"]


def assert_fraction(metrics, name, numerator, denominator):
    assert metrics[name]["numerator"] == numerator
    assert metrics[name]["denominator"] == denominator
    assert metrics[name]["value"] == (pytest.approx(numerator / denominator) if denominator else None)


def test_fully_supported_read_model_has_explicit_denominators():
    metrics = score(*sample())
    assert_fraction(metrics, "structured_fact_coverage", 4, 4)
    assert_fraction(metrics, "unsupported_assertion_rate", 0, 5)
    assert_fraction(metrics, "blocker_recall", 1, 1)
    assert_fraction(metrics, "fact_evidence_coverage", 4, 4)
    assert_fraction(metrics, "summary_target_hit_rate", 1, 1)
    assert_fraction(metrics, "grouping_pair_precision", 0, 0)


def test_missing_predictions_cannot_pass_by_abstaining():
    point, graph, observation = sample()
    graph["nodes"] = []
    observation["briefs"] = []
    metrics = score(point, graph, observation)
    for name in ("track_recall", "blocker_recall", "attention_hit_rate", "progress_accuracy"):
        assert_fraction(metrics, name, 0, 1)
    assert_fraction(metrics, "structured_fact_coverage", 0, 4)
    assert_fraction(metrics, "track_precision", 0, 0)
    assert_fraction(metrics, "unsupported_assertion_rate", 0, 0)


def test_empty_assertions_do_not_become_perfect_precision():
    point, graph, observation = sample()
    graph["nodes"][0]["data"]["progressStatus"]["value"] = "unknown"
    observation["briefs"][0]["brief"] = {"summary": {"source": "unavailable"}}
    metrics = score(point, graph, observation)
    assert_fraction(metrics, "unsupported_assertion_rate", 0, 0)
    assert_fraction(metrics, "critical_fact_coverage", 0, 4)


@pytest.mark.parametrize("field,wrong", [("owner", "王强"), ("deadline", "下周五")])
def test_wrong_arrangement_is_unsupported_and_not_covered(field, wrong):
    point, graph, observation = sample()
    observation["briefs"][0]["brief"][field] = wrong
    metrics = score(point, graph, observation)
    assert_fraction(metrics, "unsupported_assertion_rate", 1, 5)
    assert_fraction(metrics, f"known_{field}_accuracy", 0, 1)
    assert_fraction(metrics, "structured_fact_coverage", 3, 4)


@pytest.mark.parametrize("field,alias", [("owner", "小李"), ("deadline", "星期五")])
def test_explicit_aliases_are_consistent_across_metrics(field, alias):
    point, graph, observation = sample()
    for item in point["gold"]["workstreams"][0]["facts"]:
        if item["field"] == field:
            item["values"].append(alias)
    observation["briefs"][0]["brief"][field] = alias
    metrics = score(point, graph, observation)
    assert_fraction(metrics, f"known_{field}_accuracy", 1, 1)
    assert_fraction(metrics, "unsupported_assertion_rate", 0, 5)


def test_negation_does_not_match_as_keyword_or_substring():
    point, graph, observation = sample()
    observation["briefs"][0]["brief"]["summary"]["text"] = "不需要核对活动预算"
    metrics = score(point, graph, observation)
    assert_fraction(metrics, "structured_fact_coverage", 3, 4)
    assert_fraction(metrics, "unsupported_assertion_rate", 1, 5)
    assert_fraction(metrics, "summary_target_hit_rate", 0, 1)


def test_quotes_are_traceable_but_not_structured_extraction():
    point, graph, observation = sample()
    observation["briefs"][0]["brief"]["summary"] = {
        "source": "message", "evidenceId": "m1", "text": point["snapshot"]["messages"][0]["text"]}
    metrics = score(point, graph, observation)
    assert_fraction(metrics, "quote_integrity", 1, 1)
    assert_fraction(metrics, "structured_fact_coverage", 3, 4)
    assert_fraction(metrics, "summary_target_hit_rate", 0, 1)
    assert metrics["quote_fallback_rate"]["direction"] == "descriptive"


def test_edited_quote_is_not_an_intact_quote():
    point, graph, observation = sample()
    observation["briefs"][0]["brief"]["summary"] = {"source": "message", "evidenceId": "m1", "text": "预算已批准"}
    assert_fraction(score(point, graph, observation), "quote_integrity", 0, 1)


def test_valid_evidence_id_does_not_hide_fabricated_evidence_text():
    point, graph, observation = sample()
    graph["nodes"][0]["data"]["evidence"][0]["text"] = "预算已批准"
    metrics = score(point, graph, observation)
    assert_fraction(metrics, "evidence_assignment_precision", 1, 1)
    assert_fraction(metrics, "evidence_text_integrity", 0, 1)


def test_true_evidence_from_wrong_topic_has_wrong_assignment():
    point, graph, observation = sample()
    graph["nodes"][0]["data"]["evidence"] = [point["snapshot"]["messages"][1]]
    metrics = score(point, graph, observation)
    assert_fraction(metrics, "evidence_assignment_precision", 0, 1)
    assert_fraction(metrics, "evidence_assignment_recall", 0, 1)
    assert_fraction(metrics, "fact_evidence_coverage", 0, 4)
    assert_fraction(metrics, "evidence_text_integrity", 1, 1)


@pytest.mark.parametrize("mode", ["future", "withdrawn"])
def test_unavailable_message_cannot_be_presented_as_evidence(mode):
    point, graph, observation = sample()
    if mode == "future":
        graph["nodes"][0]["data"]["evidence"][0]["id"] = "future"
    else:
        point["snapshot"]["messages"][0]["metadata"] = {"lifecycleStatus": "withdrawn"}
    metrics = score(point, graph, observation)
    assert_fraction(metrics, "unavailable_evidence_rate", 1, 1)
    assert_fraction(metrics, "fact_evidence_coverage", 0, 4)


def test_resolved_work_cannot_keep_an_old_blocked_status():
    point, graph, observation = sample()
    gold = point["gold"]["workstreams"][0]
    gold["progress"] = "completed"
    gold["blocker"] = {"active": False, "reasonValues": [], "evidenceIds": []}
    gold["facts"] = [f for f in gold["facts"] if f["field"] != "blocking_reason"]
    gold["attention"] = {"allowedKinds": ["closed"], "requiredAny": []}
    metrics = score(point, graph, observation, previously_blocked={"budget"})
    assert_fraction(metrics, "stale_blocker_rate", 1, 1)
    assert_fraction(metrics, "blocker_precision", 0, 1)
    assert_fraction(metrics, "progress_accuracy", 0, 1)
    assert_fraction(metrics, "attention_hit_rate", 0, 1)


def test_blocker_kind_without_correct_reason_does_not_get_attention_credit():
    point, graph, observation = sample()
    observation["briefs"][0]["brief"]["attention"]["text"] = "某项事情卡住了，原因待补充"
    metrics = score(point, graph, observation)
    assert_fraction(metrics, "blocker_recall", 1, 1)
    assert_fraction(metrics, "blocker_reason_coverage", 0, 1)
    assert_fraction(metrics, "attention_hit_rate", 0, 1)


def test_missing_fact_failure_distinguishes_clear_display_gap_from_uncertain_input():
    point, graph, observation = sample()
    observation["briefs"][0]["brief"]["owner"] = ""
    result = evaluate_checkpoint(point, graph, observation)
    missing = next(f for f in result["failures"] if f.get("field") == "owner")
    assert missing["gapLayer"] == "presentation_or_alignment"
    del point["snapshot"]["tasks"][0]["owner"]
    missing = next(f for f in evaluate_checkpoint(point, graph, observation)["failures"] if f.get("field") == "owner")
    assert missing["gapLayer"] == "undetermined_input_or_annotation"


def test_merging_two_distinct_tracks_loses_recall_and_pair_precision():
    point, graph, observation = sample()
    other = deepcopy(point["gold"]["workstreams"][0])
    other.update(id="other", recordRefs=[{"type": "task", "id": "b"}])
    point["gold"]["workstreams"].append(other)
    graph["nodes"][0]["data"]["recordRefs"].append({"type": "task", "id": "b"})
    metrics = score(point, graph, observation)
    assert_fraction(metrics, "track_recall", 1, 2)
    assert_fraction(metrics, "grouping_pair_precision", 0, 1)
    assert_fraction(metrics, "critical_fact_coverage", 4, 8)


def test_splitting_one_track_loses_precision_and_pair_recall():
    point, graph, observation = sample()
    point["gold"]["workstreams"][0]["recordRefs"].append({"type": "task", "id": "b"})
    node = deepcopy(graph["nodes"][0])
    node["id"] = "n2"
    node["data"]["recordRefs"] = [{"type": "task", "id": "b"}]
    graph["nodes"].append(node)
    observation["briefs"].append({"nodeId": "n2", "brief": deepcopy(observation["briefs"][0]["brief"])})
    metrics = score(point, graph, observation)
    assert_fraction(metrics, "track_precision", 1, 2)
    assert_fraction(metrics, "grouping_pair_recall", 0, 1)


def test_duplicate_memberships_are_penalized():
    point, graph, observation = sample()
    node = deepcopy(graph["nodes"][0])
    node["id"] = "n2"
    graph["nodes"].append(node)
    observation["briefs"].append({"nodeId": "n2", "brief": deepcopy(observation["briefs"][0]["brief"])})
    assert_fraction(score(point, graph, observation), "duplicate_membership_rate", 1, 2)


def test_hungarian_alignment_matches_exhaustive_maximum_not_greedy():
    rng = random.Random(431)
    refs = [{"type": "task", "id": str(i)} for i in range(6)]
    gold = [{"recordRefs": refs[i:i+2]} for i in (0, 2, 4)]
    for _ in range(40):
        predicted = [{"data": {"recordRefs": rng.sample(refs, rng.randint(1, 5))}} for _ in range(3)]
        weights = []
        for node in predicted:
            left = {r["id"] for r in node["data"]["recordRefs"]}
            weights.append([len(left & {r["id"] for r in g["recordRefs"]}) / len(left | {r["id"] for r in g["recordRefs"]}) for g in gold])
        best = max(sum(weights[i][j] for i, j in enumerate(order)) for order in permutations(range(3)))
        aligned = _align(predicted, gold)
        assert sum(weights[i][j] for i, j in aligned.items()) == pytest.approx(best)
        assert len(set(aligned.values())) == len(aligned)


def test_no_overlap_is_not_aligned_just_because_titles_look_similar():
    assert _align([{"label": "相同", "data": {"recordRefs": [{"type": "task", "id": "a"}]}}],
                  [{"title": "相同", "recordRefs": [{"type": "task", "id": "b"}]}]) == {}


def test_micro_averaging_sums_counts_not_percentages():
    first = {"metrics": {name: ratio(1, 1, name) for name in DEFINITIONS}}
    second = {"metrics": {name: ratio(0, 9, name) for name in DEFINITIONS}}
    result = aggregate_metrics([first, second])
    assert_fraction(result, "structured_fact_coverage", 1, 10)
    assert aggregate_metrics([])["structured_fact_coverage"]["value"] is None


def test_thresholds_fail_on_regression_and_do_not_pass_empty_denominator():
    metrics = score(*sample())
    checked = check_thresholds(metrics, {"structured_fact_coverage": {"target": 0.95}, "grouping_pair_precision": {"target": 1}})
    assert checked["status"] == "insufficient_data"
    assert checked["checks"][0]["status"] == "passed"
    metrics["unsupported_assertion_rate"] = ratio(1, 10, "unsupported_assertion_rate")
    assert check_thresholds(metrics, {"unsupported_assertion_rate": {"target": 0}})["status"] == "failed"


@pytest.mark.parametrize("config", [{"target": float("nan")}, {"target": float("inf")}, {"target": True}, {"target": -1}, {"target": 0.9, "minimumDenominator": 0}])
def test_invalid_thresholds_are_rejected(config):
    with pytest.raises(ValueError):
        check_thresholds(score(*sample()), {"structured_fact_coverage": config})


def test_descriptive_fallback_metric_cannot_be_rewarded_as_quality():
    with pytest.raises(ValueError):
        check_thresholds(score(*sample()), {"quote_fallback_rate": {"target": 1}})


def test_normalization_is_only_explicit_typography_not_semantic_grading():
    assert normalize("  ＨＣ\n Budget  ") == "hc budget"
    assert normalize("已批准") != normalize("未批准")


@pytest.mark.parametrize("mutation", ["duplicate_node", "duplicate_brief", "missing_brief"])
def test_ambiguous_observation_identity_is_rejected(mutation):
    point, graph, observation = sample()
    if mutation == "duplicate_node":
        graph["nodes"].append(deepcopy(graph["nodes"][0]))
    elif mutation == "duplicate_brief":
        observation["briefs"].append(deepcopy(observation["briefs"][0]))
    else:
        observation["briefs"] = []
    with pytest.raises(ValueError):
        evaluate_checkpoint(point, graph, observation)


def test_dangling_edge_is_measured_even_without_geometry():
    point, graph, observation = sample()
    graph["layoutEdges"] = [{"id": "e", "source": "n1", "target": "missing"}]
    assert_fraction(score(point, graph, observation), "dangling_edge_rate", 1, 1)
