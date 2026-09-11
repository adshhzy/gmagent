"""Permanent data and gate tests, including deliberately reintroduced defects."""
import asyncio
import copy
import hashlib
import json

import pytest

from scripts.check_group_formation_regressions import BASELINE, ROOT, failure_signature, review_report, run_gate, verify_corpus
from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios
from scripts.evaluate_participant_operations import fixture_context


def new_corpus():
    _, scenarios = load_scenarios(ROOT / "group_formation_eval/conversations_regressions_20260911_v1.json")
    return scenarios


def test_frozen_corpora_and_old_known_failures_are_visible():
    result = asyncio.run(run_gate())
    assert result["noRegressions"], result
    assert not result["allSuitesPassed"]  # Skipped/failed cases must not count as full acceptance.
    assert sum(len(s["knownFailures"]) for s in result["suites"]) <= 3
    assert sum(s["turns"] for s in result["suites"]) == 220
    assert result["suites"][-1]["passedTurns"] == 28
    assert result["languageAccuracy"] is None and not result["productionReadinessEvidence"]


def test_reintroduced_title_as_purpose_bug_is_caught(monkeypatch):
    # Simulate the historical defect without changing production files.
    monkeypatch.setattr("gmagent.group_formation.participants._purpose_missing",
                        lambda draft: draft.display_name == "新建协作群")
    scenarios = [s for s in new_corpus() if s["id"] == "reg_02_name_does_not_supply_purpose"]
    report = asyncio.run(evaluate_conversations(scenarios))
    assert not report["passed"]
    assert any(m["field"] == "pendingQuestionFields" for t in report["turns"] for m in t["stateMismatches"])


def test_roster_fixture_reproduces_unknown_people_not_language_failure():
    scenario = new_corpus()[0]
    ctx, _, _ = fixture_context({**scenario, "text": scenario["turns"][0]["text"]})
    ids = {m["id"] for m in ctx.group_members}
    assert {"owner", "cheng", "shi"} <= ids
    assert not {"huang", "cha"}.intersection(ids)
    with pytest.raises(ValueError):
        fixture_context({**scenario, "text": "test", "excludeMemberIds": ["owner"]})


def synthetic_report():
    return {"passed": False, "mode": "replay", "providerMode": "offline", "skippedScenarios": [],
            "experiment": {"sourceUnchangedAtEnd": True}, "turns": [
                {"scenarioId": "old", "turn": 1, "passed": True, "errors": []},
                {"scenarioId": "old", "turn": 2, "passed": False, "errors": ["route_mismatch"]}]}


def baseline(report):
    return {"knownFailures": {"old:2": {"signature": failure_signature(report["turns"][1]), "reason": "known"}},
            "skippedScenarios": []}


SCENARIOS = [{"id": "old", "turns": [{}, {}]}]


def test_same_total_score_cannot_hide_regression():
    report = synthetic_report()
    entry = baseline(report)
    report["turns"][0].update(passed=False, errors=["route_mismatch"])
    report["turns"][1].update(passed=True, errors=[])
    assert not review_report(report, entry, SCENARIOS)["noRegressions"]


@pytest.mark.parametrize("change", ["missing", "duplicate", "skip", "source", "known_worse"])
def test_gate_cannot_be_bypassed_by_missing_coverage_or_changed_failure(change):
    report = synthetic_report()
    entry = baseline(report)
    if change == "missing":
        report["turns"].pop(0)
    elif change == "duplicate":
        report["turns"].append(copy.deepcopy(report["turns"][0]))
    elif change == "skip":
        report["skippedScenarios"].append({"id": "old", "reason": "unsupported_capability"})
    elif change == "source":
        report["experiment"]["sourceUnchangedAtEnd"] = False
    else:
        report["turns"][1]["stateMismatches"] = [{"field": "purpose", "actual": "wrong"}]
    assert not review_report(report, entry, SCENARIOS)["noRegressions"]


def test_known_failure_can_improve_without_auto_updating_baseline():
    report = synthetic_report()
    entry = baseline(report)
    report["turns"][1].update(passed=True, errors=[])
    assert review_report(report, entry, SCENARIOS)["noRegressions"]
    assert "old:2" in entry["knownFailures"]


def test_changed_gold_is_rejected(tmp_path):
    path = tmp_path / "corpus.json"
    path.write_text('{"expected":"correct"}', encoding="utf-8")
    frozen = hashlib.sha256(path.read_bytes()).hexdigest()
    verify_corpus(path, frozen)
    path.write_text('{"expected":"buggy"}', encoding="utf-8")
    with pytest.raises(ValueError, match="Frozen corpus changed"):
        verify_corpus(path, frozen)


def test_baseline_does_not_waive_any_new_regression_cases():
    data = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert data["suites"][-1]["knownFailures"] == {}
    assert data["suites"][-1]["skippedScenarios"] == []
