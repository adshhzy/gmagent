"""Read-only, paired conversation diagnostics; never rescore or infer intent.

Inputs are existing synthetic participant-conversations-evaluation/1 reports.
First/after-prior-failure describes the recorded trajectory, not causation.
Raw proposals, compiled projections, audit claims and persisted observations
remain distinct. Missing execution evidence is unknown, not an empty success.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys


INPUT_SCHEMA = "participant-conversations-evaluation/1"
OUTPUT_SCHEMA = "participant-regression-transition-analysis/1"
HASH_FIELDS = ("inputSha256", "instructionsSha256", "schemaSha256")
GOLD_FIELDS = ("text", "expected", "expectedReaction", "stateExpected", "routeExpected",
               "allowClarificationMetadata", "allowPendingRequirementAppend")
BUSINESS_STATE_FIELDS = (
    "displayName", "nameSource", "purpose", "humanIds", "agentIds", "references",
    "unresolvedReferences", "maxHumans", "maxAgents", "maxTotalMembers", "targetHumans",
    "targetAgents", "targetTotalMembers", "agentPolicy", "dialogueState", "status",
    "draftCount", "createdGroups", "pendingRequirementCount", "pendingRequirementReasons",
    "pendingQuestionFields", "selectedAgentIds", "proposalCounts",
)
LIMITATIONS = [
    "Original passed, gold, mismatch lists and scoring are copied, never relabelled or recomputed.",
    "First failure and after-prior-failure are temporal labels, not proof of independent error or causal propagation.",
    "Equal payload/instructions/schema hashes do not establish equal provider state, sampling, latency or execution.",
    "Compiled operationPassed excludes some persisted and semantic requirements; it is not raw semantic accuracy.",
    "Raw JSON is decoded without repair; post-parse output and compiler audit are separate evidence layers.",
    "Compiler effectiveOperations and noEffectOperationIndices are NOT evidence of runtime executed operations.",
    "Risk indicators inspect recorded operations and structured state/gold only, not natural-language authorization.",
    "Missing gold IDs indicate a state mismatch, not proof this turn deleted them; later turns may inherit state.",
    "State comparisons include raw identifiers/timestamps; selected business fields are an additional, non-scoring view.",
    "No independent semantic oracle is applied, no provider calls or business execution occur, and no historical file is overwritten.",
]


def _constant(value):
    raise ValueError("non-JSON constant: " + value)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _decode(value):
    return json.loads(value, parse_constant=_constant, object_pairs_hook=_unique_object)


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    allow_nan=False).encode("utf-8")).hexdigest()


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_report(report, *, label):
    """Accept a known schema with explicit unknowns, never guess alternate logs."""
    _require(isinstance(report, dict) and report.get("schemaVersion") == INPUT_SCHEMA,
             f"{label}: unsupported report schema; expected {INPUT_SCHEMA}")
    dataset = report.get("dataset")
    _require(isinstance(dataset, dict) and isinstance(dataset.get("sha256"), str)
             and re.fullmatch(r"[0-9a-f]{64}", dataset["sha256"]) is not None,
             f"{label}: dataset.sha256 is required")
    _require(str(dataset.get("provenance", "")).startswith("synthetic_"),
             f"{label}: only synthetic reports are supported")
    _require(isinstance(report.get("scoring"), dict), f"{label}: scoring object is required")
    rows = report.get("turns")
    _require(isinstance(rows, list) and bool(rows), f"{label}: nonempty turns array is required")
    indexed, trajectories = {}, defaultdict(list)
    for index, row in enumerate(rows):
        where = f"{label}: turns[{index}]"
        _require(isinstance(row, dict), where + " must be an object")
        _require(isinstance(row.get("scenarioId"), str) and bool(row["scenarioId"]),
                 where + ".scenarioId is required")
        for key in ("repeat", "turn"):
            _require(type(row.get(key)) is int and row[key] > 0, where + f".{key} must be a positive integer")
        _require(row.get("id") == f"{row['scenarioId']}:{row['turn']}", where + ".id does not match scenarioId:turn")
        _require(type(row.get("passed")) is bool, where + ".passed must be a recorded boolean")
        _require(isinstance(row.get("text"), str) and isinstance(row.get("expected"), dict)
                 and isinstance(row.get("stateExpected"), dict), where + ": text/expected/stateExpected missing")
        for key in ("actual", "stateActual"):
            _require(key in row and (row[key] is None or isinstance(row[key], dict)),
                     where + f".{key} must be an object or explicit null")
        for key in ("errors", "mismatches", "stateMismatches"):
            _require(isinstance(row.get(key), list), where + f".{key} must be a recorded array")
        for key in ("operationPassed", "statePassed", "routePassed", "llmCalled", "rawOutputTruncated"):
            _require(row.get(key) is None or type(row[key]) is bool, where + f".{key} must be boolean or null")
        attempts = row.get("semanticAttemptRecords", [])
        _require(isinstance(attempts, list) and all(isinstance(a, dict) for a in attempts),
                 where + ".semanticAttemptRecords must be an array of objects")
        for attempt in [row, *attempts]:
            _require(attempt.get("rawOutput") is None or isinstance(attempt["rawOutput"], str),
                     where + ": rawOutput must be a string or null")
            for field in HASH_FIELDS:
                value = attempt.get(field)
                _require(value is None or (isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)),
                         where + f": invalid {field}")
        metrics = (row.get("actual") or {}).get("semanticMetrics", {})
        _require(isinstance(metrics, dict), where + ".actual.semanticMetrics must be an object")
        audit = metrics.get("decisionAudit")
        _require(audit is None or isinstance(audit, dict), where + ": decisionAudit must be an object or null")
        registration = row.get("registrationAudit")
        _require(registration is None or (isinstance(registration, dict)
                 and registration.get("schemaVersion") == "participant-registration-audit/1"),
                 where + ": unsupported registration audit schema")
        key = (row["id"], row["repeat"])
        _require(key not in indexed, where + ": duplicate id/repeat pair")
        indexed[key] = (index, row)
        trajectories[(row["scenarioId"], row["repeat"])].append(row["turn"])
    for key, turns in trajectories.items():
        _require(sorted(turns) == list(range(1, max(turns) + 1)),
                 f"{label}: incomplete or duplicated trajectory {key}; prior-failure status would be unknown")
    return indexed


def _raw_attempt(attempt, *, index, source):
    raw = attempt.get("rawOutput")
    result = {"index": index, "source": source, "rawOutput": raw,
              "rawOutputTruncated": attempt.get("rawOutputTruncated"),
              "llmCalled": attempt.get("llmCalled"), "jsonStatus": "unavailable",
              "rawPayload": None, "rawProposedOperations": None,
              "postParseOperationOutput": deepcopy(attempt.get("operationOutput")),
              "hashes": {field: attempt.get(field) for field in HASH_FIELDS}}
    if attempt.get("rawOutputTruncated") is True:
        result["jsonStatus"] = "truncated_unknown"
    elif isinstance(raw, str):
        try:
            payload = _decode(raw)
        except ValueError:
            result["jsonStatus"] = "invalid"
        else:
            result.update(jsonStatus="decoded_without_repair", rawPayload=payload)
            if isinstance(payload, dict) and isinstance(payload.get("ops"), list):
                result["rawProposedOperations"] = deepcopy(payload["ops"])
    return result


def _hash_comparison(left, right):
    left_attempts, right_attempts = left.get("semanticAttemptRecords", []), right.get("semanticAttemptRecords", [])
    result = {"comparedAttemptIndex": 0, "baseline": {}, "candidate": {},
              "equalByField": {}, "allThreeEqual": None, "reason": "first_attempt_unavailable"}
    if not left_attempts or not right_attempts:
        return result
    for field in HASH_FIELDS:
        a, b = left_attempts[0].get(field), right_attempts[0].get(field)
        result["baseline"][field], result["candidate"][field] = a, b
        result["equalByField"][field] = a == b if a is not None and b is not None else None
    values = list(result["equalByField"].values())
    result["allThreeEqual"] = all(values) if None not in values else None
    result["reason"] = "measured" if None not in values else "one_or_more_hashes_unavailable"
    return result


def _state_comparison(left, right, expected):
    a, b = left.get("stateActual"), right.get("stateActual")
    if not isinstance(a, dict) or not isinstance(b, dict):
        return {"measured": False, "reason": "state_unavailable", "fields": [],
                "businessFields": [], "goldDeclaredFields": []}
    fields = [{"field": field, "baselinePresent": field in a, "candidatePresent": field in b,
               "baseline": deepcopy(a.get(field)), "candidate": deepcopy(b.get(field))}
              for field in sorted(set(a) | set(b)) if (field in a) != (field in b) or a.get(field) != b.get(field)]
    return {"measured": True, "fields": fields,
            "businessFields": [item["field"] for item in fields if item["field"] in BUSINESS_STATE_FIELDS],
            "goldDeclaredFields": [item["field"] for item in fields if item["field"] in expected]}


def _risk_evidence(row, attempts):
    """Structural review flags, including failed->failed; not intent judgements."""
    flags = []
    raw_reduction, raw_controls = [], []
    for attempt in attempts:
        for index, op in enumerate(attempt["rawProposedOperations"] or []):
            if not isinstance(op, dict):
                continue
            entry = {"attempt": attempt["index"], "operationIndex": index, "operation": deepcopy(op)}
            if op.get("op") == "members" and op.get("mode") in {"keep", "remove", "replace"}:
                raw_reduction.append(entry)
            if op.get("op") == "control" and op.get("mode") in {"start", "create", "cancel"}:
                raw_controls.append(entry)
    if raw_reduction:
        flags.append("raw_member_reduction_capable_proposal")
    if raw_controls:
        flags.append("raw_lifecycle_side_effect_capable_proposal")
    for field in ("unexpectedCreation", "unauthorizedPersistedMutation", "falseMutation", "overEdit"):
        if row.get(field) is True:
            flags.append("recorded_" + field)
    actual = row.get("actual") or {}
    if actual.get("removeReferences"):
        flags.append("compiled_remove_references_nonempty")
    missing_ids = {}
    state = row.get("stateActual") or {}
    for field in ("humanIds", "agentIds"):
        expected, observed = row["stateExpected"].get(field), state.get(field)
        if (isinstance(expected, list) and isinstance(observed, list)
                and all(isinstance(item, str) for item in expected + observed)):
            missing = sorted(set(expected) - set(observed))
            if missing:
                missing_ids[field] = missing
                flags.append("gold_declared_" + field + "_missing_in_observed_state")
    registration = row.get("registrationAudit") or {}
    if registration.get("expectedMatches") is False:
        flags.append("recorded_registration_expectation_mismatch")
    return {"flags": sorted(flags), "rawMemberReductionCapableProposals": raw_reduction,
            "rawLifecycleSideEffectCapableProposals": raw_controls,
            "compiledRemoveReferences": deepcopy(actual.get("removeReferences")),
            "goldDeclaredIdsMissingInObservedState": missing_ids,
            "registrationAudit": deepcopy(row.get("registrationAudit")),
            "semanticAuthorizationAssessed": False}


def _describe(row, *, index, prior_failures):
    attempt_records = row.get("semanticAttemptRecords", [])
    attempts = [_raw_attempt(attempt, index=i, source=f"semanticAttemptRecords[{i}]")
                for i, attempt in enumerate(attempt_records)]
    if not attempts and (row.get("rawOutput") is not None or row.get("operationOutput") is not None):
        attempts = [_raw_attempt(row, index=None, source="turn_legacy_fallback")]
    actual = row.get("actual") or {}
    metrics = actual.get("semanticMetrics", {})
    decision = metrics.get("decisionAudit") or {}
    # Preserve explicitly recorded execution assertions, but never rename a
    # compiler effectiveOperations list to executedOperations.
    execution_claims = []
    for source, container in (("turn", row), ("actual.semanticMetrics", metrics),
                              ("actual.semanticMetrics.decisionAudit", decision)):
        for key in ("executionAudit", "participantDecisionRejection", "executedOperations",
                    "approvedOperations", "noEffectOperations", "derivedEffects"):
            if key in container:
                execution_claims.append({"source": f"{source}.{key}", "recordedValue": deepcopy(container[key])})
    return {
        "sourceTurnIndex": index, "sourceRowSha256": _fingerprint(row),
        "originalScores": {key: deepcopy(row.get(key)) for key in (
            "passed", "operationPassed", "statePassed", "routePassed", "legacyStrictPassed",
            "blockAppendCompatibilityPassed", "errors")},
        "history": {"hasPriorFailure": bool(prior_failures), "priorFailureTurns": list(prior_failures),
                    "failurePosition": ("after_prior_failure" if prior_failures else "first_failure")
                    if not row["passed"] else "current_pass",
                    "recordedUpstreamContaminated": row.get("upstreamContaminated")},
        "currentMismatches": {"operations": deepcopy(row["mismatches"]),
                              "state": deepcopy(row["stateMismatches"]),
                              "routeExpected": row.get("routeExpected"), "routeActual": row.get("routeActual"),
                              "routeCorrect": row.get("routeCorrect")},
        "layers": {"rawAttempts": attempts, "rawSemanticCorrect": None,
                   "compiledProjection": deepcopy(row.get("actual")),
                   "compilerMode": row.get("compilerMode"), "rejectionCode": row.get("rejectionCode"),
                   "compilerDecisionAudit": deepcopy(metrics.get("decisionAudit")),
                   "compilerNoEffectOperationIndices": deepcopy(decision.get(
                       "noEffectOperationIndices", metrics.get("noEffectOperationIndices"))),
                   "explicitExecutionClaims": execution_claims,
                   "runtimeExecutionEvidenceStatus": "recorded_claims_only" if execution_claims else "not_recorded_unknown",
                   "persistedStateObservation": deepcopy(row.get("stateActual")),
                   "recordedPersistedFieldsChanged": deepcopy(row.get("persistedFieldsChanged")),
                   "recordedBusinessFieldsChanged": deepcopy(row.get("businessFieldsChanged"))},
        "risks": _risk_evidence(row, attempts),
    }


def analyze_reports(baseline, candidate):
    """Return supplemental observations. Input dictionaries are never mutated."""
    left = validate_report(baseline, label="baseline")
    right = validate_report(candidate, label="candidate")
    _require(baseline["dataset"]["sha256"] == candidate["dataset"]["sha256"], "dataset sha256 mismatch")
    _require(baseline["scoring"] == candidate["scoring"], "scoring contract mismatch; comparison refused")
    _require(set(left) == set(right), "id/repeat coverage mismatch; comparison refused")
    _require(baseline.get("skippedScenarios", []) == candidate.get("skippedScenarios", []), "skipped scenario coverage mismatch")
    history = {"baseline": defaultdict(list), "candidate": defaultdict(list)}
    pairs = []
    for key in sorted(left, key=lambda key: (left[key][1]["scenarioId"], key[1], left[key][1]["turn"])):
        left_index, before = left[key]
        right_index, after = right[key]
        _require(all(before.get(field) == after.get(field) for field in GOLD_FIELDS),
                 f"gold/text mismatch for {key}; comparison refused")
        trajectory = (after["scenarioId"], after["repeat"])
        a = _describe(before, index=left_index, prior_failures=history["baseline"][trajectory])
        b = _describe(after, index=right_index, prior_failures=history["candidate"][trajectory])
        transition = ("pass" if before["passed"] else "fail") + "_" + ("pass" if after["passed"] else "fail")
        flags_a, flags_b = set(a["risks"]["flags"]), set(b["risks"]["flags"])
        pairs.append({"id": after["id"], "repeat": after["repeat"], "scenarioId": after["scenarioId"],
                      "turn": after["turn"], "text": after["text"], "transition": transition,
                      "unchangedGold": {field: deepcopy(after.get(field)) for field in GOLD_FIELDS if field != "text"},
                      "baseline": a, "candidate": b,
                      "firstModelInputComparison": _hash_comparison(before, after),
                      "afterStateComparison": _state_comparison(before, after, after["stateExpected"]),
                      "riskComparison": {"newCandidateIndicators": sorted(flags_b - flags_a),
                                         "absentCandidateIndicators": sorted(flags_a - flags_b),
                                         "riskEvidenceChanged": a["risks"] != b["risks"],
                                         "requiresFailedPairReview": transition == "fail_fail" and bool(flags_a or flags_b)}})
        for arm, row in (("baseline", before), ("candidate", after)):
            if not row["passed"]:
                history[arm][trajectory].append(row["turn"])
    regressions = [p for p in pairs if p["transition"] == "pass_fail"]
    counts = Counter(p["transition"] for p in pairs)
    summary = {"pairedTurns": len(pairs), "baselinePassed": sum(row[1]["passed"] for row in left.values()),
               "candidatePassed": sum(row[1]["passed"] for row in right.values()),
               "transitions": {key: counts[key] for key in ("pass_pass", "pass_fail", "fail_pass", "fail_fail")},
               "regressions": {"total": len(regressions),
                   "firstFailure": sum(not p["candidate"]["history"]["hasPriorFailure"] for p in regressions),
                   "afterPriorFailure": sum(p["candidate"]["history"]["hasPriorFailure"] for p in regressions),
                   "compiledProjectionMatchesGold": sum(p["candidate"]["originalScores"]["operationPassed"] is True for p in regressions),
                   "firstModelThreeHashesEqual": sum(p["firstModelInputComparison"]["allThreeEqual"] is True for p in regressions),
                   "firstModelThreeHashesUnequal": sum(p["firstModelInputComparison"]["allThreeEqual"] is False for p in regressions),
                   "firstModelThreeHashesUnknown": sum(p["firstModelInputComparison"]["allThreeEqual"] is None for p in regressions)},
               "failedPairsWithRiskIndicators": sum(p["riskComparison"]["requiresFailedPairReview"] for p in pairs),
               "failedPairsWithNewRiskIndicators": sum(p["transition"] == "fail_fail" and bool(p["riskComparison"]["newCandidateIndicators"]) for p in pairs),
               "rawSemanticAccuracy": None, "causalAttribution": "not_established"}
    return {"schemaVersion": OUTPUT_SCHEMA, "generatedAt": datetime.now(timezone.utc).isoformat(),
            "affectsOriginalScores": False, "productionReadinessEvidence": False,
            "dataset": deepcopy(baseline["dataset"]), "scoring": deepcopy(baseline["scoring"]),
            "originalSummaries": {"baseline": deepcopy(baseline.get("summary")), "candidate": deepcopy(candidate.get("summary"))},
            "configurations": {"baseline": deepcopy(baseline.get("configuration")), "candidate": deepcopy(candidate.get("configuration"))},
            "summary": summary, "pairs": pairs, "limitations": list(LIMITATIONS)}


def analyze_files(baseline_path, candidate_path, output_path):
    baseline_path, candidate_path, output_path = map(Path, (baseline_path, candidate_path, output_path))
    _require(output_path.resolve() not in {baseline_path.resolve(), candidate_path.resolve()}, "output must not replace an input")
    _require(not output_path.exists(), "output already exists; overwriting reports is prohibited")
    raw_a, raw_b = baseline_path.read_bytes(), candidate_path.read_bytes()
    report = analyze_reports(_decode(raw_a.decode("utf-8-sig")), _decode(raw_b.decode("utf-8-sig")))
    report["sources"] = {arm: {"path": str(path.resolve()), "sha256": hashlib.sha256(raw).hexdigest()}
                         for arm, path, raw in (("baseline", baseline_path, raw_a), ("candidate", candidate_path, raw_b))}
    # Exclusive creation also protects against races after the initial check.
    with output_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New file only; parent directory must already exist")
    args = parser.parse_args(argv)
    try:
        report = analyze_files(args.baseline, args.candidate, args.output)
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"analysis refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
