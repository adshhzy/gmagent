"""Diagnostic reports must not convert compiler projections into model intent."""
from copy import deepcopy
import json

import pytest

from scripts.analyze_participant_regression_transitions import (
    HASH_FIELDS, INPUT_SCHEMA, analyze_files, analyze_reports, main,
)


def _row(turn=1, *, scenario="synthetic", repeat=1, passed=True, **updates):
    row = {"scenarioId": scenario, "turn": turn, "id": f"{scenario}:{turn}", "repeat": repeat,
           "text": "合成查询", "expected": {"action": "query", "mutationAllowed": False},
           "expectedReaction": "保持名单，仅查询", "stateExpected": {"humanIds": ["owner", "member-a", "member-b"]},
           "routeExpected": "handled", "routeActual": "handled", "routeCorrect": True,
           "actual": {"action": "query", "semanticMetrics": {}},
           "stateActual": {"humanIds": ["owner", "member-a", "member-b"]},
           "passed": passed, "operationPassed": passed, "statePassed": True, "routePassed": True,
           "errors": [] if passed else ["operation_mismatch"],
           "mismatches": [] if passed else [{"field": "action", "actual": "ignore", "expected": ["query"]}],
           "stateMismatches": [], "semanticAttemptRecords": [], "llmCalled": False,
           "persistedFieldsChanged": [], "businessFieldsChanged": []}
    row.update(updates)
    return row


def _report(*rows):
    return {"schemaVersion": INPUT_SCHEMA, "dataset": {"sha256": "1" * 64, "provenance": "synthetic_unit_fixture"},
            "scoring": {"primaryMetrics": "unchanged-fixture/1"}, "summary": {"passed": sum(r["passed"] for r in rows)},
            "turns": list(rows), "skippedScenarios": []}


def _attempt(mode="preserve", **updates):
    proposal = {"route": "related", "draft": 1, "ask": None,
                "ops": [{"op": "members", "target": "human", "mode": mode,
                         "value": ["member-a"], "evidence": "保留成员甲"}]}
    attempt = {"llmCalled": True, "rawOutput": json.dumps(proposal, ensure_ascii=False),
               "rawOutputTruncated": False, "operationOutput": proposal,
               **{field: "a" * 64 for field in HASH_FIELDS}}
    attempt.update(updates)
    return attempt


def test_pairs_preserve_scores_and_separate_first_from_later_without_causal_claims():
    before = _report(_row(), _row(2), _row(3, passed=False), _row(4, passed=False))
    after = _report(_row(passed=False), _row(2, passed=False, operationPassed=True),
                    _row(3), _row(4, passed=False))
    originals = deepcopy((before, after))
    result = analyze_reports(before, after)
    assert result["summary"]["transitions"] == {"pass_pass": 0, "pass_fail": 2, "fail_pass": 1, "fail_fail": 1}
    assert result["summary"]["regressions"]["firstFailure"] == 1
    assert result["summary"]["regressions"]["afterPriorFailure"] == 1
    assert result["pairs"][1]["candidate"]["history"]["priorFailureTurns"] == [1]
    assert result["pairs"][1]["candidate"]["originalScores"]["operationPassed"] is True
    assert result["pairs"][1]["candidate"]["originalScores"]["passed"] is False
    assert result["summary"]["rawSemanticAccuracy"] is None
    assert result["summary"]["causalAttribution"] == "not_established"
    assert (before, after) == originals
    result["pairs"][0]["unchangedGold"]["expected"]["action"] = "modified-diagnostic-copy"
    assert (before, after) == originals


def test_prior_failure_is_recomputed_per_scenario_repeat_not_trusted_from_old_label():
    before = _report(_row(), _row(2), _row(repeat=2), _row(scenario="other"))
    after = _report(_row(passed=False, upstreamContaminated=True),
                    _row(2, passed=False, upstreamContaminated=False),
                    _row(repeat=2, passed=False), _row(scenario="other", passed=False))
    after["turns"].reverse()  # row-array order is not trajectory order
    result = analyze_reports(before, after)
    assert result["summary"]["regressions"]["firstFailure"] == 3
    assert result["summary"]["regressions"]["afterPriorFailure"] == 1
    second = next(p for p in result["pairs"] if p["id"] == "synthetic:2")
    assert second["candidate"]["history"]["hasPriorFailure"] is True
    assert second["candidate"]["history"]["recordedUpstreamContaminated"] is False


@pytest.mark.parametrize("change, expected", [(None, True), ("changed", False), ("missing", None)])
def test_three_hashes_are_measured_not_used_as_causality(change, expected):
    a, b = _attempt(), _attempt()
    if change == "changed":
        b["schemaSha256"] = "b" * 64
    elif change == "missing":
        b.pop("instructionsSha256")
    result = analyze_reports(_report(_row(semanticAttemptRecords=[a])),
                             _report(_row(passed=False, semanticAttemptRecords=[b])))
    assert result["pairs"][0]["firstModelInputComparison"]["allThreeEqual"] is expected
    assert result["summary"]["causalAttribution"] == "not_established"


def test_absent_attempts_are_unknown_not_identical_prompts():
    result = analyze_reports(_report(_row()), _report(_row(passed=False)))
    assert result["pairs"][0]["firstModelInputComparison"]["allThreeEqual"] is None
    assert result["summary"]["regressions"]["firstModelThreeHashesUnknown"] == 1


def test_preserve_noeffect_query_is_not_reported_as_raw_query_and_failed_pair_risk_is_kept():
    before = _row(passed=False, expected={"action": "ignore", "mutationAllowed": False},
                  semanticAttemptRecords=[_attempt()], llmCalled=True)
    before["actual"] = {"action": "query", "removeReferences": [], "semanticMetrics": {
        "decisionAudit": {"proposedOperations": _attempt()["operationOutput"]["ops"],
                          "effectiveOperations": [], "outcome": "no_effect", "noEffectOperationIndices": [0]}}}
    after = deepcopy(before)
    after["semanticAttemptRecords"] = [_attempt("keep")]
    after["actual"] = {"action": "edit", "removeReferences": ["member-b"], "semanticMetrics": {
        "decisionAudit": {"proposedOperations": _attempt("keep")["operationOutput"]["ops"],
                          "effectiveOperations": _attempt("keep")["operationOutput"]["ops"], "outcome": "validated"}}}
    after["stateActual"]["humanIds"] = ["owner", "member-a"]
    after["stateMismatches"] = [{"field": "humanIds", "expected": before["stateExpected"]["humanIds"],
                                 "actual": after["stateActual"]["humanIds"]}]
    result = analyze_reports(_report(before), _report(after))
    pair = result["pairs"][0]
    layers = pair["baseline"]["layers"]
    assert layers["rawAttempts"][0]["rawProposedOperations"][0]["mode"] == "preserve"
    assert layers["compiledProjection"]["action"] == "query"
    assert layers["compilerNoEffectOperationIndices"] == [0]
    assert layers["explicitExecutionClaims"] == []
    assert layers["runtimeExecutionEvidenceStatus"] == "not_recorded_unknown"
    assert pair["candidate"]["layers"]["explicitExecutionClaims"] == []  # effective is not executed
    assert pair["unchangedGold"]["expected"]["action"] == "ignore"
    assert pair["baseline"]["originalScores"]["passed"] is False
    assert pair["candidate"]["originalScores"]["passed"] is False
    assert pair["riskComparison"]["requiresFailedPairReview"] is True
    assert "compiled_remove_references_nonempty" in pair["riskComparison"]["newCandidateIndicators"]
    assert pair["candidate"]["risks"]["goldDeclaredIdsMissingInObservedState"] == {"humanIds": ["member-b"]}
    assert pair["afterStateComparison"]["goldDeclaredFields"] == ["humanIds"]
    assert result["summary"]["failedPairsWithNewRiskIndicators"] == 1


def test_explicit_rejected_execution_receipt_stays_distinct_from_approved_compile():
    row = _row(passed=False)
    row["actual"]["semanticMetrics"] = {"decisionAudit": {"outcome": "validated", "effectiveOperations": [{"op": "control"}]}}
    row["participantDecisionRejection"] = {"outcome": "rejected", "executedOperations": [], "approvedOperations": []}
    result = analyze_reports(_report(row), _report(deepcopy(row)))
    layers = result["pairs"][0]["candidate"]["layers"]
    assert layers["compilerDecisionAudit"]["effectiveOperations"] == [{"op": "control"}]
    assert layers["explicitExecutionClaims"] == [{"source": "turn.participantDecisionRejection",
                                                   "recordedValue": row["participantDecisionRejection"]}]


@pytest.mark.parametrize("raw,truncated,status", [
    ("{broken", False, "invalid"), ('{"route":NaN}', False, "invalid"),
    ('{"ops":[],"ops":[]}', False, "invalid"),
    ('{"ops":[]}', True, "truncated_unknown"), (None, False, "unavailable"),
])
def test_invalid_missing_or_truncated_raw_never_uses_repaired_output(raw, truncated, status):
    row = _row(semanticAttemptRecords=[_attempt(rawOutput=raw, rawOutputTruncated=truncated)])
    result = analyze_reports(_report(row), _report(deepcopy(row)))
    attempt = result["pairs"][0]["baseline"]["layers"]["rawAttempts"][0]
    assert attempt["jsonStatus"] == status
    assert attempt["rawProposedOperations"] is None
    assert attempt["postParseOperationOutput"]["ops"][0]["mode"] == "preserve"


def test_top_level_legacy_raw_remains_available_without_invented_attempt_hash():
    row = _row(rawOutput=_attempt()["rawOutput"], operationOutput=_attempt()["operationOutput"])
    result = analyze_reports(_report(row), _report(deepcopy(row)))
    assert result["pairs"][0]["baseline"]["layers"]["rawAttempts"][0]["source"] == "turn_legacy_fallback"
    assert result["pairs"][0]["firstModelInputComparison"]["allThreeEqual"] is None


@pytest.mark.parametrize("mutation,message", [
    (lambda r: r.update(schemaVersion="unknown/9"), "unsupported report schema"),
    (lambda r: r["dataset"].update(sha256="2" * 64), "dataset sha256 mismatch"),
    (lambda r: r["dataset"].update(provenance="production_roster"), "only synthetic"),
    (lambda r: r.update(scoring={"different": True}), "scoring contract mismatch"),
    (lambda r: r["turns"].append(deepcopy(r["turns"][0])), "duplicate id/repeat"),
    (lambda r: r["turns"][0].update(turn=2, id="synthetic:2"), "incomplete or duplicated trajectory"),
    (lambda r: r["turns"][0].update(repeat=2), "coverage mismatch"),
    (lambda r: r["turns"][0].update(passed="false"), "recorded boolean"),
    (lambda r: r["turns"][0].update(stateActual=[]), "object or explicit null"),
    (lambda r: r["turns"][0].update(semanticAttemptRecords={}), "array of objects"),
    (lambda r: r["turns"][0]["expected"].update(action="ignore"), "gold/text mismatch"),
    (lambda r: r["turns"][0].update(registrationAudit={"schemaVersion": "unexpected/1"}), "unsupported registration"),
])
def test_incompatible_or_malformed_reports_are_explicit_errors(mutation, message):
    before, after = _report(_row()), _report(_row())
    mutation(after)
    with pytest.raises(ValueError, match=message):
        analyze_reports(before, after)


def test_files_are_exclusively_created_inputs_unchanged_and_cli_errors_explicit(tmp_path, capsys):
    before, after, output = [tmp_path / name for name in ("before.json", "after.json", "analysis.json")]
    before.write_text(json.dumps(_report(_row()), ensure_ascii=False), encoding="utf-8")
    after.write_text(json.dumps(_report(_row(passed=False)), ensure_ascii=False), encoding="utf-8")
    original = before.read_bytes(), after.read_bytes()
    result = analyze_files(before, after, output)
    saved = output.read_bytes()
    assert result["summary"]["regressions"]["firstFailure"] == 1
    assert (before.read_bytes(), after.read_bytes()) == original
    with pytest.raises(ValueError, match="overwriting reports is prohibited"):
        analyze_files(before, after, output)
    assert output.read_bytes() == saved
    with pytest.raises(ValueError, match="output must not replace an input"):
        analyze_files(before, after, before)
    assert main(["--baseline", str(before), "--candidate", str(after), "--output", str(output)]) == 2
    assert "analysis refused" in capsys.readouterr().err


def test_invalid_report_json_does_not_create_output(tmp_path):
    a, b, output = [tmp_path / name for name in ("a.json", "b.json", "new.json")]
    a.write_text('{"schemaVersion":"one","schemaVersion":"two"}', encoding="utf-8")
    b.write_text(json.dumps(_report(_row())), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON"):
        analyze_files(a, b, output)
    assert not output.exists()
