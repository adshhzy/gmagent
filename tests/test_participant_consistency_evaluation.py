"""Comparison evidence cannot hide losses in an improved aggregate score."""
from copy import deepcopy

from scripts.compare_participant_evaluations import compare, verify_sources
from scripts.build_participant_consistency_dataset import build


def report(passes):
    return {"mode":"replay", "providerMode":"offline", "summary":{"passedTurns":sum(passes)},
        "experiment":{"sourceUnchangedAtEnd":True}, "turns":[
            dict(scenarioId="s", repeat=1, turn=i+1, text=f"synthetic {i}", passed=p)
            for i, p in enumerate(passes)]}


def test_improved_total_still_exposes_loss():
    result = compare(report([True, False, False]), report([False, True, True]))
    assert result["comparable"] and result["gainedTurns"] == 2 and result["lostTurns"] == 1
    assert not result["noObservedPassToFail"] and result["passToFail"][0]["turn"] == 1


def test_changed_configuration_or_gold_is_not_comparable():
    old, new = report([True]), report([True])
    new["configuration"] = {"maxOutputTokens":1024}
    new["turns"][0]["expected"] = {"action":"ignore"}
    result = compare(old, new)
    assert not result["comparable"] and len(result["comparisonProblems"]) == 2


def test_contaminated_loss_remains_a_loss():
    old, new = report([True]), report([False])
    new["turns"][0]["upstreamContaminated"] = True
    result = compare(old, new)
    assert result["lostTurns"] == 1 and result["passToFail"][0]["afterUpstreamContaminated"]


def test_duplicate_missing_or_mutating_source_is_not_comparable():
    old, new = report([True]), report([True])
    new["turns"].append(deepcopy(new["turns"][0]))
    new["experiment"]["sourceUnchangedAtEnd"] = False
    result = compare(old, new)
    assert set(result["comparisonProblems"]) == {"duplicate_rows", "after.sourceUnchangedAtEnd"}


def test_authored_corpus_records_annotation_correction_and_actual_reactions():
    dataset = build()
    assert dataset["annotationCorrections"] and dataset["evaluationRole"] == "development_regression_not_blind"
    assert len(dataset["scenarios"]) == 40
    assert sum(len(s["turns"]) for s in dataset["scenarios"]) == 200
    assert all(t["expectedReaction"] and t["stateExpected"] for s in dataset["scenarios"] for t in s["turns"])


def test_missing_changed_or_outside_sources_are_not_verified(tmp_path):
    result = verify_sources({"experiment":{"sourceSha256":{"absent.py":"unknown", "../outside.py":"unknown"}}}, tmp_path)
    assert not result["matches"] and result["files"] == 2
    assert {p["reason"] for p in result["problems"]} == {"missing_or_changed", "outside_workspace"}
