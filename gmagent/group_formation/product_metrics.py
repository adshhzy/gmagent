"""Pure, offline product-outcome metrics over explicitly normalized events.

This is not an IM collector and cannot establish production readiness. Missing
observations stay missing; synthetic input is never promoted to observed data.
All validation errors are fixed codes, without source values or identifiers.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import math
import re
from typing import Any


class ProductMetricValidationError(ValueError):
    """Invalid normalized telemetry; the message contains only a safe code."""


_COMMON = {"eventId", "sessionId", "occurredAt", "type"}
_FIELDS = {
    "session_started": set(),
    "request_accepted": set(),
    "recommendation_presented": {"recommendationRevision"},
    "recommendation_selected": {"recommendationRevision", "rank"},
    "feedback_submitted": {"turnId", "feedbackKind"},
    "clarification_requested": {"turnId", "clarificationNecessary"},
    "creation_confirmed": set(),
    "group_created": set(),
    "creation_failed": set(),
    "invitation_progress": {"invitedCount", "expectedCount"},
    "task_outcome": {"taskSuccess"},
    "satisfaction_recorded": {"rating"},
    "cost_recorded": {"amount", "currency"},
    "session_abandoned": set(),
}
_SINGLE = {
    "session_started", "request_accepted", "creation_confirmed", "group_created",
    "creation_failed", "task_outcome", "satisfaction_recorded", "session_abandoned",
}


def _fail(code: str) -> None:
    raise ProductMetricValidationError(code)


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", value
    ):
        _fail("invalid_timestamp")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        _fail("invalid_timestamp")
    if result.tzinfo is None or result.utcoffset() is None:
        _fail("invalid_timestamp")
    try:
        return result.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        _fail("invalid_timestamp")


def _integer(value: Any, minimum: int, maximum: int = 10**9) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _identifier(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 200


def _validated(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], datetime]:
    required = {"schemaVersion", "provenance", "observedAt", "inactivityTimeoutSeconds", "events"}
    if type(payload) is not dict or set(payload) != required:
        _fail("invalid_payload_fields")
    if payload["schemaVersion"] != "1.0":
        _fail("unsupported_schema_version")
    if payload["provenance"] not in ("synthetic", "observed"):
        _fail("invalid_provenance")
    if not _integer(payload["inactivityTimeoutSeconds"], 1, 31_536_000):
        _fail("invalid_inactivity_timeout")
    observed = _timestamp(payload["observedAt"])
    if type(payload["events"]) is not list:
        _fail("invalid_events")
    unique: dict[str, dict[str, Any]] = {}
    events = []
    for raw in payload["events"]:
        if type(raw) is not dict or not isinstance(raw.get("type"), str):
            _fail("invalid_event")
        kind = raw["type"]
        if kind not in _FIELDS or set(raw) != _COMMON | _FIELDS[kind]:
            _fail("invalid_event_fields")
        if not _identifier(raw["eventId"]) or not _identifier(raw["sessionId"]):
            _fail("invalid_identifier")
        at = _timestamp(raw["occurredAt"])
        if at > observed:
            _fail("future_event")
        for field in ("recommendationRevision", "rank"):
            if field in raw and not _integer(raw[field], 1):
                _fail("invalid_positive_integer")
        if "turnId" in raw and not _identifier(raw["turnId"]):
            _fail("invalid_turn_identifier")
        if kind == "feedback_submitted" and raw["feedbackKind"] not in ("modifying", "readonly"):
            _fail("invalid_feedback_kind")
        if kind == "clarification_requested" and raw["clarificationNecessary"] is not None and type(raw["clarificationNecessary"]) is not bool:
            _fail("invalid_clarification_label")
        if kind == "invitation_progress":
            if not all(_integer(raw[key], 0) for key in ("invitedCount", "expectedCount")):
                _fail("invalid_invitation_count")
            if raw["invitedCount"] > raw["expectedCount"]:
                _fail("invalid_invitation_count")
        if kind == "task_outcome" and type(raw["taskSuccess"]) is not bool:
            _fail("invalid_task_outcome")
        if kind == "satisfaction_recorded" and not _integer(raw["rating"], 1, 5):
            _fail("invalid_rating")
        if kind == "cost_recorded":
            amount = raw["amount"]
            if type(amount) not in (int, float) or not 0 <= amount <= 10**12 or not math.isfinite(amount):
                _fail("invalid_cost_amount")
            if not isinstance(raw["currency"], str) or not re.fullmatch(r"[A-Z]{3}", raw["currency"]):
                _fail("invalid_currency")
        previous = unique.get(raw["eventId"])
        if previous is not None:
            if previous != raw:
                _fail("conflicting_event_id")
            continue
        unique[raw["eventId"]] = raw.copy()
        events.append({**raw, "_at": at})
    events.sort(key=lambda event: (event["_at"], event["type"], event["eventId"]))
    return events, observed


def _rate(numerator: int | float, denominator: int) -> dict[str, Any]:
    return {"value": round(numerator / denominator, 6) if denominator else None,
            "numerator": numerator, "denominator": denominator, "sampleCount": denominator}


def _distribution(values: list[float | int]) -> dict[str, Any]:
    ordered = sorted(values)
    return {"sampleCount": len(values), "p50": ordered[math.ceil(len(values) * .5) - 1] if values else None,
            "p95": ordered[math.ceil(len(values) * .95) - 1] if values else None}


def _validate_session(events: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        by_type[event["type"]].append(event)
    if len(by_type["session_started"]) != 1:
        _fail("missing_or_duplicate_session_start")
    for kind in _SINGLE:
        if len(by_type[kind]) > 1:
            _fail("duplicate_session_milestone")
    start = by_type["session_started"][0]["_at"]
    if any(event["_at"] < start for event in events):
        _fail("event_before_session_start")
    for kind in ("feedback_submitted", "clarification_requested"):
        turns = [event["turnId"] for event in by_type[kind]]
        if len(turns) != len(set(turns)):
            _fail("duplicate_logical_turn")
    cards = by_type["recommendation_presented"]
    revisions = [event["recommendationRevision"] for event in cards]
    if len(revisions) != len(set(revisions)) or revisions != sorted(revisions):
        _fail("invalid_recommendation_revision_order")
    card_times = {event["recommendationRevision"]: event["_at"] for event in cards}
    for event in by_type["recommendation_selected"]:
        if event["recommendationRevision"] not in card_times or event["_at"] < card_times[event["recommendationRevision"]]:
            _fail("selection_without_presented_recommendation")
    selected = by_type["recommendation_selected"]
    if len({event["_at"] for event in selected}) != len(selected):
        _fail("ambiguous_selection_order")
    confirmed = by_type["creation_confirmed"]
    created = by_type["group_created"]
    failed = by_type["creation_failed"]
    abandoned = by_type["session_abandoned"]
    if confirmed and created and created[0]["_at"] < confirmed[0]["_at"]:
        _fail("creation_before_confirmation")
    if confirmed and any(event["_at"] > confirmed[0]["_at"] for event in selected):
        _fail("selection_after_confirmation")
    modifications = [event for event in by_type["feedback_submitted"] if event["feedbackKind"] == "modifying"]
    if confirmed and any(event["_at"] > confirmed[0]["_at"] for event in modifications):
        _fail("modification_after_confirmation")
    if abandoned and (created or failed):
        _fail("conflicting_terminal_outcomes")
    if failed and created and failed[0]["_at"] >= created[0]["_at"]:
        _fail("failure_after_creation")
    terminal = created or abandoned
    if terminal:
        changing = cards + selected + modifications + by_type["clarification_requested"] + confirmed
        if any(event["_at"] > terminal[0]["_at"] for event in changing):
            _fail("interaction_after_terminal_outcome")
    for kind in ("invitation_progress", "task_outcome", "satisfaction_recorded"):
        if by_type[kind] and not created:
            _fail("outcome_without_group_creation")
        if created and any(event["_at"] < created[0]["_at"] for event in by_type[kind]):
            _fail("outcome_before_group_creation")
    invitations = by_type["invitation_progress"]
    if len({event["_at"] for event in invitations}) != len(invitations):
        _fail("ambiguous_invitation_order")
    if invitations and (len({event["expectedCount"] for event in invitations}) > 1 or
                        [event["invitedCount"] for event in invitations] != sorted(event["invitedCount"] for event in invitations)):
        _fail("inconsistent_invitation_progress")
    return by_type


def evaluate_product_metrics(payload: dict[str, Any]) -> dict[str, Any]:
    """Aggregate events without IO, source-text exposure, or inferred success.

    Rates and means carry exact numerator/denominator/sampleCount. Percentiles
    use nearest rank. Abandonment excludes right-censored ongoing sessions and
    pending backend creation; timeout starts at the last user interaction or
    recommendation/clarification presentation, only while awaiting user input.
    Costs are currency-specific cohorts, not FX-converted totals.
    """
    events, observed = _validated(payload)
    sessions: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        sessions[event["sessionId"]].append(event)
    counts: dict[str, int] = defaultdict(int)
    modifications: list[int] = []
    ratings: list[int] = []
    latency: dict[str, list[float]] = {"acceptance": [], "firstCard": [], "confirmationToCreation": []}
    costs: dict[str, dict[str, Any]] = defaultdict(lambda: {"amount": Decimal(0), "sessions": set(), "created": set()})
    for session_id, items in sessions.items():
        kinds = _validate_session(items)
        started = kinds["session_started"][0]
        cards, selected = kinds["recommendation_presented"], kinds["recommendation_selected"]
        created, confirmed = bool(kinds["group_created"]), bool(kinds["creation_confirmed"])
        counts["presented"] += bool(cards)
        counts["selected"] += bool(selected)
        if selected:
            counts["initial_adopted"] += selected[-1]["recommendationRevision"] == cards[0]["recommendationRevision"]
            counts["top_adopted"] += selected[-1]["rank"] == 1
        rounds = sum(event["feedbackKind"] == "modifying" for event in kinds["feedback_submitted"])
        modifications.append(rounds)
        clarifications = kinds["clarification_requested"]
        counts["clarifications"] += len(clarifications)
        counts["labelled_clarifications"] += sum(event["clarificationNecessary"] is not None for event in clarifications)
        counts["unnecessary_clarifications"] += sum(event["clarificationNecessary"] is False for event in clarifications)
        counts["created"] += created
        counts["confirmed"] += confirmed
        counts["confirmed_created"] += created and confirmed
        if created:
            counts["settled"] += 1
        elif kinds["session_abandoned"]:
            counts["explicit_abandoned"] += 1
            counts["settled"] += 1
        elif kinds["creation_failed"]:
            counts["failed"] += 1
            counts["settled"] += 1
        elif confirmed:
            counts["pending_creation"] += 1
        else:
            waiting = cards + clarifications
            interactions = waiting + kinds["feedback_submitted"] + selected
            last = max((event["_at"] for event in interactions), default=started["_at"])
            # A modifying turn newer than the last presentation is waiting for
            # the backend, not evidence of user abandonment.
            last_presentation = max((event["_at"] for event in waiting), default=None)
            modifying = [event["_at"] for event in kinds["feedback_submitted"] if event["feedbackKind"] == "modifying"]
            awaiting_user = last_presentation is not None and not any(at > last_presentation for at in modifying)
            if awaiting_user and (observed - last).total_seconds() >= payload["inactivityTimeoutSeconds"]:
                counts["timed_out"] += 1
                counts["settled"] += 1
            else:
                counts["ongoing"] += 1
        invitations = kinds["invitation_progress"]
        if invitations:
            counts["invitation_observed"] += 1
            counts["invitation_complete"] += invitations[-1]["invitedCount"] == invitations[-1]["expectedCount"]
        outcomes = kinds["task_outcome"]
        if outcomes:
            counts["task_observed"] += 1
            counts["task_success"] += outcomes[0]["taskSuccess"]
        if kinds["satisfaction_recorded"]:
            ratings.append(kinds["satisfaction_recorded"][0]["rating"])
        for name, first, second in (
            ("acceptance", [started], kinds["request_accepted"]),
            ("firstCard", [started], cards),
            ("confirmationToCreation", kinds["creation_confirmed"], kinds["group_created"]),
        ):
            if first and second:
                milliseconds = (second[0]["_at"] - first[0]["_at"]).total_seconds() * 1000
                if milliseconds < 0:
                    _fail("negative_latency")
                latency[name].append(round(milliseconds, 3))
        for event in kinds["cost_recorded"]:
            cohort = costs[event["currency"]]
            cohort["amount"] += Decimal(str(event["amount"]))
            cohort["sessions"].add(session_id)
            if created:
                cohort["created"].add(session_id)
    metrics = {
        "initialRecommendationAdoptionRate": _rate(counts["initial_adopted"], counts["presented"]),
        "topRecommendationAdoptionRate": _rate(counts["top_adopted"], counts["selected"]),
        "feedbackModificationRounds": {**_rate(sum(modifications), len(modifications)), **_distribution(modifications)},
        "unnecessaryClarificationRate": _rate(counts["unnecessary_clarifications"], counts["labelled_clarifications"]),
        "clarificationLabelCoverage": _rate(counts["labelled_clarifications"], counts["clarifications"]),
        "abandonmentRate": _rate(counts["explicit_abandoned"] + counts["timed_out"], counts["settled"]),
        "confirmationToCreationRate": _rate(counts["confirmed_created"], counts["confirmed"]),
        "invitationCompletionRate": _rate(counts["invitation_complete"], counts["invitation_observed"]),
        "invitationObservationCoverage": _rate(counts["invitation_observed"], counts["created"]),
        "taskSuccessRate": _rate(counts["task_success"], counts["task_observed"]),
        "taskOutcomeCoverage": _rate(counts["task_observed"], counts["created"]),
        "satisfactionAverage": _rate(sum(ratings), len(ratings)),
        "satisfactionObservationCoverage": _rate(len(ratings), counts["created"]),
        "latenciesMs": {name: _distribution(values) for name, values in latency.items()},
        "costsByCurrency": {
            currency: {"totalAmount": float(cohort["amount"]), "sessionCount": len(cohort["sessions"]),
                       "successfulCreationCount": len(cohort["created"]),
                       "costPerSuccessfulCreation": _rate(float(cohort["amount"]), len(cohort["created"]))}
            for currency, cohort in sorted(costs.items())
        },
    }
    return {
        "schemaVersion": "1.0", "provenance": payload["provenance"],
        "evaluationScope": "offline_product_metrics", "productionReadinessEvidence": False,
        "observationWindow": {"observedAt": observed.isoformat().replace("+00:00", "Z"),
                              "inactivityTimeoutSeconds": payload["inactivityTimeoutSeconds"]},
        "metrics": metrics,
        "dataQuality": {
            "inputEventCount": len(payload["events"]), "uniqueEventCount": len(events),
            "deduplicatedEventCount": len(payload["events"]) - len(events), "sessionCount": len(sessions),
            "ongoingSessionCount": counts["ongoing"], "pendingCreationSessionCount": counts["pending_creation"],
            "timedOutSessionCount": counts["timed_out"], "explicitAbandonmentSessionCount": counts["explicit_abandoned"],
            "createdSessionCount": counts["created"], "failedSessionCount": counts["failed"],
            "settledSessionCount": counts["settled"],
        },
    }
