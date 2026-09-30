"""Synthetic arithmetic fixtures, NOT evidence of a real user study or benchmark."""

from __future__ import annotations

from copy import deepcopy

import pytest

from gmagent.visualization.evaluation.study import evaluate_performance, evaluate_study


def _study(**overrides):
    return {
        "participantId": "synthetic-p1", "caseId": "synthetic-case1", "questionId": "q1",
        "condition": "chat", "correct": True, "durationMs": 100,
        **overrides,
    }


def _performance(**overrides):
    return {
        "runId": "synthetic-run1", "scenarioId": "synthetic-small",
        "operation": "load", "success": True, "durationMs": 100,
        "nodeCount": 30, "environment": "synthetic-browser",
        **overrides,
    }


@pytest.mark.parametrize("records", [None, []])
def test_no_observations_are_no_data_not_perfect_scores(records):
    study = evaluate_study(records)
    assert study["status"] == "no_data"
    assert study["participants"] == 0
    for condition in study["conditions"].values():
        assert condition["accuracy"] == {"value": None, "numerator": 0, "denominator": 0}
        assert condition["durationMs"] == {"count": 0, "median": None, "p95": None}
        assert condition["evidenceSuccess"]["value"] is None
    assert all(comparison["timePairs"] == 0 for comparison in study["comparisons"])
    performance = evaluate_performance(records)
    assert performance["status"] == "no_data"
    assert performance["groups"] == []


def test_incomplete_answers_are_not_counted_correct_and_latency_denominators_are_explicit():
    rows = [
        _study(questionId="q1", durationMs=100, evidenceFound=True, evidenceDurationMs=50),
        _study(questionId="q2", durationMs=200, correct=False, evidenceFound=False),
        _study(questionId="q3", durationMs=300, completed=False, correct=True),
        _study(questionId="q4", durationMs=400),
    ]
    result = evaluate_study(rows)["conditions"]["chat"]
    assert result["attempts"] == 4
    assert result["completed"] == 3
    assert result["correct"] == 2
    assert result["accuracy"] == {"value": 0.5, "numerator": 2, "denominator": 4}
    assert result["durationMs"]["median"] == 250
    assert result["durationMs"]["p95"] == pytest.approx(385)
    assert result["successfulDurationMs"] == {"count": 2, "median": 250, "p95": 385}
    assert result["evidenceSuccess"] == {"value": 0.5, "numerator": 1, "denominator": 2}
    assert result["evidenceUnreported"] == 2
    assert result["successfulEvidenceDurationMs"] == {"count": 1, "median": 50, "p95": 50}


def test_pairing_uses_exact_person_case_question_and_only_successful_complete_timing():
    rows = [
        _study(questionId="q1", durationMs=100),
        _study(questionId="q1", condition="orbit", durationMs=60),
        _study(questionId="q2", durationMs=200),
        _study(questionId="q2", condition="orbit", durationMs=300),
        _study(questionId="q3", durationMs=100, correct=False),
        _study(questionId="q3", condition="orbit", durationMs=20),
        _study(questionId="q4", durationMs=100),
        _study(questionId="q4", condition="orbit", durationMs=20, completed=False),
        _study(questionId="q5", durationMs=0),
        _study(questionId="q5", condition="orbit", durationMs=20),
        _study(questionId="q6"),
        _study(questionId="q6", condition="orbit", participantId="synthetic-p2"),
        _study(questionId="q7"),
        _study(questionId="q7", condition="orbit", caseId="synthetic-case2"),
        _study(questionId="q8", condition="list", durationMs=20),
    ]
    report = evaluate_study(rows)
    result = report["comparisons"][1]
    assert result["matchedPairs"] == 5
    assert result["eligiblePairs"] == 3
    assert result["timePairs"] == 2
    assert result["unmatchedBaseline"] == 2
    assert result["unmatchedCondition"] == 2
    assert result["exclusions"] == {"incomplete": 1, "incorrect": 1, "zeroBaselineDuration": 1}
    assert result["savingsRatio"]["median"] == pytest.approx(-0.05)
    assert result["savingsMs"]["median"] == -30
    assert result["pairs"][0]["baselineDurationMs"] == 100
    assert result["pairs"][0]["conditionDurationMs"] == 60
    assert result["pairs"][0]["savingsRatio"] == 0.4
    assert result["pairs"][4]["savingsRatio"] is None
    assert report["comparisons"][0]["status"] == "no_data"
    assert any("practice" in note for note in report["limitations"])


def test_zero_baseline_and_incorrect_only_pairs_cannot_produce_time_savings():
    result = evaluate_study([
        _study(durationMs=0), _study(condition="list", durationMs=0),
    ])["comparisons"][0]
    assert result["status"] == "ok"
    assert result["timingStatus"] == "no_data"
    assert result["savingsRatio"] == {"count": 0, "median": None, "p95": None}
    assert result["eligiblePairs"] == 1


def test_extreme_duration_ratio_does_not_emit_nonfinite_json_numbers():
    with pytest.raises(ValueError, match=r"records.durationMs.*finite numeric range"):
        evaluate_study([
            _study(durationMs=5e-324), _study(condition="orbit", durationMs=1e308),
        ])


def test_optional_question_registry_checks_membership_not_answers():
    result = evaluate_study([_study()], questions={"q1": {"expectedAnswer": "ignored"}})
    assert result["conditions"]["chat"]["correct"] == 1
    with pytest.raises(ValueError, match=r"records\[0\].questionId"):
        evaluate_study([_study()], questions={"q2": {}})
    with pytest.raises(ValueError, match="questions"):
        evaluate_study([], questions={"": {}})


def test_duplicate_attempts_are_rejected_instead_of_inflating_accuracy():
    with pytest.raises(ValueError, match=r"records\[1\].*duplicate"):
        evaluate_study([_study(), _study(durationMs=200)])


@pytest.mark.parametrize("field,value", [
    ("participantId", ""), ("caseId", " "), ("questionId", 1),
    ("condition", "ring"), ("correct", 1), ("correct", "true"),
    ("completed", 0), ("evidenceFound", None), ("durationMs", True),
    ("durationMs", -1), ("durationMs", float("nan")), ("durationMs", float("inf")),
    ("durationMs", "100"), ("durationMs", 10 ** 1000),
    ("evidenceDurationMs", False), ("evidenceDurationMs", float("inf")),
])
def test_study_validation_is_strict_and_identifies_the_field(field, value):
    with pytest.raises(ValueError, match=rf"records\[0\].{field}"):
        evaluate_study([_study(**{field: value})])


def test_evidence_timing_without_outcome_does_not_become_evidence_success():
    result = evaluate_study([_study(evidenceDurationMs=10)])["conditions"]["chat"]
    assert result["evidenceSuccess"]["value"] is None
    assert result["successfulEvidenceDurationMs"]["count"] == 0


def test_performance_keeps_scenario_environment_size_and_operation_separate():
    rows = [
        _performance(runId="a", durationMs=100),
        _performance(runId="b", durationMs=200),
        _performance(runId="c", durationMs=5000, success=False),
        _performance(runId="d", nodeCount=31),
        _performance(runId="e", environment="synthetic-phone"),
        _performance(runId="f", scenarioId="synthetic-large"),
        _performance(runId="g", operation="focus"),
    ]
    result = evaluate_performance(rows)
    assert result["attempts"] == 7
    assert len(result["groups"]) == 5
    group = next(group for group in result["groups"] if group["attempts"] == 3)
    assert group["successful"] == 2
    assert group["failed"] == 1
    assert group["successRate"] == {"value": 2 / 3, "numerator": 2, "denominator": 3}
    assert group["successfulDurationMs"] == {"count": 2, "p50": 150, "p95": 195}
    assert group["observations"][2]["durationMs"] == 5000


def test_failed_performance_has_zero_success_but_null_latency():
    group = evaluate_performance([_performance(success=False)])["groups"][0]
    assert group["successRate"] == {"value": 0, "numerator": 0, "denominator": 1}
    assert group["latencyStatus"] == "no_data"
    assert group["successfulDurationMs"] == {"count": 0, "p50": None, "p95": None}


@pytest.mark.parametrize("field,value", [
    ("runId", ""), ("scenarioId", None), ("environment", " "),
    ("operation", "render"), ("success", 1), ("durationMs", False),
    ("durationMs", -1), ("durationMs", float("nan")),
    ("nodeCount", True), ("nodeCount", 3.5), ("nodeCount", -1),
])
def test_performance_validation_has_field_context(field, value):
    with pytest.raises(ValueError, match=rf"records\[0\].{field}"):
        evaluate_performance([_performance(**{field: value})])


@pytest.mark.parametrize("calculator", [evaluate_study, evaluate_performance])
def test_calculators_reject_non_object_rows_and_do_not_mutate_inputs(calculator):
    with pytest.raises(ValueError, match=r"records\[0\]"):
        calculator([None])
    with pytest.raises(ValueError, match="records"):
        calculator({})
    rows = [_study()] if calculator is evaluate_study else [_performance()]
    original = deepcopy(rows)
    calculator(rows)
    assert rows == original
