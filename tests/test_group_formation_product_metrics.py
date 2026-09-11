from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from gmagent.group_formation.product_metrics import (
    ProductMetricValidationError,
    evaluate_product_metrics,
)


_FIXTURE = Path(__file__).resolve().parents[1] / "group_formation_eval/product_metric_cases_v1.json"
_DATASET = json.loads(_FIXTURE.read_text(encoding="utf-8"))


def event(kind, seconds=0, session="s", **fields):
    moment = datetime(2026, 9, 8, tzinfo=timezone.utc) + timedelta(seconds=seconds)
    return {"eventId": f"{session}-{kind}-{seconds}", "sessionId": session,
            "type": kind, "occurredAt": moment.isoformat(), **fields}


def payload(events=(), **updates):
    return {"schemaVersion": "1.0", "provenance": "synthetic",
            "observedAt": "2026-09-08T01:00:00Z", "inactivityTimeoutSeconds": 300,
            "events": list(events), **updates}


def dotted(data, path):
    for segment in path.split("."):
        data = data[int(segment)] if isinstance(data, list) else data[segment]
    return data


@pytest.mark.parametrize("case", _DATASET["cases"], ids=lambda case: case["id"])
def test_frozen_synthetic_product_metric_cases(case):
    assert _DATASET["provenance"] == "synthetic"
    assert ("expected" in case) != ("expectedError" in case)
    original = deepcopy(case["input"])
    if case.get("expectedError"):
        with pytest.raises(ProductMetricValidationError):
            evaluate_product_metrics(case["input"])
    else:
        result = evaluate_product_metrics(case["input"])
        assert result["provenance"] == "synthetic"
        assert result["productionReadinessEvidence"] is False
        for path, value in case["expected"].items():
            assert dotted(result, path) == value, path
    assert case["input"] == original


def test_aggregate_arithmetic_and_nearest_rank_percentiles():
    events = []
    for index in range(1, 21):
        session = f"cohort-{index}"
        events.extend([
            event("session_started", 0, session),
            event("request_accepted", index / 100, session),
            event("recommendation_presented", index, session, recommendationRevision=1),
        ])
        if index <= 10:
            events.extend([
                event("recommendation_selected", 30, session, recommendationRevision=1, rank=1 if index <= 8 else 2),
                event("creation_confirmed", 31, session),
                event("group_created", 32, session),
                event("feedback_submitted", 29, session, turnId="feedback-one", feedbackKind="modifying"),
            ])
        if index <= 5:
            events.append(event("satisfaction_recorded", 33, session, rating=index))
    result = evaluate_product_metrics(payload(events))
    metrics = result["metrics"]
    assert metrics["initialRecommendationAdoptionRate"] == {"value": .5, "numerator": 10, "denominator": 20, "sampleCount": 20}
    assert metrics["topRecommendationAdoptionRate"] == {"value": .8, "numerator": 8, "denominator": 10, "sampleCount": 10}
    assert metrics["feedbackModificationRounds"] == {"value": .5, "numerator": 10, "denominator": 20, "sampleCount": 20, "p50": 0, "p95": 1}
    assert metrics["latenciesMs"]["firstCard"] == {"sampleCount": 20, "p50": 10000, "p95": 19000}
    assert metrics["latenciesMs"]["acceptance"] == {"sampleCount": 20, "p50": 100, "p95": 190}
    assert metrics["satisfactionAverage"] == {"value": 3, "numerator": 15, "denominator": 5, "sampleCount": 5}
    assert metrics["abandonmentRate"] == {"value": .5, "numerator": 10, "denominator": 20, "sampleCount": 20}


@pytest.mark.parametrize("updates", [
    {"schemaVersion": "2.0"}, {"provenance": "live"}, {"inactivityTimeoutSeconds": True},
    {"inactivityTimeoutSeconds": 0}, {"inactivityTimeoutSeconds": 1.5}, {"events": {}},
    {"observedAt": "2026-09-08T00:00:00"}, {"observedAt": "not-a-date"},
    {"observedAt": "0001-01-01T00:00:00+23:59"},
    {"unexpectedSecretField": "private"},
])
def test_invalid_payload_rejected_without_echo(updates):
    data = payload()
    data.update(updates)
    with pytest.raises(ProductMetricValidationError) as caught:
        evaluate_product_metrics(data)
    assert "private" not in str(caught.value)
    assert "2026" not in str(caught.value)


@pytest.mark.parametrize("kind,fields", [
    ("recommendation_presented", {"recommendationRevision": True}),
    ("recommendation_presented", {"recommendationRevision": "1"}),
    ("recommendation_selected", {"recommendationRevision": 1, "rank": 0}),
    ("feedback_submitted", {"turnId": "t", "feedbackKind": "freeform text"}),
    ("clarification_requested", {"turnId": "t", "clarificationNecessary": 1}),
    ("clarification_requested", {"turnId": "t"}),
    ("invitation_progress", {"invitedCount": 2, "expectedCount": 1}),
    ("invitation_progress", {"invitedCount": True, "expectedCount": 1}),
    ("task_outcome", {"taskSuccess": "true"}),
    ("satisfaction_recorded", {"rating": 0}),
    ("satisfaction_recorded", {"rating": 6}),
    ("satisfaction_recorded", {"rating": True}),
    ("cost_recorded", {"amount": -1, "currency": "CNY"}),
    ("cost_recorded", {"amount": float("inf"), "currency": "CNY"}),
    ("cost_recorded", {"amount": float("nan"), "currency": "CNY"}),
    ("cost_recorded", {"amount": 10**1000, "currency": "CNY"}),
    ("cost_recorded", {"amount": "1", "currency": "CNY"}),
    ("cost_recorded", {"amount": True, "currency": "CNY"}),
    ("cost_recorded", {"amount": 1, "currency": "cny"}),
    ("cost_recorded", {"amount": 1, "currency": "private currency"}),
    ("unknown_event", {}),
])
def test_strict_event_types(kind, fields):
    with pytest.raises(ProductMetricValidationError):
        evaluate_product_metrics(payload([event("session_started"), event(kind, 1, **fields)]))


@pytest.mark.parametrize("events,code", [
    ([event("request_accepted", 1)], "missing_or_duplicate_session_start"),
    ([event("session_started"), event("session_started", 1)], "missing_or_duplicate_session_start"),
    ([event("session_started", 2), event("request_accepted", 1)], "event_before_session_start"),
    ([event("session_started"), event("group_created", 1), event("creation_confirmed", 2)], "creation_before_confirmation"),
    ([event("session_started"), event("group_created", 1), event("session_abandoned", 2)], "conflicting_terminal_outcomes"),
    ([event("session_started"), event("group_created", 1), event("creation_failed", 2)], "failure_after_creation"),
    ([event("session_started"), event("creation_confirmed", 1), event("feedback_submitted", 2, turnId="t", feedbackKind="modifying")], "modification_after_confirmation"),
    ([event("session_started"), event("session_abandoned", 1), event("recommendation_presented", 2, recommendationRevision=1)], "interaction_after_terminal_outcome"),
    ([event("session_started"), event("task_outcome", 1, taskSuccess=True)], "outcome_without_group_creation"),
    ([event("session_started"), event("task_outcome", 1, taskSuccess=True), event("group_created", 2)], "outcome_before_group_creation"),
    ([event("session_started"), event("feedback_submitted", 1, turnId="same", feedbackKind="readonly"), event("feedback_submitted", 2, turnId="same", feedbackKind="readonly")], "duplicate_logical_turn"),
    ([event("session_started"), event("recommendation_presented", 1, recommendationRevision=2), event("recommendation_presented", 2, recommendationRevision=1)], "invalid_recommendation_revision_order"),
    ([event("session_started"), event("group_created", 1), event("invitation_progress", 2, invitedCount=2, expectedCount=3), event("invitation_progress", 3, invitedCount=1, expectedCount=3)], "inconsistent_invitation_progress"),
])
def test_inconsistent_lifecycle_rejected(events, code):
    with pytest.raises(ProductMetricValidationError, match=f"^{code}$"):
        evaluate_product_metrics(payload(events))


def test_output_excludes_identifiers_and_observed_never_means_release_ready():
    session = "sensitive-session-identity"
    data = payload([event("session_started", session=session), event("clarification_requested", 1, session=session, turnId="sensitive-turn", clarificationNecessary=None)], provenance="observed")
    report = evaluate_product_metrics(data)
    encoded = json.dumps(report)
    assert "sensitive-session" not in encoded
    assert "sensitive-turn" not in encoded
    assert "eventId" not in encoded
    assert report["provenance"] == "observed"
    assert report["productionReadinessEvidence"] is False


def test_costs_decimal_addition_and_successful_currency_cohort():
    result = evaluate_product_metrics(payload([
        event("session_started"), event("group_created", 1),
        event("cost_recorded", 2, amount=.1, currency="CNY"),
        event("cost_recorded", 3, amount=.2, currency="CNY"),
        event("session_started", session="uncosted-created"),
        event("group_created", 1, session="uncosted-created"),
    ]))
    cost = result["metrics"]["costsByCurrency"]["CNY"]
    assert cost["totalAmount"] == .3
    assert cost["successfulCreationCount"] == 1
    assert cost["costPerSuccessfulCreation"] == {"value": .3, "numerator": .3, "denominator": 1, "sampleCount": 1}


def test_failed_attempt_then_real_creation_is_not_false_failure():
    result = evaluate_product_metrics(payload([
        event("session_started"), event("creation_confirmed", 1),
        event("creation_failed", 2), event("group_created", 3),
    ]))
    assert result["dataQuality"]["failedSessionCount"] == 0
    assert result["dataQuality"]["createdSessionCount"] == 1
    assert result["metrics"]["confirmationToCreationRate"]["value"] == 1


def test_latest_selection_defines_adoption_without_double_counting():
    result = evaluate_product_metrics(payload([
        event("session_started"), event("recommendation_presented", 1, recommendationRevision=1),
        event("recommendation_selected", 2, recommendationRevision=1, rank=1),
        event("recommendation_presented", 3, recommendationRevision=2),
        event("recommendation_selected", 4, recommendationRevision=2, rank=2),
    ]))
    assert result["metrics"]["initialRecommendationAdoptionRate"]["numerator"] == 0
    assert result["metrics"]["topRecommendationAdoptionRate"]["denominator"] == 1


def test_timezone_equivalence_and_source_payload_not_mutated():
    data = payload([event("session_started"), event("request_accepted", 1)])
    data["events"][0]["occurredAt"] = "2026-09-08T08:00:00+08:00"
    original = deepcopy(data)
    assert evaluate_product_metrics(data)["metrics"]["latenciesMs"]["acceptance"]["p50"] == 1000
    assert data == original


def test_observation_window_exposes_cutoff_and_timeout_without_event_timestamps():
    result = evaluate_product_metrics(payload(observedAt="2026-09-08T08:00:00+08:00", inactivityTimeoutSeconds=60))
    assert result["observationWindow"] == {"observedAt": "2026-09-08T00:00:00Z", "inactivityTimeoutSeconds": 60}
