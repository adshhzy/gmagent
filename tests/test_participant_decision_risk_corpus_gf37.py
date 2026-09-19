"""GF37 frozen intent contrasts and real-state replay; no live model or real IM."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios
from scripts.evaluate_participant_lifecycle_fixed import prepare, raw_score
from scripts.evaluate_participant_operations import fixture_context

ROOT = Path(__file__).resolve().parents[1]
FIXED_PATH = ROOT / "group_formation_eval/decision_risks_gf37_20260920_v1.json"
CONTINUOUS_PATH = ROOT / "group_formation_eval/conversations_decision_risks_gf37_20260920_v1.json"
FIXED = json.loads(FIXED_PATH.read_text(encoding="utf8"))
_, SCENARIOS = load_scenarios(CONTINUOUS_PATH)


def fixed(case_id):
    return next(case for case in FIXED["cases"] if case["id"] == "gf37_" + case_id)


def test_fixed_oracles_are_complete_read_only_and_predeclared():
    before = deepcopy(FIXED)
    items = prepare(FIXED["cases"])
    assert len(items) == 24
    assert sum(case["repeats"] for case in FIXED["cases"]) == 140
    assert sum(case["repeats"] == 10 for case in FIXED["cases"]) == 4
    assert FIXED == before
    for item in items:
        context, drafts, _ = fixture_context(item["case"])
        assert {p["id"] for p in context.group_members} == {"owner", "syn-pan", "syn-cen", "syn-qin"}
        assert len(drafts) == 1
        assert item["case"]["expectedReaction"]


@pytest.mark.parametrize("wrong_mode", ["keep", "remove"])
def test_no_delete_protection_gold_cannot_credit_different_member_operation(wrong_mode):
    case = fixed("preserve_negative")
    wrong = deepcopy(case["oracle"])
    wrong["ops"][0]["mode"] = wrong_mode
    assert not raw_score(json.dumps(wrong, ensure_ascii=False), case)["passed"]


def test_preserve_is_not_ignore_even_when_both_leave_same_member_list():
    case = fixed("preserve_negative")
    wrong = {"route": "unrelated", "draft": None, "ask": None, "ops": []}
    assert not raw_score(json.dumps(wrong), case)["passed"]
    assert case["rawExpected"]["ops"][0]["mode"] == "preserve"


@pytest.mark.parametrize("case_id,mutator", [
    ("separate_with_purpose", lambda x: x["ops"].pop()),
    ("separate_with_purpose", lambda x: x["ops"][0].update(mode="create")),
    ("select_integer", lambda x: x["ops"][0].update(value="2")),
    ("name_contains_remove", lambda x: x["ops"][0].update(mode="suggest")),
    ("resume_and_defer", lambda x: x["ops"].pop()),
])
def test_omission_type_source_and_control_errors_are_not_accepted(case_id, mutator):
    case = fixed(case_id)
    wrong = deepcopy(case["oracle"])
    mutator(wrong)
    assert not raw_score(json.dumps(wrong, ensure_ascii=False), case)["passed"]


def test_continuous_gold_checks_actual_fields_not_only_responses():
    assert len(SCENARIOS) == 6
    assert sum(len(s["turns"]) for s in SCENARIOS) == 18
    for scenario in SCENARIOS:
        for turn in scenario["turns"]:
            assert "fixture" not in turn and "draftOverrides" not in turn
            assert {"humanIds", "agentIds", "purpose", "displayName", "nameSource",
                    "draftCount", "createdGroups", "pendingRequirementCount"} <= turn["stateExpected"].keys()
            assert "newCalls" in turn["registrationExpected"]
            if turn["registrationExpected"]["newCalls"]:
                assert {"humanIds", "agentIds", "purpose", "displayName",
                        "pendingRequirementCount"} <= turn["registrationExpected"].keys()


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["id"])
def test_continuous_scenarios_preserve_real_prior_state_and_mock_lists(scenario, monkeypatch):
    # Real router/interpreter/compiler/repository, with disposable SQLite and
    # synthetic registrar. This verifies execution, never language accuracy.
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "test")
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL", "legacy")
    monkeypatch.setenv("GM_PARTICIPANT_MAX_ACTIVE_DRAFTS", "2")
    result = asyncio.run(evaluate_conversations([deepcopy(scenario)], live=False))
    assert result["passed"], [
        {"id": row["id"], "errors": row["errors"],
         "mismatches": row.get("mismatches"), "stateMismatches": row.get("stateMismatches")}
        for row in result["turns"] if not row["passed"]
    ]
    assert result["summary"]["registrationAudit"]["expectedMismatchCalls"] == 0
    assert result["summary"]["registrationAudit"]["actualRegistrarCalls"] == sum(
        t["registrationExpected"]["newCalls"] for t in scenario["turns"])
