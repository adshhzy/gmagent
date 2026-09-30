"""Offline calculators for *observed* reading studies and performance runs.

This module neither collects telemetry nor generates participant observations.  Durations
are milliseconds.  Quantiles use linear interpolation (Hyndman--Fan type 7, the usual
NumPy/R default): ``h = (n - 1) * p``.  Missing denominators produce ``None``, never a
perfect score.  Tests use synthetic observations solely to verify the arithmetic.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

_CONDITIONS = ("chat", "list", "orbit")
_OPERATIONS = ("load", "focus", "update")
_METHOD = "linear interpolation, Hyndman--Fan type 7: h = (n - 1) * p"


def _rows(records: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if records is None:
        return []
    if not isinstance(records, list):
        raise ValueError("records: expected a list of observation objects")
    for index, row in enumerate(records):
        if not isinstance(row, dict):
            raise ValueError(f"records[{index}]: expected an observation object")
    return records


def _text(row: dict[str, Any], field: str, index: int) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"records[{index}].{field}: expected a non-empty string")
    # Preserve exact identifiers; whitespace normalization can incorrectly join people/runs.
    return value


def _boolean(row: dict[str, Any], field: str, index: int) -> bool:
    value = row.get(field)
    if not isinstance(value, bool):
        raise ValueError(f"records[{index}].{field}: expected a boolean")
    return value


def _duration(row: dict[str, Any], field: str, index: int) -> float:
    value = row.get(field)
    try:
        number = float(value) if isinstance(value, (int, float)) else math.nan
    except (OverflowError, ValueError):
        number = math.nan
    if isinstance(value, bool) or not math.isfinite(number) or number < 0:
        raise ValueError(f"records[{index}].{field}: expected a finite non-negative number")
    return number


def _rate(numerator: int, denominator: int) -> dict[str, Any]:
    return {
        "value": numerator / denominator if denominator else None,
        "numerator": numerator,
        "denominator": denominator,
    }


def _quantile(values: list[float], probability: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    # Weighted interpolation avoids overflow in (upper_value - lower_value).
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _distribution(values: list[float]) -> dict[str, Any]:
    return {
        "count": len(values),
        "median": _quantile(values, 0.5),
        "p95": _quantile(values, 0.95),
    }


def _condition_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    successful = [row for row in rows if row["completed"] and row["correct"]]
    evidence = [row for row in rows if "evidenceFound" in row]
    return {
        "status": "ok" if rows else "no_data",
        "attempts": len(rows),
        "completed": sum(row["completed"] for row in rows),
        "correct": len(successful),
        "accuracy": _rate(len(successful), len(rows)),
        "completionRate": _rate(sum(row["completed"] for row in rows), len(rows)),
        "durationMs": _distribution([row["durationMs"] for row in rows]),
        "successfulDurationMs": _distribution([row["durationMs"] for row in successful]),
        # Finding evidence is an independently observed outcome. It does not imply that
        # the answer was correct or the entire reading task was completed.
        "evidenceSuccess": _rate(sum(row["evidenceFound"] for row in evidence), len(evidence)),
        "evidenceUnreported": len(rows) - len(evidence),
        "successfulEvidenceDurationMs": _distribution([
            row["evidenceDurationMs"] for row in evidence
            if row["evidenceFound"] and "evidenceDurationMs" in row
        ]),
    }


def _comparison(
    rows: list[dict[str, Any]], condition: str,
) -> dict[str, Any]:
    def index_for(name: str) -> dict[tuple[str, str, str], dict[str, Any]]:
        return {
            (row["participantId"], row["caseId"], row["questionId"]): row
            for row in rows if row["condition"] == name
        }

    baseline, target = index_for("chat"), index_for(condition)
    shared = sorted(baseline.keys() & target.keys())
    exclusions = {"incomplete": 0, "incorrect": 0, "zeroBaselineDuration": 0}
    pairs: list[dict[str, Any]] = []
    for key in shared:
        left, right = baseline[key], target[key]
        reason = None
        if not left["completed"] or not right["completed"]:
            reason = "incomplete"
        elif not left["correct"] or not right["correct"]:
            reason = "incorrect"
        elif left["durationMs"] == 0:
            reason = "zeroBaselineDuration"
        if reason:
            exclusions[reason] += 1
        included = reason is None
        savings_ms = left["durationMs"] - right["durationMs"] if included else None
        savings_ratio = savings_ms / left["durationMs"] if included else None
        if savings_ratio is not None and not math.isfinite(savings_ratio):
            raise ValueError(
                "records.durationMs: paired savings ratio exceeds the finite numeric range "
                f"for participant/case/question {key!r}"
            )
        pairs.append({
            "participantId": key[0], "caseId": key[1], "questionId": key[2],
            "baselineDurationMs": left["durationMs"],
            "conditionDurationMs": right["durationMs"],
            "baselineCompleted": left["completed"], "conditionCompleted": right["completed"],
            "baselineCorrect": left["correct"], "conditionCorrect": right["correct"],
            "includedInTiming": included, "exclusionReason": reason,
            "savingsMs": savings_ms, "savingsRatio": savings_ratio,
        })
    included_pairs = [pair for pair in pairs if pair["includedInTiming"]]
    return {
        "baseline": "chat", "condition": condition,
        "status": "ok" if shared else "no_data",
        "timingStatus": "ok" if included_pairs else "no_data",
        "matchedPairs": len(shared),
        "eligiblePairs": len(shared) - exclusions["incomplete"] - exclusions["incorrect"],
        "timePairs": len(included_pairs),
        "unmatchedBaseline": len(baseline.keys() - target.keys()),
        "unmatchedCondition": len(target.keys() - baseline.keys()),
        "exclusions": exclusions,
        "baselineDurationMs": _distribution([p["baselineDurationMs"] for p in included_pairs]),
        "conditionDurationMs": _distribution([p["conditionDurationMs"] for p in included_pairs]),
        "savingsMs": _distribution([p["savingsMs"] for p in included_pairs]),
        "savingsRatio": _distribution([p["savingsRatio"] for p in included_pairs]),
        "pairs": pairs,
    }


def evaluate_study(
    records: list[dict[str, Any]] | None, *, questions: dict[str, dict] | None = None,
) -> dict[str, Any]:
    """Calculate descriptive metrics from human-labelled reading-study attempts.

    Required fields: participantId, caseId, questionId, condition (chat/list/orbit),
    correct (strict bool), durationMs. completed defaults to True. Optional evidenceFound
    is a strict bool, evidenceDurationMs is a non-negative finite number. Unreported
    evidence outcomes are excluded from that metric, not treated as success or failure.

    A participant/case/question/condition attempt must be unique. Failed/incomplete
    attempts remain in the accuracy denominator and are never counted as correct.
    ``questions``, when provided, is a registry of allowed question IDs, not an answer
    grader; correctness must be independently judged by the study's scoring rubric.

    Matched comparisons are descriptive, not causal: repeating the same case may cause
    learning effects. Counterbalancing and participant assignment remain external.
    """
    source = _rows(records)
    if questions is not None:
        if not isinstance(questions, dict):
            raise ValueError("questions: expected an object keyed by questionId")
        for key, value in questions.items():
            if not isinstance(key, str) or not key.strip() or not isinstance(value, dict):
                raise ValueError("questions: each non-empty questionId must map to an object")
    clean: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for index, row in enumerate(source):
        item = {field: _text(row, field, index) for field in (
            "participantId", "caseId", "questionId", "condition",
        )}
        if item["condition"] not in _CONDITIONS:
            raise ValueError(f"records[{index}].condition: expected chat, list, or orbit")
        if questions is not None and item["questionId"] not in questions:
            raise ValueError(f"records[{index}].questionId: not present in questions registry")
        if questions is not None:
            expected_case = questions[item["questionId"]].get("caseId")
            if expected_case is not None and expected_case != item["caseId"]:
                raise ValueError(f"records[{index}].caseId: disagrees with the question registry")
        key = tuple(item[field] for field in ("participantId", "caseId", "questionId", "condition"))
        if key in seen:
            raise ValueError(f"records[{index}]: duplicate participant/case/question/condition attempt")
        seen.add(key)
        item["correct"] = _boolean(row, "correct", index)
        item["completed"] = _boolean(row, "completed", index) if "completed" in row else True
        item["durationMs"] = _duration(row, "durationMs", index)
        if "evidenceFound" in row:
            item["evidenceFound"] = _boolean(row, "evidenceFound", index)
        if "evidenceDurationMs" in row:
            item["evidenceDurationMs"] = _duration(row, "evidenceDurationMs", index)
        clean.append(item)
    return {
        "schemaVersion": "1.0",
        "kind": "reading_study",
        "status": "ok" if clean else "no_data",
        "attempts": len(clean),
        "participants": len({row["participantId"] for row in clean}),
        "cases": len({row["caseId"] for row in clean}),
        "quantileMethod": _METHOD,
        "conditions": {
            name: _condition_metrics([row for row in clean if row["condition"] == name])
            for name in _CONDITIONS
        },
        "comparisons": [_comparison(clean, name) for name in ("list", "orbit")],
        "limitations": [
            "Descriptive observations, not a causal estimate of visualization benefit.",
            "Matched same-case reading may have practice effects; counterbalance order externally.",
            "Timing comparisons include only pairs with both answers correct and completed; "
            "read accuracy and exclusions alongside time savings.",
            "SavingsRatio summarizes individual pair ratios, not a ratio of aggregate durations.",
            "Question correctness must be human-labelled against a predefined scoring rubric.",
        ],
    }


def evaluate_performance(records: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Group recorded runs by exact operation/scenario/environment/nodeCount.

    All attempted runs are in success-rate denominators. Only successful runs contribute
    latency, so a timeout's partial duration is not mistaken for a fast render. Each row
    requires runId, scenarioId, operation (load/focus/update), success, durationMs,
    nodeCount (non-negative integer), and environment. runId identifies a run and may
    repeat across observations in that run; collection/deduplication is the caller's job.
    """
    grouped: dict[tuple[str, str, str, int], list[dict[str, Any]]] = defaultdict(list)
    source = _rows(records)
    for index, row in enumerate(source):
        item = {field: _text(row, field, index) for field in (
            "runId", "scenarioId", "operation", "environment",
        )}
        if item["operation"] not in _OPERATIONS:
            raise ValueError(f"records[{index}].operation: expected load, focus, or update")
        count = row.get("nodeCount")
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise ValueError(f"records[{index}].nodeCount: expected a non-negative integer")
        item["nodeCount"] = count
        item["success"] = _boolean(row, "success", index)
        item["durationMs"] = _duration(row, "durationMs", index)
        grouped[(item["operation"], item["scenarioId"], item["environment"], count)].append(item)
    groups = []
    for (operation, scenario, environment, count), rows in sorted(grouped.items()):
        succeeded = [row for row in rows if row["success"]]
        distribution = _distribution([row["durationMs"] for row in succeeded])
        groups.append({
            "operation": operation, "scenarioId": scenario,
            "environment": environment, "nodeCount": count,
            "attempts": len(rows), "successful": len(succeeded),
            "failed": len(rows) - len(succeeded),
            "successRate": _rate(len(succeeded), len(rows)),
            "latencyStatus": "ok" if succeeded else "no_data",
            "successfulDurationMs": {
                "count": distribution["count"],
                "p50": distribution["median"], "p95": distribution["p95"],
            },
            "observations": rows,
        })
    return {
        "schemaVersion": "1.0", "kind": "performance",
        "status": "ok" if source else "no_data", "attempts": len(source),
        "quantileMethod": _METHOD, "groups": groups,
        "limitations": [
            "Latency includes successful attempts only; inspect failure rates alongside latency.",
            "Environment labels and operation timing boundaries must be consistent at collection.",
            "No telemetry is collected or fabricated by this calculator.",
        ],
    }
