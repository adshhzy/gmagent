"""Adversarial provenance, gold-consistency and imported-geometry checks."""
from copy import deepcopy

import pytest

from gmagent.visualization.evaluation.dataset import DatasetError, validate_dataset
from gmagent.visualization.evaluation.metrics import evaluate_checkpoint


def fixture():
    message = {"id": "m1", "text": "报价还没回，先别付定金。"}
    gold = {
        "id": "budget", "recordRefs": [{"type": "task", "id": "task-a"}],
        "evidenceIds": ["m1"], "progress": "blocked", "execution": "completed",
        "owner": None, "deadline": None,
        "blocker": {"active": True, "reasonValues": ["报价还没回"], "evidenceIds": ["m1"]},
        "attention": {"allowedKinds": ["blocker"], "requiredAny": ["报价还没回"]},
        "facts": [
            {"id": "progress", "field": "progress", "values": ["blocked"], "evidenceIds": ["m1"], "critical": True},
            {"id": "execution", "field": "execution", "values": ["completed"], "evidenceIds": [], "critical": False},
            {"id": "reason", "field": "blocking_reason", "values": ["报价还没回"], "evidenceIds": ["m1"], "critical": True},
        ],
    }
    checkpoint = {
        "id": "checkpoint", "asOfMessageId": "m1",
        "snapshot": {"group": {"groupKey": "group-a"}, "messages": [deepcopy(message)], "tasks": [{"id": "task-a"}]},
        "gold": {"claimCoverage": "closed_world", "workstreams": [gold]},
    }
    dataset = {
        "schemaVersion": "1.0", "datasetId": "integrity-unit",
        "provenance": {"kind": "synthetic", "annotationStatus": "draft"},
        "cases": [{"id": "case", "title": "报价核对", "checkpoints": [checkpoint]}],
    }
    node = {"id": "n1", "kind": "workstream", "data": {
        "recordRefs": deepcopy(gold["recordRefs"]), "progressStatus": {"value": "blocked"},
        "executionStatus": {"value": "completed"}, "blockingReason": "报价还没回", "evidence": [deepcopy(message)],
    }}
    graph = {"nodes": [node, {"id": "n2", "kind": "workstream", "data": {}},
                       {"id": "e1", "kind": "message", "data": deepcopy(message)}],
             "layoutEdges": [], "relationEdges": [{"id": "evidence-link", "source": "e1", "target": "n1"}]}
    observation = {
        "briefs": [{"nodeId": "n1", "brief": {"attention": {"kind": "blocker", "text": "报价还没回"}}},
                   {"nodeId": "n2", "brief": {}}],
        "geometry": {"workstreamCount": 2, "cardPairCount": 1, "evidenceCount": 1,
                     "cardOverlapPairs": [], "evidenceRingViolations": [], "danglingEdges": []},
    }
    return dataset, checkpoint, graph, observation


def test_valid_gold_alias_normalization_and_geometry_are_accepted_without_mutation():
    dataset, checkpoint, graph, observation = fixture()
    gold = checkpoint["gold"]["workstreams"][0]
    gold["facts"][0]["values"] = [" BLOCKED "]
    gold["blocker"]["reasonValues"].append("对方尚未报价")
    gold["facts"][2]["values"].append("对方尚未报价")
    before = deepcopy((dataset, graph, observation))
    validate_dataset(dataset)
    result = evaluate_checkpoint(checkpoint, graph, observation)
    assert result["metrics"]["evidence_text_integrity"]["value"] == 1
    assert result["metrics"]["card_overlap_rate"]["denominator"] == 1
    assert (dataset, graph, observation) == before


@pytest.mark.parametrize("field,scalar,fact_value", [
    ("progress", "blocked", "completed"),
    ("execution", "completed", "running"),
    ("execution", None, "unknown"),
])
def test_contradictory_or_unannotated_enum_fact_is_rejected(field, scalar, fact_value):
    dataset, checkpoint, _, _ = fixture()
    gold = checkpoint["gold"]["workstreams"][0]
    gold[field] = scalar
    next(fact for fact in gold["facts"] if fact["field"] == field)["values"] = [fact_value]
    with pytest.raises(DatasetError, match="fact must agree with the scalar gold enum"):
        validate_dataset(dataset)


@pytest.mark.parametrize("mutation", ["inactive", "unknown_alias"])
def test_current_blocker_reason_cannot_be_inactive_or_outside_annotated_aliases(mutation):
    dataset, checkpoint, _, _ = fixture()
    gold = checkpoint["gold"]["workstreams"][0]
    if mutation == "inactive":
        gold["progress"] = "running"
        gold["facts"][0]["values"] = ["running"]
        gold["blocker"].update(active=False, reasonValues=[])
    else:
        gold["facts"][2]["values"] = ["未曾标注的另一原因"]
    with pytest.raises(DatasetError, match="blocking_reason"):
        validate_dataset(dataset)


def test_invalid_execution_enum_is_rejected_even_without_an_execution_fact():
    dataset, checkpoint, _, _ = fixture()
    gold = checkpoint["gold"]["workstreams"][0]
    gold["execution"] = "definitely_done_probably"
    gold["facts"] = [fact for fact in gold["facts"] if fact["field"] != "execution"]
    with pytest.raises(DatasetError, match="invalid execution enum"):
        validate_dataset(dataset)


@pytest.mark.parametrize("field,value", [
    ("workstreamCount", -2), ("evidenceCount", True), ("cardPairCount", 1000000),
])
def test_geometry_cannot_supply_negative_boolean_or_inflated_denominators(field, value):
    _, checkpoint, graph, observation = fixture()
    observation["geometry"][field] = value
    with pytest.raises(ValueError, match="must equal graph-derived count"):
        evaluate_checkpoint(checkpoint, graph, observation)


@pytest.mark.parametrize("pairs", [
    [["n1", "n2"], ["n2", "n1"]], [["n1", "n1"]], [["n1", "missing"]],
])
def test_geometry_cannot_repeat_overlap_pairs_or_name_invalid_cards(pairs):
    _, checkpoint, graph, observation = fixture()
    observation["geometry"]["cardOverlapPairs"] = pairs
    with pytest.raises(ValueError, match="overlap pairs"):
        evaluate_checkpoint(checkpoint, graph, observation)


@pytest.mark.parametrize("ids", [["e1", "e1"], ["n1"]])
def test_geometry_evidence_violations_require_unique_message_node_ids(ids):
    _, checkpoint, graph, observation = fixture()
    observation["geometry"]["evidenceRingViolations"] = ids
    with pytest.raises(ValueError, match="evidenceRingViolations"):
        evaluate_checkpoint(checkpoint, graph, observation)


def test_geometry_cannot_hide_a_dangling_graph_edge():
    _, checkpoint, graph, observation = fixture()
    graph["relationEdges"][0]["target"] = "missing"
    with pytest.raises(ValueError, match="danglingEdges"):
        evaluate_checkpoint(checkpoint, graph, observation)
    observation["geometry"]["danglingEdges"] = ["evidence-link"]
    assert evaluate_checkpoint(checkpoint, graph, observation)["metrics"]["dangling_edge_rate"]["value"] == 1


@pytest.mark.parametrize("source,displayed", [
    ("第一行\n第二行", "第一行 第二行"), ("API", "api"), ("A Ｂ", "A B"),
])
def test_evidence_text_integrity_does_not_normalize_whitespace_case_or_unicode(source, displayed):
    _, checkpoint, graph, observation = fixture()
    checkpoint["snapshot"]["messages"][0]["text"] = source
    graph["nodes"][0]["data"]["evidence"][0]["text"] = displayed
    result = evaluate_checkpoint(checkpoint, graph, observation)
    assert result["metrics"]["evidence_text_integrity"]["value"] == 0
    assert result["metrics"]["evidence_assignment_precision"]["value"] == 1
    assert result["metrics"]["unavailable_evidence_rate"]["value"] == 0
    assert {"type": "evidence_text_mismatch", "nodeId": "n1", "evidenceId": "m1"} in result["failures"]


def test_unavailable_source_is_not_counted_as_an_intact_or_mismatched_active_quote():
    _, checkpoint, graph, observation = fixture()
    checkpoint["snapshot"]["messages"][0]["metadata"] = {"lifecycleStatus": "withdrawn"}
    result = evaluate_checkpoint(checkpoint, graph, observation)
    assert result["metrics"]["unavailable_evidence_rate"]["value"] == 1
    metric = result["metrics"]["evidence_text_integrity"]
    assert metric["denominator"] == 0
    assert metric["value"] is None
    assert metric["status"] == "not_applicable"
