"""Read-only paired GF39 report analysis. Never rescore a turn or change gold.

The input reports pin migration, gold, harness and business-source hashes. This
checks their recorded freeze evidence and pair comparability, not independent
authenticity of a historical report or equality of provider sampling conditions.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re


SCHEMA = "participant-card-continuations-gf39/1"
REPORT_ROOT = Path(__file__).resolve().parents[1] / "reports"
HASH_FIELDS = ("inputSha256", "instructionsSha256", "schemaSha256")
STATE_FIELDS = ("displayName", "purpose", "humanIds", "agentIds", "agentPolicy",
    "targetAgents", "maxAgents", "targetHumans", "maxHumans", "targetTotalMembers",
    "maxTotalMembers", "dialogueState", "status", "draftCount", "createdGroups",
    "pendingRequirements", "unresolvedReferences")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def require_hash(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("invalid_or_missing_sha256")


def require_hashes(values):
    if not isinstance(values, dict) or not values:
        raise ValueError("nonempty_source_hashes_required")
    for key, value in values.items():
        if not isinstance(key, str) or not key:
            raise ValueError("invalid_hash_path")
        require_hash(value)


def row_key(row):
    return row["datasetLabel"], row["originalId"], row["repeat"]


def validate_report(report):
    if report.get("schemaVersion") != SCHEMA:
        raise ValueError("unsupported_report_schema")
    for field in ("migrationUnchangedAtEnd", "sourceUnchangedAtEnd", "harnessUnchangedAtEnd"):
        if report.get(field) is not True:
            raise ValueError("report_not_frozen:" + field)
    migration = report.get("migration", {})
    require_hash(migration.get("manifestSha256"))
    require_hashes(migration.get("sourceHashes"))
    require_hashes(report.get("sourceHashes"))
    require_hashes(report.get("harnessHashes"))
    configuration = report.get("configuration", {})
    required = {"repeat", "model", "maxOutputTokens", "parserProtocol", "concurrency",
                "timeoutSeconds", "retryLimit"}
    if not required <= configuration.keys() or type(configuration["repeat"]) is not int or configuration["repeat"] < 1:
        raise ValueError("complete_configuration_required")
    rows = report.get("turns")
    if not isinstance(rows, list) or not rows:
        raise ValueError("nonempty_turns_required")
    registry, repetitions = {}, defaultdict(set)
    for row in rows:
        if (not all(isinstance(row.get(key), str) and row[key] for key in ("datasetLabel", "originalId", "scenarioId"))
                or type(row.get("repeat")) is not int or type(row.get("turn")) is not int
                or row.get("entry") not in {"language", "card"}
                or type(row.get("gf39Passed")) is not bool or type(row.get("passed")) is not bool):
            raise ValueError("incomplete_turn_identity_or_score")
        key = row_key(row)
        if key in registry:
            raise ValueError("duplicate_turn_key")
        registry[key] = row
        repetitions[key[:2]].add(row["repeat"])
    if any(values != set(range(1, configuration["repeat"] + 1)) for values in repetitions.values()):
        raise ValueError("incomplete_repeat_coverage")
    return registry


def compare_contract(before, after):
    left, right = validate_report(before), validate_report(after)
    for field in ("migration", "harnessHashes", "configuration", "providerMode"):
        if before.get(field) != after.get(field):
            raise ValueError("incomparable_reports:" + field)
    if left.keys() != right.keys():
        raise ValueError("incomparable_turn_inventory")
    gold_fields = ("text", "expected", "stateExpected", "routeExpected", "entry", "scenarioId", "turn")
    for key in left:
        if any(left[key].get(field) != right[key].get(field) for field in gold_fields):
            raise ValueError("incomparable_turn_gold:" + repr(key))
        la, ra = left[key].get("registrationAudit"), right[key].get("registrationAudit")
        if isinstance(la, dict) and isinstance(ra, dict) and la.get("expected") != ra.get("expected"):
            raise ValueError("incomparable_registration_gold:" + repr(key))
    observed = []
    for report in (before, after):
        observed.append(sorted({(row.get("provider"), row.get("model")) for row in report["turns"]
            if row.get("llmCalled") and row.get("provider") and row.get("model")}))
    if observed[0] and observed[1] and observed[0] != observed[1]:
        raise ValueError("incomparable_observed_provider_model")
    return left, right, observed


def sequence_labels(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["datasetLabel"], row["scenarioId"], row["repeat"]].append(row)
    labels, runs = {}, []
    for key, items in sorted(groups.items()):
        first, failures = None, 0
        ordinals = [row["turn"] for row in items]
        if len(set(ordinals)) != len(ordinals):
            raise ValueError("duplicate_scenario_turn_ordinal")
        for row in sorted(items, key=lambda item: item["turn"]):
            is_first = first is None and not row["gf39Passed"]
            if is_first:
                first = row["originalId"]
            labels[row_key(row)] = {"firstFailureId": first, "isFirstFailure": is_first,
                                    "priorFailedTurns": failures}
            failures += int(not row["gf39Passed"])
        runs.append({"datasetLabel": key[0], "scenarioId": key[1], "repeat": key[2],
                     "passed": failures == 0, "failedTurns": failures, "firstFailureId": first})
    return labels, runs


def registration_calls(audit):
    """Missing call records are unknown, not an observed empty registrar log."""
    calls = audit.get("calls") if isinstance(audit, dict) else None
    if not isinstance(calls, list):
        return None
    if any(not isinstance(call, dict) for call in calls):
        raise ValueError("invalid_registration_call_record")
    return calls


def risk_flags(row):
    """Only observed errors; absent evidence is separately counted as unknown."""
    flags = set()
    if row.get("llmCalled") and row.get("rawCreateCorrect") is False:
        flags.add("raw_extra_create" if row.get("rawCreateObserved") is True else "raw_missing_create")
    if row.get("llmCalled") and row.get("rawCreationSemanticCorrect") is False:
        flags.add("reviewed_creation_semantic_wrong")
    audit = row.get("registrationAudit")
    if isinstance(audit, dict):
        if row["entry"] == "language" and type(audit.get("newCalls")) is int and audit["newCalls"] > 0:
            flags.add("natural_language_registered")
        for call in registration_calls(audit) or []:
            if call.get("expectedMatches") is False or call.get("expectedMismatches"):
                flags.add("actual_registration_payload_wrong")
            if call.get("persistedMatches") is False:
                flags.add("registration_persisted_payload_wrong")
            if call.get("hasUnresolvedRequirements") is True:
                flags.add("registered_unresolved_requirements")
    flags.update(set(row.get("gf39Errors", [])) & {"registered_wrong_card_draft", "registered_unresolved_state",
        "suggested_name_not_preserved", "purpose_topic_missing"})
    return sorted(flags)


def first_call_hashes(row):
    attempts = row.get("semanticAttemptRecords")
    if not row.get("llmCalled") or not isinstance(attempts, list) or not attempts:
        return None
    return {field: attempts[0].get(field) for field in HASH_FIELDS}


def input_comparison(left, right):
    a, b = first_call_hashes(left), first_call_hashes(right)
    known = a is not None and b is not None and all(
        isinstance(item.get(field), str) and re.fullmatch(r"[0-9a-f]{64}", item[field])
        for item in (a, b) for field in HASH_FIELDS)
    return {"before": a, "after": b,
            "allThreeSame": all(a[f] == b[f] for f in HASH_FIELDS) if known else None}


def compact(value):
    if isinstance(value, str):
        return value if len(value) <= 240 else value[:240] + "…[truncated]"
    if isinstance(value, list):
        return [compact(item) for item in value[:16]] + ([{"truncatedItems": len(value) - 16}] if len(value) > 16 else [])
    if isinstance(value, dict):
        return {key: compact(item) for key, item in value.items()}
    return value


def row_summary(row):
    actual = row.get("actual") or {}
    audit = (actual.get("semanticMetrics") or {}).get("decisionAudit") or {}
    state = row.get("stateActual") or {}
    registration = row.get("registrationAudit")
    calls = registration_calls(registration)
    return compact({"passed": row["passed"], "gf39Passed": row["gf39Passed"],
        "errors": row.get("errors"), "gf39Errors": row.get("gf39Errors"),
        "mismatches": row.get("mismatches"), "stateMismatches": row.get("stateMismatches"),
        "action": actual.get("action"), "rejectionCode": row.get("rejectionCode"),
        "proposedOperations": audit.get("proposedOperations"), "effectiveOperations": audit.get("effectiveOperations"),
        "rawCreateObserved": row.get("rawCreateObserved"), "rawCreateCorrect": row.get("rawCreateCorrect"),
        "state": {field: state[field] for field in STATE_FIELDS if field in state},
        "registration": {"newCalls": registration.get("newCalls"), "expectedMatches": registration.get("expectedMatches"),
            "expectedMismatches": registration.get("expectedMismatches"), "calls": [
                {field: call.get(field) for field in ("draftId", "projection", "expectedMatches", "expectedMismatches",
                    "persistedMatches", "persistedMismatches", "hasUnresolvedRequirements")}
                for call in calls] if calls is not None else None} if isinstance(registration, dict) else None})


def numeric(value):
    return type(value) in {int, float} and math.isfinite(value) and value >= 0


def summarize(rows):
    labels, runs = sequence_labels(rows)
    scenes = defaultdict(list)
    for run in runs:
        scenes[run["datasetLabel"], run["scenarioId"]].append(run)
    called = [row for row in rows if row.get("llmCalled")]
    usage = [row for row in called if numeric(row.get("inputTokens")) and numeric(row.get("outputTokens"))]
    raw = [row for row in called if type(row.get("rawCreateCorrect")) is bool]
    registration = {}
    for entry in ("language", "card"):
        items = [row for row in rows if row["entry"] == entry]
        observed = [(row.get("registrationAudit") or {}).get("newCalls") for row in items]
        known = [value for value in observed if type(value) is int and value >= 0]
        call_groups = [registration_calls(row.get("registrationAudit")) for row in items]
        calls = [call for group in call_groups if group is not None for call in group]
        registration[entry] = {"observedCalls": sum(known) if known else (0 if not items else None),
            "unknownTurns": len(items) - len(known), "complete": len(items) == len(known),
            "callRecordsUnknownTurns": sum(group is None for group in call_groups),
            "payloadComparisonsMeasured": sum(type(call.get("expectedMatches")) is bool for call in calls),
            "payloadComparisonsUnknown": sum(type(call.get("expectedMatches")) is not bool for call in calls),
            "payloadComparisonsComplete": all(group is not None for group in call_groups)
                and all(type(call.get("expectedMatches")) is bool for call in calls)}
    count = sum(row["gf39Passed"] for row in rows)
    risk = Counter(flag for row in rows for flag in risk_flags(row))
    return {"turns": len(rows), "passed": count, "rate": count / len(rows) if rows else None,
        "languageTurns": sum(row["entry"] == "language" for row in rows),
        "cardTurns": sum(row["entry"] == "card" for row in rows),
        "scenarioRuns": len(runs), "passedScenarioRuns": sum(run["passed"] for run in runs),
        "uniqueScenarios": len(scenes), "stableScenarios": sum(all(run["passed"] for run in group) for group in scenes.values()),
        "firstFailedTurns": sum(item["isFirstFailure"] for item in labels.values()),
        "failedWithPriorFailure": sum(not row["gf39Passed"] and labels[row_key(row)]["priorFailedTurns"] > 0 for row in rows),
        "llmCalledTurns": len(called), "rawCreateMeasured": len(raw),
        "rawCreateWrong": sum(row["rawCreateCorrect"] is False for row in raw),
        "rawCreateUnknownCalledTurns": len(called) - len(raw), "observedRiskFlags": dict(sorted(risk.items())),
        "registrations": registration,
        "tokenUsage": {"measuredCalledTurns": len(usage), "unknownCalledTurns": len(called) - len(usage),
            "knownInputTokens": sum(row["inputTokens"] for row in usage) if usage else None,
            "knownOutputTokens": sum(row["outputTokens"] for row in usage) if usage else None,
            "complete": len(usage) == len(called)}}


def analyze(before, after):
    left, right, observed_models = compare_contract(before, after)
    left_labels, left_runs = sequence_labels(before["turns"])
    right_labels, right_runs = sequence_labels(after["turns"])
    transitions, risk_changes, risks, pair_hashes = [], [], [], []
    counts = Counter()
    for key in sorted(left):
        a, b = left[key], right[key]
        transition = ("pass" if a["gf39Passed"] else "fail") + "_to_" + ("pass" if b["gf39Passed"] else "fail")
        counts[transition] += 1
        identity = {"datasetLabel": key[0], "originalId": key[1], "repeat": key[2]}
        hashes = input_comparison(a, b)
        pair_hashes.append({**identity, **hashes})
        ar, br = risk_flags(a), risk_flags(b)
        detail = {**identity, "transition": transition, "text": a.get("text"),
            "beforeSequence": left_labels[key], "afterSequence": right_labels[key],
            "firstCallInputs": hashes, "beforeRisks": ar, "afterRisks": br,
            "before": row_summary(a), "after": row_summary(b),
            "beforeOriginalRowSha256": digest(a), "afterOriginalRowSha256": digest(b)}
        if a["gf39Passed"] != b["gf39Passed"]:
            transitions.append(detail)
        if ar != br:
            risk_changes.append(detail)
        if ar or br:
            risks.append(detail)
    labels = sorted({key[0] for key in left})
    source_changes = [path for path in sorted(set(before["sourceHashes"]) | set(after["sourceHashes"]))
        if before["sourceHashes"].get(path) != after["sourceHashes"].get(path)]
    return {"schemaVersion": "participant-continuation-comparison-gf39/1", "affectsOriginalScores": False,
        "productionReadinessEvidence": False,
        "comparability": {"compatible": True, "recordedFreezeChecksPassed": True,
            "migration": deepcopy(before["migration"]), "configuration": deepcopy(before["configuration"]),
            "observedProviderModels": {"before": observed_models[0], "after": observed_models[1]},
            "observedProviderModelEqualityKnown": bool(observed_models[0] and observed_models[1]),
            "changedBusinessFiles": source_changes, "sameHarnessHashes": deepcopy(before["harnessHashes"])},
        "overall": {"before": summarize(before["turns"]), "after": summarize(after["turns"])},
        "datasets": {label: {"before": summarize([row for row in before["turns"] if row["datasetLabel"] == label]),
            "after": summarize([row for row in after["turns"] if row["datasetLabel"] == label])} for label in labels},
        "transitionCounts": {name: counts[name] for name in ("pass_to_pass", "pass_to_fail", "fail_to_pass", "fail_to_fail")},
        "transitions": transitions, "riskChangesIncludingFailToFail": risk_changes, "observedRiskRows": risks,
        "scenarioRuns": {"before": left_runs, "after": right_runs},
        "firstCallInputComparison": {"same": sum(row["allThreeSame"] is True for row in pair_hashes),
            "different": sum(row["allThreeSame"] is False for row in pair_hashes),
            "unknown": sum(row["allThreeSame"] is None for row in pair_hashes), "pairs": pair_hashes},
        "hostSummary": {"before": deepcopy(before.get("hostSummary")), "after": deepcopy(after.get("hostSummary"))},
        "limitations": ["All passed flags and gold remain those of the supplied reports; this analyzer does not rescore.",
            "First-failure and prior-failure counts describe sequence, not causal propagation.",
            "Same first-call hashes do not prove identical provider sampling conditions or establish cause.",
            "Source freeze and gold hashes validate recorded report evidence, not independent authenticity.",
            "Full semantic accuracy and unobserved token/registration data remain unknown; real IM/ranking are not tested.",
            "Summaries truncate long values; original row hashes and input reports remain the complete evidence."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if not args.output.resolve().is_relative_to(REPORT_ROOT.resolve()):
        parser.error("output_must_be_inside_delivery_reports")
    if args.output.exists():
        parser.error("refusing_to_overwrite_existing_report")
    report = analyze(json.loads(args.before.read_text(encoding="utf-8")), json.loads(args.after.read_text(encoding="utf-8")))
    report["inputs"] = {key: {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        for key, path in (("before", args.before), ("after", args.after))}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(json.dumps(report["transitionCounts"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
