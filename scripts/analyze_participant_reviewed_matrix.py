"""Read-only analysis of pinned, separately repeated reviewed-gold reports.

This does not call a model, replay business operations, or change any score.
Missing evidence is unknown. Observed score changes are not causal estimates.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.participant_gold_revision import load_gold_dataset


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def percentile(values, fraction):
    """Linear interpolation on original observations, never average job P95s."""
    ordered = sorted(values)
    if not ordered:
        return None
    index = (len(ordered) - 1) * fraction
    lower, upper = math.floor(index), math.ceil(index)
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower), 3)


def simple_child(directory, name):
    require(isinstance(name, str) and Path(name).name == name and "/" not in name
            and "\\" not in name, "manifest must use simple child filenames")
    return directory / name


def dataset_layout(path, *, live):
    dataset = load_gold_dataset(path)
    rows, scenarios, excluded = {}, {}, []
    if dataset["schemaVersion"] == "participant-conversations-eval/1":
        layer = "continuous_stateful_replay"
        for scenario in dataset["scenarios"]:
            ids = []
            for number, turn in enumerate(scenario["turns"], 1):
                key = f"{scenario['id']}:{number}"
                require(key not in rows, "duplicate gold case id")
                rows[key] = {"id": key, "scenarioId": scenario["id"], "turn": number,
                             "text": turn["text"]}
                ids.append(key)
            scenarios[scenario["id"]] = ids
    else:
        require(dataset["schemaVersion"] == "participant-operations-eval/1", "unsupported gold schema")
        layer = "isolated_operation_compiler"
        for case in dataset["cases"]:
            if live and case.get("compilerOnly"):
                excluded.append(case["id"])
                continue
            require(case["id"] not in rows, "duplicate gold case id")
            rows[case["id"]] = {"id": case["id"], "scenarioId": None, "turn": None,
                                "text": case["text"]}
    return {"layer": layer, "rows": rows, "scenarios": scenarios, "excluded": excluded}


def validate_report(report, job, plan, layout, root, shared_harness):
    prefix = job["output"] + ": "
    dataset, config = report.get("dataset", {}), report.get("configuration", {})
    snapshot = report.get("snapshotComparison", {})
    version = plan["sourceVersions"][job["label"]]
    require(isinstance(version.get("sourceHashes"), dict) and bool(version["sourceHashes"]),
            prefix + "empty export source manifest")
    require(dataset.get("sha256") == job["goldSha256"], prefix + "gold hash mismatch")
    if dataset.get("goldRevision"):
        require(dataset["goldRevision"].get("sha256") == job["goldSha256"], prefix + "revision hash mismatch")
    require(snapshot.get("declaredSnapshotCommit") == version["commit"], prefix + "commit mismatch")
    require(snapshot.get("businessSourceHashes") == {k: v for k, v in version["sourceHashes"].items()
            if k.endswith(".py")}, prefix + "export manifest source hashes mismatch")
    require(version.get("businessFilesVerified") == len(version["sourceHashes"]), prefix + "incomplete export manifest")
    require(snapshot.get("businessSourcesUnchanged") is True
            and snapshot.get("changedBusinessFiles") == []
            and snapshot.get("businessSourceFilesWritten") is False,
            prefix + "business source changed or unobserved")
    require(report.get("experiment", {}).get("sourceUnchangedAtEnd") is True,
            prefix + "harness/runtime stability not observed")
    hashes = snapshot.get("harnessHashes")
    require(isinstance(hashes, dict) and bool(hashes), prefix + "harness hashes missing")
    for relative, expected in hashes.items():
        path = (root / relative).resolve()
        require(path.is_relative_to(root.resolve()) and path.is_file() and digest(path) == expected,
                prefix + "pinned harness content mismatch: " + relative)
    if shared_harness is not None:
        require(hashes == shared_harness, prefix + "shared harness hashes differ")
    require(config.get("timeoutSeconds") == plan["timeoutSeconds"], prefix + "timeout mismatch")
    require(config.get("repeat") == 1 and config.get("retryLimit") == 0, prefix + "job repeat/retry mismatch")
    layer = layout["layer"]
    # Conversation jobs retain the explicitly planned model even offline;
    # the isolated evaluator deliberately omits it when no model is called.
    expected_model = plan["model"] if plan.get("live") or layer == "continuous_stateful_replay" else None
    require(config.get("model") == expected_model, prefix + "configured model mismatch")
    require(snapshot.get("evaluationLayer") == layer, prefix + "evaluation layer mismatch")
    if layer == "continuous_stateful_replay":
        require(snapshot.get("actualConcurrency") == 2 and config.get("concurrency") == 2,
                prefix + "conversation concurrency mismatch")
        require(config.get("parserProtocol") == job["protocol"], prefix + "parser protocol mismatch")
        require(config.get("maxOutputTokens") == plan["maxOutputTokens"], prefix + "token budget mismatch")
        require(snapshot.get("freshStatefulReplay") is True
                and snapshot.get("actualPriorTurnStateConsumed") is True, prefix + "not stateful replay")
        require(report.get("providerMode") == ("live" if plan.get("live") else "offline"), prefix + "provider mode mismatch")
        require(dataset.get("fullScenarioCount") == len(layout["scenarios"])
                and dataset.get("selectedScenarioCount") == len(layout["scenarios"]), prefix + "scenario selection mismatch")
    else:
        require(snapshot.get("actualConcurrency") == 1, prefix + "isolated concurrency mismatch")
        require(job["protocol"] == "legacy", prefix + "isolated protocol must be legacy")
        require(config.get("maxOutputTokensOverride") == plan["maxOutputTokens"], prefix + "token budget mismatch")
        require(report.get("mode") == ("live" if plan.get("live") else "offline"), prefix + "provider mode mismatch")
        require(dataset.get("selectedCaseCount") == len(layout["rows"])
                and sorted(dataset.get("excludedCompilerOnlyCases", [])) == sorted(layout["excluded"]),
                prefix + "operation selection mismatch")
    return hashes


def usage_metrics(rows):
    called = [r for r in rows if r.get("llmCalled") is True]
    attempts, attempt_unknown, reread_unknown, rereads = [], 0, 0, 0
    first_schema_valid = first_schema_observed = reread_workflow_passed = reread_schema_valid = 0
    attempt_latency_sums, attempt_counts = [], []
    for row in called:
        records = row.get("semanticAttemptRecords")
        if isinstance(records, list) and records:
            actual = [a for a in records if a.get("llmCalled") is True]
            attempts.extend(actual)
            attempt_counts.append(len(actual))
            if actual:
                first_schema = actual[0].get("rawSchemaValid", row.get("firstPassRawSchemaValid"))
                if type(first_schema) is bool:
                    first_schema_observed += 1
                    first_schema_valid += int(first_schema)
                latencies = [a.get("latencyMs") for a in actual]
                if all(finite_number(value) and value >= 0 for value in latencies):
                    attempt_latency_sums.append(sum(latencies))
            count = row.get("semanticAttemptCount")
            if isinstance(count, int) and count > len(actual):
                attempt_unknown += count - len(actual)
            rereads += int(len(actual) > 1)
            if len(actual) > 1:
                reread_workflow_passed += int(row.get("passed") is True)
                reread_schema_valid += int(actual[-1].get("schemaValid") is True)
        elif row.get("_layer") == "isolated_operation_compiler":
            attempts.append(row)  # This protocol makes exactly one non-retrying call.
            attempt_counts.append(1)
            if type(row.get("schemaValid")) is bool:
                first_schema_observed += 1
                first_schema_valid += int(row["schemaValid"])
            if finite_number(row.get("latencyMs")) and row["latencyMs"] >= 0:
                attempt_latency_sums.append(row["latencyMs"])
        else:
            count = row.get("semanticAttemptCount")
            attempt_unknown += count if isinstance(count, int) and count > 0 else 1
            reread_unknown += 1
    known_input = known_output = input_unknown = output_unknown = 0
    for attempt in attempts:
        for field in ("inputTokens", "outputTokens"):
            value = attempt.get(field)
            observed = attempt.get("usageAvailable") is True and finite_number(value) and value >= 0
            if field == "inputTokens":
                if observed:
                    known_input += value
                else:
                    input_unknown += 1
            elif observed:
                known_output += value
            else:
                output_unknown += 1
    models = Counter((r.get("provider") or "unknown", r.get("model") or "unknown") for r in called)
    attempt_latencies = [a["latencyMs"] for a in attempts
                         if finite_number(a.get("latencyMs")) and a["latencyMs"] >= 0]
    return {"llmCalledRows": len(called), "notCalledRows": sum(r.get("llmCalled") is False for r in rows),
            "callObservationUnknownRows": sum(r.get("llmCalled") not in (True, False) for r in rows),
            "observedAttempts": len(attempts), "unknownAttemptRecords": attempt_unknown,
            "observedRereadRows": rereads, "rereadObservationUnknownRows": reread_unknown,
            "rereadFinalSchemaValidRows": reread_schema_valid,
            "rereadWorkflowPassedRows": reread_workflow_passed,
            "firstPassRawSchema": {"observed": first_schema_observed, "valid": first_schema_valid,
                "unknown": len(called) - first_schema_observed,
                "validity": first_schema_valid / first_schema_observed if first_schema_observed else None},
            "maximumObservedAttemptsPerRow": max(attempt_counts) if attempt_counts else None,
            "attemptLatencyMs": {"observed": len(attempt_latencies),
                "unknown": len(attempts) + attempt_unknown - len(attempt_latencies),
                "p50": percentile(attempt_latencies, .5), "p95": percentile(attempt_latencies, .95),
                "max": max(attempt_latencies) if attempt_latencies else None},
            "sumAttemptLatencyPerCalledRowMs": {"observed": len(attempt_latency_sums),
                "unknown": len(called) - len(attempt_latency_sums),
                "p50": percentile(attempt_latency_sums, .5), "p95": percentile(attempt_latency_sums, .95),
                "max": max(attempt_latency_sums) if attempt_latency_sums else None,
                "note": "Sum of separately observed attempt latencies, not an averaged percentile or guaranteed full request latency."},
            "observedInputTokens": known_input, "observedOutputTokens": known_output,
            "inputUsageUnknownAttempts": input_unknown + attempt_unknown,
            "outputUsageUnknownAttempts": output_unknown + attempt_unknown,
            "actualProviderModels": [{"provider": p, "model": m, "rows": n}
                                     for (p, m), n in sorted(models.items())]}


def summarize_group(key, jobs, layout, row_map, report_meta):
    label, suite, protocol = key
    repetitions = sorted(j["repetition"] for j in jobs)
    rows = list(row_map.values())
    expected = len(layout["rows"]) * len(jobs)
    unknown = expected - len(rows)
    by_case = []
    for case_id, gold in layout["rows"].items():
        case_rows = [row_map[(rep, case_id)] for rep in repetitions if (rep, case_id) in row_map]
        by_case.append({**gold, "plannedRuns": len(repetitions), "observedRuns": len(case_rows),
                        "passedRuns": sum(r["passed"] is True for r in case_rows),
                        "failedRuns": sum(r["passed"] is False for r in case_rows),
                        "unknownRuns": len(repetitions) - len(case_rows),
                        "failedRepetitions": [r["_repetition"] for r in case_rows if not r["passed"]],
                        "errors": dict(Counter(e for r in case_rows for e in r.get("errors", [])
                                               if isinstance(e, str)))} )
    trajectories = []
    for rep in repetitions:
        for scenario_id, ids in layout["scenarios"].items():
            observed = [row_map[(rep, item)] for item in ids if (rep, item) in row_map]
            failed = [r for r in observed if r["passed"] is False]
            complete = len(observed) == len(ids)
            first = min(failed, key=lambda r: r["turn"]) if failed else None
            trajectories.append({"scenarioId": scenario_id, "repetition": rep,
                "plannedTurns": len(ids), "observedTurns": len(observed), "complete": complete,
                "passed": (not failed) if complete else None,
                "firstObservedFailure": ({"id": first["id"], "turn": first["turn"],
                    "text": first["text"], "errors": first.get("errors", []),
                    "upstreamContaminated": first.get("upstreamContaminated")} if first else None)})
    stable_eligible = (layout["layer"] == "continuous_stateful_replay" and len(repetitions) >= 3)
    stable_measured = stable_eligible and not unknown
    stable_passed = (sum(all(t["passed"] is True for t in trajectories if t["scenarioId"] == scenario)
                         for scenario in layout["scenarios"]) if stable_measured else None)
    latency = [r["latencyMs"] for r in rows if finite_number(r.get("latencyMs")) and r["latencyMs"] >= 0]
    forbidden = [r for r in rows if r.get("falseMutation") or r.get("overEdit")
                 or r.get("unauthorizedPersistedMutation") or r.get("unexpectedCreation")]
    return {"label": label, "suite": suite, "protocol": protocol, "evaluationLayer": layout["layer"],
        "phases": sorted({j["phase"] for j in jobs}), "plannedRepetitions": repetitions,
        "plannedRuns": expected, "observedRuns": len(rows), "passedRuns": sum(r["passed"] is True for r in rows),
        "failedRuns": sum(r["passed"] is False for r in rows), "unknownRuns": unknown,
        "observedPassRate": sum(r["passed"] is True for r in rows) / len(rows) if rows else None,
        "complete": unknown == 0 and all(m["status"] == "observed" for m in report_meta),
        "trajectories": trajectories if layout["scenarios"] else None,
        "plannedTrajectories": len(trajectories) if layout["scenarios"] else None,
        "passedTrajectories": sum(t["passed"] is True for t in trajectories) if layout["scenarios"] else None,
        "unknownTrajectories": sum(t["passed"] is None for t in trajectories) if layout["scenarios"] else None,
        "stableConversationMetric": {"eligible": stable_eligible, "measured": stable_measured,
            "passed": stable_passed, "uniqueScenarios": len(layout["scenarios"]) if stable_eligible else None,
            "rate": stable_passed / len(layout["scenarios"]) if stable_measured and layout["scenarios"] else None,
            "reason": None if stable_measured else "requires at least three complete repetitions; isolated cases are not conversations"},
        "usage": usage_metrics(rows),
        "latencyMs": {"observedRows": len(latency), "unknownRows": expected - len(latency),
                      "p50": percentile(latency, .5), "p95": percentile(latency, .95),
                      "method": "linear interpolation of all original observed row latencies"},
        "errors": dict(Counter(e for r in rows for e in r.get("errors", []) if isinstance(e, str))),
        "upstreamFlaggedRows": sum(r.get("upstreamContaminated") is True for r in rows),
        "upstreamFlaggedFailures": sum(r.get("upstreamContaminated") is True and not r["passed"] for r in rows),
        "goldRelativeForbiddenChangeObservations": {"total": len(forbidden),
            "upstreamContaminated": sum(r.get("upstreamContaminated") is True for r in forbidden),
            "uncontaminated": sum(r.get("upstreamContaminated") is False for r in forbidden),
            "upstreamUnknown": sum(r.get("upstreamContaminated") not in (True, False) for r in forbidden),
            "warning": "Gold-relative signals, not proved authorization violations; manually check actual prior state. Upstream flags do not prove causality."},
        "cases": by_case, "jobs": report_meta,
        "excludedCompilerOnlyCases": layout["excluded"]}


def compare_groups(groups):
    index = {(g["label"], g["suite"], g["protocol"]): g for g in groups}
    comparisons = []
    for current in groups:
        if current["label"] != "current":
            continue
        for baseline in sorted({g["label"] for g in groups if g["label"] != "current"}):
            other = index.get((baseline, current["suite"], current["protocol"]))
            if other is None:
                continue
            previous = {c["id"]: c for c in other["cases"]}
            changes = {"improved": [], "regressed": [], "persistentFailure": [], "unchanged": [], "unknown": []}
            for case in current["cases"]:
                old = previous.get(case["id"])
                item = {"id": case["id"], "scenarioId": case["scenarioId"], "text": case["text"],
                        "baseline": ({k: old[k] for k in ("passedRuns", "failedRuns", "unknownRuns", "plannedRuns")}
                                     if old else None),
                        "current": {k: case[k] for k in ("passedRuns", "failedRuns", "unknownRuns", "plannedRuns")}}
                if old is None or old["unknownRuns"] or case["unknownRuns"] or old["plannedRuns"] != case["plannedRuns"]:
                    kind = "unknown"
                else:
                    delta = case["passedRuns"] - old["passedRuns"]
                    item["passCountDelta"] = delta
                    kind = "improved" if delta > 0 else "regressed" if delta < 0 else "persistentFailure" if case["passedRuns"] == 0 else "unchanged"
                changes[kind].append(item)
            comparisons.append({"suite": current["suite"], "protocol": current["protocol"],
                "baseline": baseline, "candidate": "current", "observationalNotCausal": True,
                "caseCounts": {k: len(v) for k, v in changes.items()}, **changes})
    return comparisons


def analyze(plan_path, *, allow_partial=False):
    plan_path = Path(plan_path).resolve()
    root, report_dir = plan_path.parent.parent, plan_path.parent
    plan = read_json(plan_path)
    require(plan.get("schemaVersion") == "participant-reviewed-matrix-plan/1", "unsupported matrix plan")
    jobs = plan.get("plan", [])
    require(bool(jobs), "empty matrix plan")
    if plan.get("wrapperSha256"):
        require(digest(root / "scripts/run_participant_reviewed_snapshot.py") == plan["wrapperSha256"], "wrapper hash mismatch")
    seen, outputs, grouped, layouts, suite_hashes = set(), set(), defaultdict(list), {}, {}
    for job in jobs:
        key = (job["label"], job["suite"], job["protocol"])
        identity = (*key, job["repetition"])
        require(identity not in seen and job["output"] not in outputs, "duplicate job/repetition/output")
        require(isinstance(job["repetition"], int) and job["repetition"] > 0, "invalid plan repetition")
        seen.add(identity)
        outputs.add(job["output"])
        require(job["label"] in plan["sourceVersions"], "unknown source version")
        path = simple_child(root / "group_formation_eval", job["file"])
        require(digest(path) == job["goldSha256"], "manifest gold content hash mismatch")
        if job["suite"] in suite_hashes:
            require(suite_hashes[job["suite"]] == job["goldSha256"], "same suite has different new gold hashes")
        suite_hashes[job["suite"]] = job["goldSha256"]
        if job["file"] not in layouts:
            layouts[job["file"]] = dataset_layout(path, live=plan.get("live", False))
        grouped[key].append(job)
    for group_jobs in grouped.values():
        require(len({j["file"] for j in group_jobs}) == 1, "one group must use the same gold file")
        if any(j["phase"] == "primary" for j in group_jobs):
            require({j["repetition"] for j in group_jobs} == {1, 2, 3}, "primary plan is missing or adds a repetition")
    shared_harness, groups, missing_reports, input_hashes = None, [], [], {}
    for key, group_jobs in grouped.items():
        layout = layouts[group_jobs[0]["file"]]
        row_map, metadata = {}, []
        for job in group_jobs:
            path = simple_child(report_dir, job["output"])
            if not path.is_file():
                if not allow_partial:
                    raise ValueError("missing report: " + job["output"])
                missing_reports.append(job["output"])
                metadata.append({"output": job["output"], "repetition": job["repetition"], "status": "unknown_missing_report"})
                continue
            report = read_json(path)
            shared_harness = validate_report(report, job, plan, layout, root, shared_harness)
            input_hashes[job["output"]] = digest(path)
            rows = report.get("turns" if layout["scenarios"] else "cases", [])
            row_ids = set()
            for raw in rows:
                case_id = raw.get("id")
                require(case_id in layout["rows"] and case_id not in row_ids, "duplicate or unknown report row")
                require(raw.get("repeat") == 1, "report repeat must be one; real repetition comes from plan")
                require(type(raw.get("passed")) is bool, "unobserved pass/fail must not be coerced")
                require(raw.get("text") == layout["rows"][case_id]["text"], "row text differs from gold")
                if layout["scenarios"]:
                    gold = layout["rows"][case_id]
                    require(raw.get("scenarioId") == gold["scenarioId"] and raw.get("turn") == gold["turn"], "row scenario/turn mismatch")
                row_ids.add(case_id)
                row = {**raw, "_repetition": job["repetition"], "_layer": layout["layer"]}
                if not layout["scenarios"]:
                    row["errors"] = [raw["errorCategory"]] if raw.get("errorCategory") else []
                row_map[(job["repetition"], case_id)] = row
            skipped = report.get("skippedScenarios", [])
            skipped_ids = {s["id"] for s in skipped}
            require(skipped_ids <= set(layout["scenarios"]), "unknown skipped scenario")
            missing = set(layout["rows"]) - row_ids
            declared_skipped = {item for scenario in skipped_ids for item in layout["scenarios"][scenario]}
            require(not (declared_skipped & row_ids), "skipped scenario also has executed rows")
            undeclared_missing = missing - declared_skipped
            if undeclared_missing and not allow_partial:
                raise ValueError("report missing rows: " + ",".join(sorted(undeclared_missing)))
            metadata.append({"output": job["output"], "sha256": input_hashes[job["output"]],
                "repetition": job["repetition"], "status": "observed" if not undeclared_missing else "unknown_missing_rows",
                "missingRowIds": sorted(missing), "skippedScenarios": skipped})
        groups.append(summarize_group(key, group_jobs, layout, row_map, metadata))
    return {"schemaVersion": "participant-reviewed-matrix-analysis/1",
        "analyzedAt": datetime.now(timezone.utc).isoformat(), "plan": plan_path.name,
        "planSha256": digest(plan_path), "inputReportHashes": input_hashes,
        "overallComplete": not missing_reports and all(g["complete"] for g in groups),
        "allPlannedReportsPresent": not missing_reports, "missingReports": missing_reports,
        "validatedObservedReports": len(input_hashes), "plannedReports": len(jobs),
        "goldHashesBySuite": suite_hashes, "sharedHarnessHashes": shared_harness,
        "sourceCommits": {k: v["commit"] for k, v in plan["sourceVersions"].items()},
        "groups": groups, "comparisons": compare_groups(groups),
        "limitations": ["Fresh supplied reports only; no historical-record rescoring or model calls by this analyzer.",
            "Unknown rows are neither passes nor failures. Unsupported declared scenarios remain unmeasured.",
            "Suites/protocols/layers are separate; no pooled independent-sample accuracy is computed.",
            "One repetition cannot establish stability. Repetitions use manifest repetition, not each child report's repeat=1.",
            "Pass-count changes are observational, not causal. Upstream flags are not causal proof.",
            "The configured 3-second timeout is not an equal total budget across versions: older snapshots may grant about 3 seconds per attempt (about 6 total), current shares about 3 seconds across attempts. Reread exhaustion is not automatically a provider outage.",
            "Gold-relative forbidden-change flags require actual-prior-state review before being called authorization violations.",
            "The legacy report scoring prose is not used as a contract; explicit gold hashes and pinned harness define this comparison.",
            "Synthetic recommendations/Mock registration, not actual IM or commercial acceptance."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--allow-partial", action="store_true")
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        require(output.parent == args.plan.resolve().parent and output.suffix == ".json", "output must be a new JSON beside plan")
        require(not output.exists(), "refusing to overwrite historical report")
        result = analyze(args.plan, allow_partial=args.allow_partial)
        with output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps({"output": str(output), "overallComplete": result["overallComplete"],
                      "validatedObservedReports": result["validatedObservedReports"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
