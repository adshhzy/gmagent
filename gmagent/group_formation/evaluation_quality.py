from __future__ import annotations

from collections import defaultdict
from typing import Any


QUALITY_POLICY_VERSION = "group-formation-acceptance-2026-09-stage6-v3"
QUALITY_THRESHOLDS = {
    "casePassRate": 0.95,
    "allRepeatsCasePassRate": 0.95,
    "semanticChangeAccuracy": 0.98,
    "explicitConstraintRetentionRate": 1.0,
    "readOnlyIntegrityRate": 1.0,
    "unexpectedConfirmations": 0,
    "firstPassStructuredValidity": 0.99,
    "firstPassStructuredObservationCoverage": 1.0,
    "recommendationP95Ms": 8000,
    "releaseMinimumRepeats": 3,
    "releaseMinimumCasesPerSplit": 30,
}


def replay_quality_summary(
    diagnostics: list[dict[str, Any]], telemetry: dict[str, Any],
    quality_gates: dict[str, bool], *, force_mock: bool, repeat: int,
) -> dict[str, Any]:
    """Separate business quality, repeat stability, latency and release evidence.

    The full release gate is deliberately unavailable to a dev-only, filtered,
    unobserved, or mock run. An individual development run can still pass its
    core quality gates, without being represented as production evidence.
    """
    by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_split: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_repeat: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for item in diagnostics:
        by_case[item["id"]].append(item)
        by_split[item.get("split", "regression")].append(item)
        by_repeat[item["repeat"]].append(item)
    stability = [{
        "id": identifier, "split": runs[0].get("split", "regression"),
        "runCount": len(runs), "passedRuns": sum(run["passed"] for run in runs),
        "allRepeatsPassed": len(runs) == repeat and all(run["passed"] for run in runs),
        # Consistently failing is stable, but never counts as all-repeats passing.
        "outcomeAgreement": len({run["passed"] for run in runs}) == 1,
        "failedRepeats": [run["repeat"] for run in runs if not run["passed"]],
    } for identifier, runs in by_case.items()]
    stable_pass_rate = _ratio(sum(case["allRepeatsPassed"] for case in stability), len(stability))
    split_summary = {name: {
        "uniqueCaseCount": len({run["id"] for run in runs}),
        "caseRunCount": len(runs), "casePassRate": _ratio(sum(run["passed"] for run in runs), len(runs)),
        "allRepeatsCasePassRate": _ratio(
            sum(case["allRepeatsPassed"] for case in stability if case["split"] == name),
            sum(case["split"] == name for case in stability),
        ),
    } for name, runs in by_split.items()}
    gates = dict(quality_gates)
    gates["allRepeatsCasePassRate"] = stable_pass_rate is not None and stable_pass_rate >= 0.95
    gates["perSplitCasePassRate"] = bool(split_summary) and all(
        item["casePassRate"] >= 0.95 and item["allRepeatsCasePassRate"] >= 0.95
        for item in split_summary.values()
    )
    structured = telemetry.get("firstPassStructured", {})
    if not force_mock:
        gates["firstPassStructuredObservationCoverage"] = (
            structured.get("realInvocationCount", 0) > 0
            and structured.get("observationCoverage") == 1
        )
        gates["firstPassStructuredValidity"] = (
            structured.get("validityRate") is not None and structured["validityRate"] >= 0.99
        )
    recommendation_p95 = telemetry.get("latencyMs", {}).get("recommendation_request", {}).get("p95")
    performance_gates = {
        "recommendationP95Ms": recommendation_p95 is not None and recommendation_p95 <= 8000,
    }
    requested_p95 = telemetry.get("latencyMs", {}).get("requested_recommendation_operation", {}).get("p95")
    if "requested_recommendation_operation" in telemetry.get("latencyMs", {}):
        # Generation-only p95 is primary. Also bound failed requested updates,
        # so failure/clarification cannot make a slow user request disappear.
        performance_gates["requestedRecommendationP95Ms"] = requested_p95 is not None and requested_p95 <= 8000
    core_passed = all(gates.values())
    performance_passed = all(performance_gates.values())
    evidence_gates = {
        "liveOnly": not force_mock and telemetry.get("mockInvocationCount", 0) == 0,
        "minimumThreeRepeats": repeat >= 3,
        "developmentCoverage": split_summary.get("dev", {}).get("uniqueCaseCount", 0) >= 30,
        "blindCoverage": split_summary.get("blind", {}).get("uniqueCaseCount", 0) >= 30,
        "semanticObservations": any(turn.get("semanticTarget") for case in diagnostics for turn in case["turns"]),
        # The service-level evaluator cannot assert an external experiment lock.
        # Only the CLI, after a successful create/verify and end check, sets this.
        "configurationFrozen": False,
        "coreQuality": core_passed,
        "performance": performance_passed,
    }
    return {
        # CLI status is the scoped quality verdict. Performance and full-release
        # acceptance are opt-in CLI gates, and always explicit report fields.
        "passed": core_passed,
        "coreQualityPassed": core_passed,
        "performancePassed": performance_passed,
        "releaseEvidencePassed": all(evidence_gates.values()),
        "llmReleaseEvidencePassed": all(evidence_gates.values()),
        "qualityPolicyVersion": QUALITY_POLICY_VERSION,
        "thresholds": dict(QUALITY_THRESHOLDS),
        "qualityGates": gates, "performanceGates": performance_gates,
        "releaseEvidenceGates": evidence_gates,
        "repeatStability": {
            "allRepeatsCasePassRate": stable_pass_rate,
            "outcomeAgreementRate": _ratio(sum(case["outcomeAgreement"] for case in stability), len(stability)),
            "cases": stability,
        },
        "splitSummary": split_summary,
        "failureAttribution": _failure_attribution(diagnostics),
        "repeatSummary": [{
            "repeat": number, "caseRunCount": len(runs),
            "casePassRate": _ratio(sum(run["passed"] for run in runs), len(runs)),
        } for number, runs in by_repeat.items()],
    }


def _failure_attribution(diagnostics: list[dict[str, Any]]) -> dict[str, Any]:
    """Diagnostic partition only; complete-case and existing hard gates stand."""
    def category(business: bool | None, evidence: bool | None) -> str:
        if business is None or evidence is None:
            return "unknown"
        if business and evidence:
            return "passed"
        if not business and not evidence:
            return "businessAndEvidenceFailure"
        return "businessOnlyFailure" if not business else "evidenceOnlyFailure"

    names = ("passed", "businessOnlyFailure", "evidenceOnlyFailure", "businessAndEvidenceFailure", "unknown")
    turn_counts = dict.fromkeys(names, 0)
    case_counts = dict.fromkeys(names, 0)
    failed_cases = []
    for case in diagnostics:
        turns = case["turns"]
        for turn in turns:
            turn_counts[category(turn.get("businessPassed"), turn.get("evidencePassed"))] += 1
        business = (all(turn["businessPassed"] for turn in turns)
                    if turns and all(isinstance(turn.get("businessPassed"), bool) for turn in turns) else None)
        evidence = (all(turn["evidencePassed"] for turn in turns)
                    if turns and all(isinstance(turn.get("evidencePassed"), bool) for turn in turns) else None)
        outcome = category(business, evidence)
        case_counts[outcome] += 1
        if case.get("passed") is False:
            failed_cases.append({
                "id": case["id"], "split": case.get("split", "regression"),
                "repeat": case["repeat"], "category": outcome,
                "businessFailedTurns": [turn.get("index", index) for index, turn in enumerate(turns)
                                        if turn.get("businessPassed") is False],
                "evidenceFailedTurns": [turn.get("index", index) for index, turn in enumerate(turns)
                                        if turn.get("evidencePassed") is False],
            })
    return {"scope": "diagnostic_only_not_replacement_acceptance_gates",
            "caseRunCounts": case_counts, "turnCounts": turn_counts, "failedCases": failed_cases}


def _ratio(hits: int, total: int) -> float | None:
    return round(hits / total, 4) if total else None
