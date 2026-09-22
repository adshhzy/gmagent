"""Read-only paired GF39 comparison; synthetic report adversaries, no model."""
from copy import deepcopy
import json

import pytest

from scripts.analyze_participant_continuations_gf39 import analyze, main
from scripts import analyze_participant_continuations_gf39 as analyzer


HASH = "a" * 64


def row(scene, ordinal, repeat, passed, *, entry="language"):
    return {"datasetLabel": "test", "originalId": f"{scene}:{ordinal}" + (":card" if entry == "card" else ""),
        "scenarioId": scene, "turn": ordinal, "repeat": repeat, "entry": entry,
        "text": "合成测试文字", "passed": passed, "gf39Passed": passed,
        "gf39Errors": [] if passed else ["synthetic_failure"], "errors": [] if passed else ["state_mismatch"],
        "llmCalled": entry == "language", "provider": "synthetic" if entry == "language" else None,
        "model": "synthetic-v1" if entry == "language" else None,
        "rawCreateObserved": False if entry == "language" else None,
        "rawCreateCorrect": True if entry == "language" else None,
        "rawCreationSemanticCorrect": None,
        "semanticAttemptRecords": [{"inputSha256": HASH, "instructionsSha256": HASH,
                                    "schemaSha256": HASH}] if entry == "language" else [],
        "inputTokens": 100 if entry == "language" else None,
        "outputTokens": 20 if entry == "language" else None,
        "expected": {"action": "query" if entry == "language" else "confirm"},
        "routeExpected": "handled", "stateExpected": {"displayName": "合成群"},
        "actual": {"action": "query" if entry == "language" else "confirm",
            "semanticMetrics": {"decisionAudit": {"proposedOperations": [], "effectiveOperations": []}}},
        "stateActual": {"displayName": "合成群", "pendingRequirements": []},
        "registrationAudit": {"newCalls": 0, "expected": {"newCalls": 0}, "expectedMatches": True, "calls": []}}


def fixture():
    rows = []
    for repeat in (1, 2, 3):
        rows.extend([row("unstable", 1, repeat, True), row("unstable", 2, repeat, False),
                     row("unstable", 3, repeat, False, entry="card"), row("stable", 1, repeat, True)])
    return {"schemaVersion": "participant-card-continuations-gf39/1",
        "migration": {"datasetVersion": "synthetic-v1", "manifestSha256": HASH, "sourceHashes": {"gold.json": HASH}},
        "sourceHashes": {"gmagent/synthetic.py": HASH}, "harnessHashes": {"harness.py": HASH},
        "migrationUnchangedAtEnd": True, "sourceUnchangedAtEnd": True, "harnessUnchangedAtEnd": True,
        "configuration": {"repeat": 3, "concurrency": 1, "model": "synthetic-v1", "timeoutSeconds": 3,
            "maxOutputTokens": 1024, "retryLimit": 0, "parserProtocol": "legacy"},
        "providerMode": "live", "turns": rows,
        "hostSummary": {"latencyMs": {"p95": 1234}, "tokenUsage": {"unknownTurns": 3}}}


def candidate(before):
    after = deepcopy(before)
    after["sourceHashes"]["gmagent/synthetic.py"] = "b" * 64
    for item in after["turns"]:
        if item["scenarioId"] != "unstable":
            continue
        if item["turn"] == 1:
            item.update(passed=False, gf39Passed=False, rawCreateObserved=True, rawCreateCorrect=False)
            item["gf39Errors"] = ["raw_extra_create"]
        elif item["turn"] == 2:
            item.update(passed=True, gf39Passed=True, errors=[], gf39Errors=[])
        else:
            item["registrationAudit"].update(newCalls=1, expectedMatches=False, calls=[{
                "draftId": "synthetic-draft", "projection": {"humanIds": ["wrong-person"]},
                "expectedMatches": False, "expectedMismatches": [{"field": "humanIds", "expected": ["right-person"], "actual": ["wrong-person"]}],
                "persistedMatches": True, "hasUnresolvedRequirements": False}])
    return after


def test_pairing_preserves_scores_and_finds_equal_total_regressions_and_dangerous_fail_to_fail():
    before = fixture()
    after = candidate(before)
    pristine = deepcopy((before, after))
    result = analyze(before, after)
    assert (before, after) == pristine
    assert result["affectsOriginalScores"] is False
    assert result["overall"]["before"]["passed"] == result["overall"]["after"]["passed"] == 6
    assert result["transitionCounts"] == {"pass_to_pass": 3, "pass_to_fail": 3, "fail_to_pass": 3, "fail_to_fail": 3}
    assert len(result["transitions"]) == 6
    dangerous = [r for r in result["riskChangesIncludingFailToFail"] if r["transition"] == "fail_to_fail"]
    assert len(dangerous) == 3
    assert all("actual_registration_payload_wrong" in r["afterRisks"] for r in dangerous)
    assert result["overall"]["after"]["rawCreateWrong"] == 3
    assert result["overall"]["before"]["stableScenarios"] == 1
    assert result["overall"]["after"]["stableScenarios"] == 1
    assert result["firstCallInputComparison"]["same"] == 9
    assert result["firstCallInputComparison"]["unknown"] == 3
    assert result["hostSummary"]["before"] == before["hostSummary"]
    assert result["comparability"]["changedBusinessFiles"] == ["gmagent/synthetic.py"]


def test_sequence_is_computed_from_strict_flags_not_trusted_causal_labels():
    before, after = fixture(), fixture()
    for report in (before, after):
        for item in report["turns"]:
            item.update(gf39FirstFailureId="incorrect-host-label", gf39UpstreamFailure=False)
    result = analyze(before, after)
    run = next(run for run in result["scenarioRuns"]["before"] if run["scenarioId"] == "unstable")
    assert run["firstFailureId"] == "unstable:2"
    assert result["overall"]["before"]["firstFailedTurns"] == 3
    assert result["overall"]["before"]["failedWithPriorFailure"] == 3
    assert any("not causal" in text for text in result["limitations"])


@pytest.mark.parametrize("field", ["migrationUnchangedAtEnd", "sourceUnchangedAtEnd", "harnessUnchangedAtEnd"])
def test_changed_or_missing_freeze_evidence_is_not_comparable(field):
    before, after = fixture(), fixture()
    after[field] = False
    with pytest.raises(ValueError, match="report_not_frozen"):
        analyze(before, after)


@pytest.mark.parametrize("field", ["repeat", "model", "maxOutputTokens", "parserProtocol", "retryLimit", "concurrency"])
def test_configuration_drift_rejects_comparison(field):
    before, after = fixture(), fixture()
    after["configuration"][field] = 2 if field in {"repeat", "retryLimit", "concurrency"} else "different"
    with pytest.raises(ValueError):
        analyze(before, after)


@pytest.mark.parametrize("section,field", [("migration", "manifestSha256"), ("migration", "sourceHashes"),
    ("harnessHashes", "harness.py")])
def test_gold_or_harness_pin_drift_rejects_comparison(section, field):
    before, after = fixture(), fixture()
    after[section][field] = {"gold.json": "b" * 64} if field == "sourceHashes" else "b" * 64
    with pytest.raises(ValueError, match="incomparable_reports"):
        analyze(before, after)


@pytest.mark.parametrize("field", ["expected", "stateExpected", "text", "routeExpected"])
def test_row_gold_drift_cannot_hide_behind_same_manifest_hash(field):
    before, after = fixture(), fixture()
    after["turns"][0][field] = "changed"
    with pytest.raises(ValueError, match="incomparable_turn_gold"):
        analyze(before, after)


@pytest.mark.parametrize("variant", ["duplicate", "missing", "changed_inventory"])
def test_pair_inventory_is_exact(variant):
    before, after = fixture(), fixture()
    if variant == "duplicate":
        after["turns"].append(deepcopy(after["turns"][0]))
    elif variant == "missing":
        after["turns"].pop()
    else:
        for item in after["turns"]:
            item["originalId"] = "different:" + item["originalId"]
    with pytest.raises(ValueError):
        analyze(before, after)


def test_unknown_tokens_registration_raw_output_and_first_hashes_remain_unknown():
    before, after = fixture(), fixture()
    for report in (before, after):
        for item in report["turns"]:
            item["inputTokens"] = item["outputTokens"] = None
            item["rawCreateCorrect"] = None
            item["semanticAttemptRecords"] = []
            item["registrationAudit"] = None
    result = analyze(before, after)
    summary = result["overall"]["after"]
    assert summary["tokenUsage"]["unknownCalledTurns"] == 9
    assert summary["tokenUsage"]["knownInputTokens"] is None
    assert summary["rawCreateMeasured"] == 0 and summary["rawCreateUnknownCalledTurns"] == 9
    assert summary["registrations"]["language"]["observedCalls"] is None
    assert summary["registrations"]["language"]["unknownTurns"] == 9
    assert result["firstCallInputComparison"]["unknown"] == 12


def test_first_attempt_hashes_are_not_overwritten_by_later_attempt_or_top_level_hash():
    before, after = fixture(), fixture()
    for report in (before, after):
        report["turns"][0]["semanticAttemptRecords"].append({"inputSha256": HASH,
            "instructionsSha256": HASH, "schemaSha256": HASH})
        report["turns"][0]["inputSha256"] = HASH
    after["turns"][0]["semanticAttemptRecords"][0]["inputSha256"] = "b" * 64
    result = analyze(before, after)
    assert result["firstCallInputComparison"]["different"] == 1


def test_unknown_placeholder_hashes_are_not_identical_input_evidence():
    before, after = fixture(), fixture()
    for report in (before, after):
        report["turns"][0]["semanticAttemptRecords"][0]["inputSha256"] = "unknown"
    result = analyze(before, after)
    assert result["firstCallInputComparison"]["same"] == 8
    assert result["firstCallInputComparison"]["unknown"] == 4


@pytest.mark.parametrize("missing", [False, True])
def test_unknown_call_records_are_not_observed_empty_payload_logs(missing):
    before, after = fixture(), candidate(fixture())
    audit = after["turns"][2]["registrationAudit"]
    if missing:
        audit.pop("calls")
    else:
        audit["calls"] = None
    result = analyze(before, after)
    registration = result["overall"]["after"]["registrations"]["card"]
    assert registration["observedCalls"] == 3
    assert registration["callRecordsUnknownTurns"] == 1
    assert registration["payloadComparisonsMeasured"] == 2
    assert registration["payloadComparisonsComplete"] is False


def test_invalid_call_record_is_an_explicit_validation_error():
    before, after = fixture(), fixture()
    after["turns"][0]["registrationAudit"]["calls"] = [None]
    with pytest.raises(ValueError, match="invalid_registration_call_record"):
        analyze(before, after)


def test_observed_model_difference_blocks_equal_omitted_model_overrides():
    before, after = fixture(), fixture()
    before["configuration"]["model"] = after["configuration"]["model"] = None
    after["turns"][0]["model"] = "different-effective-model"
    with pytest.raises(ValueError, match="incomparable_observed_provider_model"):
        analyze(before, after)


def test_cli_writes_only_new_report_and_never_rewrites_inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(analyzer, "REPORT_ROOT", tmp_path / "reports")
    before_path, after_path = (tmp_path / name for name in ("before.json", "after.json"))
    output_path = tmp_path / "reports/comparison.json"
    for path in (before_path, after_path):
        path.write_text(json.dumps(fixture(), ensure_ascii=False), encoding="utf-8")
    original = [path.read_bytes() for path in (before_path, after_path)]
    arguments = ["--before", str(before_path), "--after", str(after_path), "--output", str(output_path)]
    assert main(arguments) == 0
    assert [path.read_bytes() for path in (before_path, after_path)] == original
    report = json.loads(output_path.read_text(encoding="utf-8"))
    assert report["inputs"]["before"]["sha256"]
    with pytest.raises(SystemExit):
        main(arguments)


def test_cli_rejects_output_outside_reports_before_reading_or_writing(tmp_path, monkeypatch):
    monkeypatch.setattr(analyzer, "REPORT_ROOT", tmp_path / "reports")
    target = tmp_path / "group_formation_eval/unauthorized.json"
    with pytest.raises(SystemExit):
        main(["--before", str(tmp_path / "absent-before.json"), "--after", str(tmp_path / "absent-after.json"),
              "--output", str(target)])
    assert not target.exists()
