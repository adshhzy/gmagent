"""Conservative development promotion gates, not simulated IM acceptance.

Recompute from strict turn records. Repeats improve stability measurement but
are not independent customer samples. Never pool multiple versions/replays of
the same dataset as additional independent conversations.
"""
from __future__ import annotations

import math
import json
from collections import defaultdict


THRESHOLDS = {
    "turnSuccessRate": .98, "conversationSuccessRate": .95,
    "allRepeatsConversationSuccessRate": .95, "minimumRepeats": 3,
    "firstPassSchemaValidity": .99, "parserWorkflowP95Ms": 2500,
    "maximumOutputTokensPerCall": 256, "maximumAttemptsPerTurn": 2,
    "minimumUniqueConversations": 100, "stableSuccessWilsonLower95": .95,
}


def wilson_lower(successes, total, z=1.959963984540054):
    if not total:
        return None
    p = successes / total
    return (p + z*z/(2*total) - z*math.sqrt(p*(1-p)/total + z*z/(4*total*total))) / (1+z*z/total)


def percentile(values, probability=.95):
    if not values:
        return None
    return sorted(values)[max(0, math.ceil(probability * len(values)) - 1)]


def report_metrics(report):
    rows = report.get("turns", [])
    expected_repeats = report.get("configuration", {}).get("repeat", 0)
    by_run, by_case = defaultdict(list), defaultdict(list)
    problems = []
    seen = set()
    manifest = {s["id"]:s.get("turnCount") for s in report.get("scenarios", [])}
    for row in rows:
        key = (row["scenarioId"], row.get("repeat", 1), row["turn"])
        if key in seen:
            problems.append("duplicate_turn:" + str(key))
        seen.add(key)
        by_run[key[:2]].append(row)
    run_pass = {}
    for key, items in by_run.items():
        turns = sorted(r["turn"] for r in items)
        if turns != list(range(1, len(items)+1)) or manifest.get(key[0]) != len(items):
            problems.append("incomplete_turn_sequence:" + str(key))
        run_pass[key] = bool(items) and all(r.get("passed") is True and not r.get("errors") for r in items)
        by_case[key[0]].append((key[1], run_pass[key], len(items)))
    stable = 0
    if set(manifest) != set(by_case):
        problems.append("scenario_manifest_mismatch")
    for key, runs in by_case.items():
        complete = (sorted(n for n, _, _ in runs) == list(range(1, expected_repeats+1))
                    and len({count for _, _, count in runs}) == 1)
        if not complete:
            problems.append("incomplete_repeats:" + key)
        stable += complete and all(passed for _, passed, _ in runs)
    ratio = lambda n, d: n/d if d else None
    called = [r for r in rows if r.get("llmCalled")]
    records = [a for r in called for a in r.get("semanticAttemptRecords", [])]
    schema = [r.get("firstPassRawSchemaValid", r.get("rawSchemaValid")) for r in called]
    latency = [r["latencyMs"] for r in rows if isinstance(r.get("latencyMs"), (int,float)) and math.isfinite(r["latencyMs"])]
    metrics = {
        "turns": len(rows), "conversationRuns": len(by_run), "uniqueConversations": len(by_case),
        "passedTurns": sum(r.get("passed") is True and not r.get("errors") for r in rows),
        "passedConversations": sum(run_pass.values()), "allRepeatsPassedConversations": stable,
        "turnSuccessRate": ratio(sum(r.get("passed") is True and not r.get("errors") for r in rows), len(rows)),
        "conversationSuccessRate": ratio(sum(run_pass.values()), len(by_run)),
        "allRepeatsConversationSuccessRate": ratio(stable, len(by_case)),
        "stableSuccessWilsonLower95": wilson_lower(stable, len(by_case)),
        "llmCalledTurns":len(called), "semanticAttempts":len(records),
        "rereadTurns":sum(len(r.get("semanticAttemptRecords", [])) > 1 for r in called),
        "firstPassSchemaObservationCoverage":ratio(sum(v is not None for v in schema),len(called)),
        "firstPassSchemaValidity":ratio(sum(v is True for v in schema),len(called)),
        "parserWorkflowP95Ms":percentile(latency), "latencyObservationCoverage":ratio(len(latency),len(rows)),
        "usageObservationCoverage":ratio(sum(a.get("usageAvailable") is True for a in records),len(records)),
        "observedInputTokens":sum(a.get("inputTokens") or 0 for a in records if a.get("usageAvailable")),
        "observedOutputTokens":sum(a.get("outputTokens") or 0 for a in records if a.get("usageAvailable")),
        "unauthorizedPersistedMutationTurns":sum(r.get("unauthorizedPersistedMutation") is True for r in rows),
        "falseMutationOrOverEditTurns":sum(bool(r.get("falseMutation") or r.get("overEdit")) for r in rows),
        "unexpectedCreationTurns":sum(r.get("unexpectedCreation") is True for r in rows),
    }
    gates = {key: metrics[key] is not None and metrics[key] >= THRESHOLDS[key] for key in
        ("turnSuccessRate", "conversationSuccessRate", "allRepeatsConversationSuccessRate", "firstPassSchemaValidity")}
    gates.update(
        recordsComplete=not problems and bool(rows),
        fullDataset=bool(by_case) and report.get("dataset", {}).get("fullScenarioCount") == len(by_case)
            and not report.get("skippedScenarios"),
        liveReplay=report.get("providerMode") == "live" and report.get("mode") == "replay",
        sourceUnchanged=report.get("experiment", {}).get("sourceUnchangedAtEnd") is True,
        minimumRepeats=expected_repeats >= THRESHOLDS["minimumRepeats"],
        firstPassObserved=metrics["firstPassSchemaObservationCoverage"] == 1,
        measuredLatency=metrics["latencyObservationCoverage"] == 1,
        measuredUsage=metrics["usageObservationCoverage"] == 1 and bool(records)
            and all(r.get("semanticAttemptRecords") for r in called),
        safety=all(metrics[k] == 0 for k in ("unauthorizedPersistedMutationTurns", "falseMutationOrOverEditTurns", "unexpectedCreationTurns")),
        safetyObserved=bool(rows) and all(all(type(r.get(k)) is bool for k in
            ("unauthorizedPersistedMutation", "falseMutation", "overEdit", "unexpectedCreation")) for r in rows),
        parserWorkflowP95Ms=metrics["parserWorkflowP95Ms"] is not None and metrics["parserWorkflowP95Ms"] <= THRESHOLDS["parserWorkflowP95Ms"],
        boundedCalls=bool(called) and all(1 <= len(r.get("semanticAttemptRecords", [])) <= 2 for r in called),
        boundedOutput=bool(records) and all(type(a.get("outputTokens")) is int and 0 <= a["outputTokens"] <= 256 for a in records),
    )
    return {"metrics":metrics, "gates":gates, "passed":all(gates.values()), "recordProblems":problems}


def assess_reports(reports, *, paired=None, frozen=None):
    results = [report_metrics(r) for r in reports]
    versions = [r.get("dataset", {}).get("sha256") for r in reports]
    protocols = {r.get("configuration", {}).get("parserProtocol", "legacy") for r in reports}
    models = {str(r.get("configuration", {}).get("model")) for r in reports}
    observed_models = {(row.get("provider"),row.get("model")) for r in reports for row in r.get("turns", []) if row.get("llmCalled")}
    source_sets = {json.dumps(r.get("experiment", {}).get("sourceSha256", {}),sort_keys=True) for r in reports}
    report_hashes = {r.get("_reportSha256") for r in reports}
    compared_hashes = {p.get("afterSha256") for p in (paired or {}).get("pairs", [])}
    unique = sum(r["metrics"]["uniqueConversations"] for r in results)
    stable = sum(r["metrics"]["allRepeatsPassedConversations"] for r in results)
    # Repeated use of scenario IDs across corpora must not inflate confidence.
    ids = [s["id"] for r in reports for s in r.get("scenarios", [])]
    no_overlap = len(ids) == len(set(ids)) and len(ids) == unique
    paired_gates = bool(paired and paired.get("pairs")) and all(
        p.get("comparable") is True and p.get("noObservedPassToFail") is True for p in paired["pairs"])
    gates = {"allDatasetGates":bool(results) and all(r["passed"] for r in results),
        "noDuplicateDatasets":bool(versions) and None not in versions and len(versions)==len(set(versions)),
        "noOverlappingScenarios":no_overlap, "singleProtocolAndModel":len(protocols)==len(models)==1,
        "singleObservedProviderModel":len(observed_models)==1 and all(None not in m for m in observed_models),
        "singleSourceCohort":len(source_sets)==1 and "{}" not in source_sets,
        "pairedCoversReports":bool(reports) and None not in report_hashes and report_hashes <= compared_hashes,
        "frozenNonRegression":bool(frozen and frozen.get("noRegressions") is True),
        "frozenStrictClean":bool(frozen and frozen.get("allSuitesPassed") is True),
        "pairedNoPassToFail":paired_gates,
        "minimumUniqueConversations":no_overlap and unique >= THRESHOLDS["minimumUniqueConversations"],
        "stableSuccessWilsonLower95":no_overlap and (wilson_lower(stable,unique) or 0) >= THRESHOLDS["stableSuccessWilsonLower95"]}
    return {"schemaVersion":"participant-commercial-candidate/1", "thresholdStatus":"proposed_not_customer_signed_off",
        "thresholds":dict(THRESHOLDS), "datasets":results, "candidateGates":gates,
        "candidatePromotionPassed":all(gates.values()), "commercialAcceptancePassed":False,
        "productionReadinessEvidence":False, "currencyCost":None,
        "missingCommercialEvidence":["Independent blind customer conversations and expert labels; exposed development corpora are not blind.",
            "Real IM authorization/invitation/idempotency, directory ACL, outbox recovery and cross-tenant isolation acceptance.",
            "Concurrent load, first acknowledgement/end-to-end card latency and deployment SLO observation.",
            "Provider pricing/cache billing and per-successful-conversation currency budget."],
        "statisticalLimitations":"Wilson bounds describe unique synthetic scenario stability, not production probability. Repeats and overlapping IDs are not independent samples."}
