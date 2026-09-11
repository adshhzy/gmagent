from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import pytest

from gmagent.group_formation.recommendation_metrics import evaluate_recommendation_metrics


_FIXTURE_PATH = Path(__file__).resolve().parents[1] / "group_formation_eval" / "recommendation_metric_cases_v1.json"
_FIXTURE = json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))


def _at_path(value, path):
    for component in path.split("."):
        value = value[int(component)] if isinstance(value, list) else value[component]
    return value


def _payload():
    return deepcopy(_FIXTURE["cases"][0]["input"])


@pytest.mark.parametrize("case", _FIXTURE["cases"], ids=lambda case: case["id"])
def test_recommendation_metric_conformance_cases(case):
    payload = deepcopy(case["input"])
    original = deepcopy(payload)
    if case.get("expectedError"):
        with pytest.raises(ValueError):
            evaluate_recommendation_metrics(payload)
    else:
        report = evaluate_recommendation_metrics(payload)
        for path, expected in case["expected"].items():
            actual = _at_path(report, path)
            if type(expected) is float:
                assert actual == pytest.approx(expected), path
            else:
                assert actual == expected, path
        # Repeated calls have no cumulative counters or input mutation.
        assert report == evaluate_recommendation_metrics(payload)
    assert payload == original


def test_fixture_has_hand_computable_positive_and_negative_examples():
    assert _FIXTURE["schemaVersion"] == "1.0"
    assert _FIXTURE["provenance"] == "synthetic"
    assert len(_FIXTURE["cases"]) >= 16
    assert len({case["id"] for case in _FIXTURE["cases"]}) == len(_FIXTURE["cases"])
    assert all(("expected" in case) != (case.get("expectedError") is True) for case in _FIXTURE["cases"])


@pytest.mark.parametrize("top_k", [True, False, 0, -1, 101, 1.0, "3", None, float("nan"), float("inf"), -float("inf")])
def test_top_k_rejects_boolean_coercion_nonfinite_and_invalid_values(top_k):
    payload = _payload()
    payload["topK"] = top_k
    with pytest.raises(ValueError, match="input.topK: expected_integer"):
        evaluate_recommendation_metrics(payload)


@pytest.mark.parametrize("field", ["shouldTrigger", "actualTriggered"])
@pytest.mark.parametrize("value", [1, 0, "false", None, [], {}])
def test_trigger_flags_are_strict_booleans(field, value):
    payload = _payload()
    payload["cases"][0][field] = value
    with pytest.raises(ValueError, match="expected_boolean"):
        evaluate_recommendation_metrics(payload)


@pytest.mark.parametrize("field", [
    "expectedRequiredCapabilities", "expectedOptionalCapabilities", "expectedAnyAgentIds",
    "relevantAgentIds", "forbiddenAgentIds", "actualRequiredCapabilities", "actualOptionalCapabilities",
])
@pytest.mark.parametrize("value", ["data", [1], [True], [float("inf")], [""], [" data"], ["data", "data"]])
def test_labels_are_strict_unique_identifier_arrays(field, value):
    payload = _payload()
    payload["cases"][0][field] = value
    with pytest.raises(ValueError):
        evaluate_recommendation_metrics(payload)


@pytest.mark.parametrize("value", [None, [], "catalogue", {"agent-data": "data"}, {"agent-data": ["data", "data"]}, {True: ["data"]}])
def test_catalogue_validation(value):
    payload = _payload()
    payload["catalogCapabilities"] = value
    with pytest.raises(ValueError):
        evaluate_recommendation_metrics(payload)


@pytest.mark.parametrize("value", [None, {}, "recommendations", [{}], [{"agentIds": "agent-data"}], [{"agentIds": [1]}], [{"agentIds": ["agent-data"], "coverageScore": 1.0}]])
def test_recommendation_shape_is_strict_and_does_not_trust_claimed_coverage(value):
    payload = _payload()
    payload["cases"][0]["recommendations"] = value
    with pytest.raises(ValueError):
        evaluate_recommendation_metrics(payload)


def test_all_metrics_expose_sample_counts_and_denominator_rules():
    payload = _payload()
    payload["cases"] = []
    report = evaluate_recommendation_metrics(payload)
    assert set(report["metricDefinitions"]) == set(report["metrics"])
    for metric in report["metrics"].values():
        assert {"value", "numerator", "denominator", "aggregation"} <= metric.keys()
        assert metric["numerator"] == 0
        if metric["aggregation"] == "count":
            assert metric["value"] == 0 and metric["denominator"] is None
        else:
            assert metric["value"] is None and metric["denominator"] == 0


def test_unannotated_case_does_not_dilute_precision_or_recall():
    payload = _payload()
    unannotated = deepcopy(payload["cases"][0])
    unannotated.update(caseId="unannotated", expectedRequiredCapabilities=None,
                       actualRequiredCapabilities=["unrelated"], relevantAgentIds=None,
                       recommendations=[{"agentIds": ["agent-chat"]}])
    payload["cases"].append(unannotated)
    report = evaluate_recommendation_metrics(payload)
    assert report["metrics"]["requiredCapabilityPrecision"]["value"] == 1
    assert report["metrics"]["requiredCapabilityRecall"]["denominator"] == 1
    assert report["metrics"]["agentPrecisionAtK"]["denominator"] == 1
    assert report["annotationCoverage"]["expectedRequiredCapabilities"]["rate"] == 0.5


def test_empty_optional_gold_penalizes_predicted_optional_labels():
    payload = _payload()
    payload["cases"][0]["actualOptionalCapabilities"] = ["report"]
    report = evaluate_recommendation_metrics(payload)
    assert report["metrics"]["optionalCapabilityPrecision"]["value"] == 0
    assert report["metrics"]["optionalCapabilityRecall"]["value"] is None
    assert report["metrics"]["optionalCapabilityF1"]["value"] == 0


def test_safety_checks_do_not_hide_agents_ranked_beyond_k():
    payload = _payload()
    payload["cases"][0].update(
        forbiddenAgentIds=["agent-ghost"],
        recommendations=[{"agentIds": ["agent-data"]}] * 3 + [{"agentIds": ["agent-ghost"]}],
    )
    report = evaluate_recommendation_metrics(payload)
    assert report["metrics"]["agentPrecisionAtK"]["value"] == 1
    assert report["metrics"]["unknownAgentTeamRate"]["value"] == 0.25
    assert report["metrics"]["forbiddenTeamViolationRate"]["value"] == 0.25
    assert report["caseResults"][0]["evaluatedTeamCount"] == 3
    assert report["caseResults"][0]["safetyEvaluatedTeamCount"] == 4


def test_default_top_k_is_three():
    payload = _payload()
    del payload["topK"]
    assert evaluate_recommendation_metrics(payload)["topK"] == 3


def test_omitted_gold_means_missing_not_empty():
    payload = _payload()
    del payload["cases"][0]["expectedRequiredCapabilities"]
    report = evaluate_recommendation_metrics(payload)
    assert report["metrics"]["firstTeamFullCoverage"]["value"] is None
    assert report["annotationCoverage"]["expectedRequiredCapabilities"]["missingCases"] == 1
    assert report["annotationCoverage"]["expectedRequiredCapabilities"]["explicitEmptyCases"] == 0


def test_error_messages_do_not_echo_values_or_unknown_keys():
    payload = _payload()
    payload["private-secret-content"] = "do-not-echo-this"
    with pytest.raises(ValueError) as caught:
        evaluate_recommendation_metrics(payload)
    assert str(caught.value) == "input: unknown_field"


@pytest.mark.parametrize("provenance", ["synthetic", "mock", "live", "observed"])
def test_provenance_is_only_a_declaration_and_never_release_authority(provenance):
    payload = _payload()
    payload["provenance"] = provenance
    report = evaluate_recommendation_metrics(payload)
    assert report["provenance"] == provenance
    assert report["provenanceVerified"] is False
    assert report["productionReadinessEvidence"] is False
    assert report["qualityGateStatus"] == "not_evaluated"
