"""Synthetic report tests: no model, database, or production conversation."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts.analyze_participant_reviewed_matrix import analyze, digest, main, usage_metrics


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def matrix(tmp_path, *, repetitions=3, labels=("faithful_best", "current"), operation=False):
    reports, corpus = tmp_path / "reports", tmp_path / "group_formation_eval"
    helper = tmp_path / "scripts/helper.py"
    helper.parent.mkdir()
    helper.write_text("# pinned synthetic reporting helper\n", encoding="utf-8")
    hashes = {"scripts/helper.py": digest(helper)}
    if operation:
        gold = {"schemaVersion": "participant-operations-eval/1", "cases": [
            {"id": "query", "text": "看看名单", "expected": {}},
            {"id": "compiler_only", "text": "固定提案", "compilerOnly": True, "expected": {}}]}
        gold_rows = [("query", "看看名单", None, None)]
    else:
        gold = {"schemaVersion": "participant-conversations-eval/1", "scenarios": [
            {"id": "dialogue", "turns": [{"text": "建个群", "expected": {}},
                                           {"text": "加入两个人", "expected": {}}]}]}
        gold_rows = [("dialogue:1", "建个群", "dialogue", 1),
                     ("dialogue:2", "加入两个人", "dialogue", 2)]
    write(corpus / "gold.json", gold)
    plan = {"schemaVersion": "participant-reviewed-matrix-plan/1", "live": True,
            "model": "deepseek:synthetic", "timeoutSeconds": 3, "maxOutputTokens": 256,
            "sourceVersions": {label: {"commit": label + "-commit", "businessFilesVerified": 2,
                "sourceHashes": {"gmagent/example.py": label + "-source", "gmagent/schema.json": "schema"}}
                for label in labels}, "plan": []}
    for label in labels:
        for rep in range(1, repetitions + 1):
            name = f"{label}_{rep}.json"
            job = {"label": label, "suite": "operations" if operation else "core",
                   "protocol": "legacy" if operation else "typed_repair", "file": "gold.json",
                   "repetition": rep, "phase": "primary" if repetitions == 3 and not operation else "extended",
                   "output": name, "goldSha256": digest(corpus / "gold.json")}
            plan["plan"].append(job)
            config = {"model": plan["model"], "timeoutSeconds": 3, "retryLimit": 0, "repeat": 1}
            if operation:
                config["maxOutputTokensOverride"] = 256
                selection = {"selectedCaseCount": 1, "excludedCompilerOnlyCases": ["compiler_only"]}
            else:
                config.update(maxOutputTokens=256, parserProtocol="typed_repair", concurrency=2)
                selection = {"fullScenarioCount": 1, "selectedScenarioCount": 1}
            rows = []
            for key, text, scenario, turn in gold_rows:
                row = {"id": key, "text": text, "repeat": 1, "passed": True,
                       "llmCalled": True, "latencyMs": 10 * rep, "provider": "deepseek", "model": "synthetic",
                       "inputTokens": 100, "outputTokens": 5, "usageAvailable": True,
                       "upstreamContaminated": False, "errors": []}
                if not operation:
                    row.update(scenarioId=scenario, turn=turn, semanticAttemptCount=1,
                        semanticAttemptRecords=[{"llmCalled": True, "inputTokens": 100,
                                                 "outputTokens": 5, "usageAvailable": True}])
                rows.append(row)
            report = {"dataset": {"sha256": job["goldSha256"], **selection}, "configuration": config,
                "experiment": {"sourceUnchangedAtEnd": True}, "mode": "live" if operation else "replay",
                "providerMode": "live", "cases" if operation else "turns": rows,
                "snapshotComparison": {"declaredSnapshotCommit": label + "-commit",
                    "businessSourceHashes": {"gmagent/example.py": label + "-source"},
                    "businessSourcesUnchanged": True, "changedBusinessFiles": [],
                    "businessSourceFilesWritten": False, "harnessHashes": hashes,
                    "freshStatefulReplay": not operation, "actualPriorTurnStateConsumed": not operation,
                    "actualConcurrency": 1 if operation else 2,
                    "evaluationLayer": "isolated_operation_compiler" if operation else "continuous_stateful_replay"}}
            write(reports / name, report)
    path = reports / "plan.json"
    write(path, plan)
    return path


def change_report(plan_path, name, edit):
    path = plan_path.parent / name
    report = json.loads(path.read_text(encoding="utf-8"))
    edit(report)
    write(path, report)


def test_repetition_comes_from_plan_and_complete_trajectories(tmp_path):
    path = matrix(tmp_path)
    result = analyze(path)
    assert result["overallComplete"] is True
    group = result["groups"][0]
    assert group["plannedRepetitions"] == [1, 2, 3]
    assert group["passedRuns"] == 6
    assert group["passedTrajectories"] == 3
    assert group["stableConversationMetric"]["rate"] == 1
    assert [t["repetition"] for t in group["trajectories"]] == [1, 2, 3]
    assert group["latencyMs"]["p95"] == 30


def test_missing_report_requires_opt_in_and_is_unknown_not_failure(tmp_path):
    path = matrix(tmp_path)
    (path.parent / "current_2.json").unlink()
    with pytest.raises(ValueError, match="missing report"):
        analyze(path)
    result = analyze(path, allow_partial=True)
    current = next(g for g in result["groups"] if g["label"] == "current")
    assert result["overallComplete"] is False
    assert current["unknownRuns"] == 2 and current["failedRuns"] == 0
    assert current["unknownTrajectories"] == 1
    assert current["stableConversationMetric"]["rate"] is None
    assert len(result["comparisons"][0]["unknown"]) == 2


def test_primary_plan_missing_repeat_is_rejected_even_partial(tmp_path):
    path = matrix(tmp_path)
    plan = json.loads(path.read_text())
    plan["plan"].pop()
    write(path, plan)
    with pytest.raises(ValueError, match="primary plan"):
        analyze(path, allow_partial=True)


def test_duplicate_plan_repeat_rejected(tmp_path):
    path = matrix(tmp_path)
    plan = json.loads(path.read_text())
    plan["plan"].append(deepcopy(plan["plan"][0]))
    write(path, plan)
    with pytest.raises(ValueError, match="duplicate job"):
        analyze(path)


@pytest.mark.parametrize("edit,match", [
    (lambda r: r["dataset"].update(sha256="different"), "gold hash"),
    (lambda r: r["configuration"].update(timeoutSeconds=4), "timeout"),
    (lambda r: r["configuration"].update(maxOutputTokens=512), "token budget"),
    (lambda r: r["configuration"].update(parserProtocol="legacy"), "protocol"),
    (lambda r: r["configuration"].update(repeat=3), "job repeat"),
    (lambda r: r["configuration"].update(model="another-model"), "model"),
    (lambda r: r["configuration"].update(concurrency=1), "concurrency"),
    (lambda r: r["snapshotComparison"].update(actualConcurrency=1), "concurrency"),
    (lambda r: r["snapshotComparison"].update(businessSourceHashes={}), "manifest source hashes"),
    (lambda r: r["snapshotComparison"].update(businessSourcesUnchanged=False), "business source"),
    (lambda r: r["snapshotComparison"].update(changedBusinessFiles=["x"]), "business source"),
    (lambda r: r["snapshotComparison"].update(harnessHashes={"scripts/helper.py": "wrong"}), "harness"),
    (lambda r: r["experiment"].update(sourceUnchangedAtEnd=False), "stability"),
    (lambda r: r["turns"][0].update(repeat=2), "repeat must be one"),
    (lambda r: r["turns"][0].update(text="changed"), "text differs"),
    (lambda r: r["turns"].append(deepcopy(r["turns"][0])), "duplicate or unknown"),
])
def test_integrity_failures_cannot_be_bypassed_by_partial(tmp_path, edit, match):
    path = matrix(tmp_path)
    change_report(path, "current_1.json", edit)
    with pytest.raises(ValueError, match=match):
        analyze(path, allow_partial=True)


def test_missing_row_is_unknown_not_silently_reduced_denominator(tmp_path):
    path = matrix(tmp_path)
    change_report(path, "current_1.json", lambda r: r["turns"].pop())
    with pytest.raises(ValueError, match="missing rows"):
        analyze(path)
    result = analyze(path, allow_partial=True)
    current = result["groups"][1]
    assert current["unknownRuns"] == 1
    assert result["overallComplete"] is False


def test_explicit_unsupported_scenario_is_unmeasured_not_passed(tmp_path):
    path = matrix(tmp_path, repetitions=1)
    def skip(report):
        report["turns"] = []
        report["skippedScenarios"] = [{"id": "dialogue", "reason": "unsupported_capability"}]
    change_report(path, "current_1.json", skip)
    result = analyze(path)
    current = result["groups"][1]
    assert result["allPlannedReportsPresent"] is True
    assert result["overallComplete"] is False
    assert current["unknownRuns"] == 2
    assert current["passedRuns"] == 0 and current["failedRuns"] == 0


def test_harness_content_equal_but_report_hash_set_different_is_rejected(tmp_path):
    path = matrix(tmp_path)
    helper = tmp_path / "scripts/extra_helper.py"
    helper.write_text("# extra\n", encoding="utf-8")
    change_report(path, "current_1.json", lambda r: r["snapshotComparison"]["harnessHashes"].update(
        {"scripts/extra_helper.py": digest(helper)}))
    with pytest.raises(ValueError, match="shared harness hashes differ"):
        analyze(path)


def test_manifest_hash_is_not_replaced_by_unchanged_runtime_claim(tmp_path):
    path = matrix(tmp_path)
    plan = json.loads(path.read_text())
    plan["sourceVersions"]["current"]["sourceHashes"]["gmagent/example.py"] = "wrong_export"
    write(path, plan)
    with pytest.raises(ValueError, match="export manifest source hashes mismatch"):
        analyze(path)


def test_extended_once_cannot_be_called_stable(tmp_path):
    result = analyze(matrix(tmp_path, repetitions=1))
    for group in result["groups"]:
        assert group["passedTrajectories"] == 1
        assert group["stableConversationMetric"]["eligible"] is False
        assert group["stableConversationMetric"]["rate"] is None


def test_isolated_operations_have_no_trajectory_or_stability_claim(tmp_path):
    result = analyze(matrix(tmp_path, repetitions=1, operation=True))
    for group in result["groups"]:
        assert group["trajectories"] is None
        assert group["passedTrajectories"] is None
        assert group["stableConversationMetric"]["eligible"] is False
        assert group["excludedCompilerOnlyCases"] == ["compiler_only"]
        assert group["usage"]["observedAttempts"] == 1
        assert group["usage"]["observedInputTokens"] == 100


def test_offline_conversation_retains_explicit_planned_model_without_calls(tmp_path):
    path = matrix(tmp_path, repetitions=1)
    plan = json.loads(path.read_text())
    plan["live"] = False
    write(path, plan)
    for label in ("faithful_best", "current"):
        def make_offline(report):
            report["providerMode"] = "offline"
            assert report["configuration"]["model"] == plan["model"]
            for row in report["turns"]:
                row.update(llmCalled=False, semanticAttemptRecords=[], semanticAttemptCount=0,
                           provider="offline", model=None, inputTokens=None, outputTokens=None,
                           usageAvailable=False)
        change_report(path, label + "_1.json", make_offline)
    result = analyze(path)
    assert result["overallComplete"] is True
    for group in result["groups"]:
        assert group["usage"]["llmCalledRows"] == 0
        assert group["usage"]["observedAttempts"] == 0
        assert group["usage"]["actualProviderModels"] == []


def test_isolated_operation_actual_concurrency_is_one(tmp_path):
    path = matrix(tmp_path, repetitions=1, operation=True)
    change_report(path, "current_1.json", lambda r: r["snapshotComparison"].update(actualConcurrency=2))
    with pytest.raises(ValueError, match="isolated concurrency mismatch"):
        analyze(path)


def test_case_gains_losses_and_first_failure_are_observational(tmp_path):
    path = matrix(tmp_path, labels=("historical_peak", "faithful_best", "current"))
    for rep in (1, 2, 3):
        change_report(path, f"faithful_best_{rep}.json", lambda r: r["turns"][0].update(
            passed=False, errors=["route_mismatch"]))
        change_report(path, f"historical_peak_{rep}.json", lambda r: r["turns"][1].update(
            passed=False, errors=["state_mismatch"]))
        change_report(path, f"current_{rep}.json", lambda r: r["turns"][1].update(
            passed=False, errors=["state_mismatch"], upstreamContaminated=True,
            falseMutation=True, overEdit=True))
    result = analyze(path)
    comparisons = {c["baseline"]: c for c in result["comparisons"]}
    assert comparisons["faithful_best"]["improved"][0]["text"] == "建个群"
    assert comparisons["faithful_best"]["regressed"][0]["passCountDelta"] == -3
    assert comparisons["historical_peak"]["persistentFailure"][0]["id"] == "dialogue:2"
    assert all(c["observationalNotCausal"] for c in comparisons.values())
    current = result["groups"][-1]
    assert current["goldRelativeForbiddenChangeObservations"]["upstreamContaminated"] == 3
    assert current["trajectories"][0]["firstObservedFailure"]["turn"] == 2


def test_unknown_usage_placeholder_is_not_zero_cost_and_rereads_not_double_counted():
    rows = [{"llmCalled": True, "semanticAttemptCount": 2, "semanticAttemptRecords": [
        {"llmCalled": True, "inputTokens": 100, "outputTokens": 8, "usageAvailable": True},
        {"llmCalled": True, "inputTokens": 0, "outputTokens": 0, "usageAvailable": False}],
        "inputTokens": 100, "outputTokens": 8, "provider": "deepseek", "model": "synthetic"},
        {"llmCalled": False}, {"llmCalled": True, "semanticAttemptCount": 1}]
    metrics = usage_metrics(rows)
    assert metrics["observedInputTokens"] == 100
    assert metrics["observedOutputTokens"] == 8
    assert metrics["inputUsageUnknownAttempts"] == 2
    assert metrics["observedRereadRows"] == 1
    assert metrics["rereadObservationUnknownRows"] == 1
    assert metrics["notCalledRows"] == 1


def test_first_schema_and_attempt_sums_do_not_claim_semantic_success():
    rows = [{"llmCalled": True, "passed": False, "semanticAttemptCount": 2,
        "semanticAttemptRecords": [
            {"llmCalled": True, "rawSchemaValid": False, "schemaValid": False, "latencyMs": 1797},
            {"llmCalled": True, "rawSchemaValid": True, "schemaValid": True, "latencyMs": 1219}]}]
    result = usage_metrics(rows)
    assert result["firstPassRawSchema"]["validity"] == 0
    assert result["rereadFinalSchemaValidRows"] == 1
    assert result["rereadWorkflowPassedRows"] == 0
    assert result["sumAttemptLatencyPerCalledRowMs"]["max"] == 3016
    assert result["maximumObservedAttemptsPerRow"] == 2


def test_output_is_exclusive_and_cannot_leave_report_directory(tmp_path):
    path = matrix(tmp_path)
    output = path.parent / "analysis.json"
    assert main(["--plan", str(path), "--output", str(output)]) == 0
    before = output.read_bytes()
    with pytest.raises(SystemExit):
        main(["--plan", str(path), "--output", str(output)])
    assert output.read_bytes() == before
    with pytest.raises(SystemExit):
        main(["--plan", str(path), "--output", str(tmp_path / "elsewhere.json")])


def test_explicit_paired_baseline_label_is_compared_not_silently_omitted(tmp_path):
    path = matrix(tmp_path, labels=("baseline", "current"))
    result = analyze(path)
    assert len(result["comparisons"]) == 1
    assert result["comparisons"][0]["baseline"] == "baseline"
    assert result["comparisons"][0]["candidate"] == "current"
