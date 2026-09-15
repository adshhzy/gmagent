"""Synthetic compound gold, persisted trajectories, and immutable negative proposals.

The offline corpus measures the real router/state machine with correct curated
proposals. Wrong model siblings below are negative authorization tests only; no
test asks the backend to repair them or treats rejection as successful editing.
"""
import asyncio
from copy import deepcopy
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import OperationResult, compile_operations
from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios
from scripts.evaluate_participant_operations import fixture_context


PATH = Path(__file__).resolve().parents[1] / "group_formation_eval/conversations_compound_requests_20260915_v1.json"


def scenarios():
    return load_scenarios(PATH)[1]


def test_compound_corpus_has_explicit_gold_and_only_scenario_initial_state():
    payload, rows = load_scenarios(PATH)
    assert payload["split"] == "development" and payload["provenance"].startswith("synthetic_")
    assert len(rows) == 9 and sum(len(row["turns"]) for row in rows) == 36
    assert len({row["id"] for row in rows}) == 9
    for scenario in rows:
        _, drafts, _ = fixture_context({**scenario, "text": scenario["turns"][0]["text"]})
        assert len(drafts) == 1
        for key, value in scenario.get("draftOverrides", {}).items():
            assert drafts[0].model_dump(by_alias=True)[key] == value
        for turn in scenario["turns"]:
            assert not {"fixture", "draftOverrides", "initialDraftOverrides", "memberIds"}.intersection(turn)
            assert len(turn["expectedReaction"]) >= 20
            assert turn["stateExpected"]["createdGroups"] == 0
            assert "pendingRequirementCount" in turn["stateExpected"]
            assert "oneOf" not in repr(turn["expected"])


def test_compound_corpus_fixtures_have_original_evidence_and_no_semantic_repairs():
    kinds, clear_modes, compound_count = set(), set(), 0
    for scenario in scenarios():
        for turn in scenario["turns"]:
            if "offlineOutput" not in turn:
                assert turn["text"] == "撤回刚才的修改要求"
                assert turn["expected"]["fields"] == {"discardPendingRequirement": True}
                continue
            output = OperationResult.model_validate(turn["offlineOutput"])
            assert output.ask is None
            compound_count += len(output.ops) > 1
            for operation in output.ops:
                kinds.add(operation.op)
                assert operation.evidence in turn["text"]
                if operation.op == "count":
                    if operation.mode in {"keep", "clear_max", "clear_target"}:
                        assert operation.value is None
                    assert operation.mode != "clear"
                    if operation.mode.startswith("clear"):
                        clear_modes.add(operation.mode)
                if operation.op == "control":
                    assert operation.mode == "defer"
                if operation.op == "recommend" and operation.value is not None:
                    assert "套" in operation.evidence
    assert kinds == {"count", "recommend", "query", "control", "set", "members", "select"}
    assert clear_modes == {"clear_max"}
    assert compound_count >= 19


def test_compound_gold_distinguishes_plan_count_person_count_and_query_controls():
    rows = {scenario["id"]: scenario for scenario in scenarios()}
    plans = rows["compound_people_vs_proposal_count"]["turns"]
    assert [turn["stateExpected"]["targetAgents"] for turn in plans] == [2, 2, 2, 2]
    assert [turn["stateExpected"]["proposalCounts"] for turn in plans] == [[2, 2], [2, 2, 2], [2, 2], [2, 2]]
    for turn in rows["compound_defer_compare_select"]["turns"]:
        assert turn["stateExpected"]["dialogueState"] == "active"
        assert turn["expected"]["action"] in {"query", "edit"}
    mixed = rows["compound_atomic_conflict_with_name"]["turns"]
    assert mixed[0]["expected"] == {"action": "clarify", "fields": {}, "mutationAllowed": False}
    assert [turn["stateExpected"]["pendingRequirementCount"] for turn in mixed] == [1, 1, 0, 0]
    assert [turn["stateExpected"]["displayName"] for turn in mixed] == ["技术洞察群"] * 3 + ["小组讨论群"]


@pytest.mark.parametrize("scenario", scenarios(), ids=lambda row: row["id"])
def test_compound_corpus_replays_actual_previous_state_without_oracle_reset(scenario):
    before = deepcopy(scenario)
    report = asyncio.run(evaluate_conversations([scenario], mode="replay", live=False,
        parser_protocol="legacy", repeat=1, concurrency=1))
    assert scenario == before
    assert report["skippedScenarios"] == []
    assert report["providerMode"] == "offline" and report["productionReadinessEvidence"] is False
    assert report["summary"]["turnRuns"] == len(scenario["turns"])
    rows = report["turns"]
    failures = [{"id": row["id"], "errors": row["errors"], "mismatches": row.get("mismatches"),
                 "stateMismatches": row["stateMismatches"]}
                for row in rows if not row["passed"]]
    assert all(row["stateActual"]["createdGroups"] == 0 for row in rows)
    assert all(row["recommendationStubCalls"] <= 1 for row in rows)
    for row, turn in zip(rows, scenario["turns"]):
        if turn["expected"]["action"] in {"query", "ignore"}:
            assert row["recommendationStubCalls"] == 0
    if scenario["id"] == "compound_atomic_conflict_with_name":
        pending_first = rows[0]["stateActual"]["pendingRequirements"]
        pending_next = rows[1]["stateActual"]["pendingRequirements"]
        assert len(pending_first) == 1 and pending_next == pending_first
        assert pending_first[0]["text"] == scenario["turns"][0]["text"]
        assert pending_first[0].get("opaque") is True
    # Check actual state and the complete pending requirement even when the
    # unchanged historical scorer cannot yet classify this metadata correctly.
    # Its failure remains visible; these assertions must not be skipped by it.
    assert not failures, failures


_INVALID_SIBLINGS = [
    pytest.param({"op": "recommend", "mode": "more", "value": 2,
                  "evidence": "再给我推荐合适的方案"}, id="invented-plan-count"),
    pytest.param({"op": "count", "target": "human", "mode": "exact", "value": 3,
                  "evidence": "Agent总共三个"}, id="wrong-quantity-subject"),
    pytest.param({"op": "count", "target": "agent", "mode": "exact", "value": 4,
                  "evidence": "Agent总共三个"}, id="invented-target-number"),
    pytest.param({"op": "count", "target": "agent", "mode": "clear_max", "value": None,
                  "evidence": "Agent总共三个"}, id="unrequested-cap-withdrawal"),
    pytest.param({"op": "set", "target": "name", "value": "擅自改名",
                  "evidence": "Agent总共三个"}, id="unrequested-name"),
    pytest.param({"op": "members", "target": "human", "mode": "add", "value": ["何嘉"],
                  "evidence": "Agent总共三个"}, id="unrequested-person"),
    pytest.param({"op": "control", "mode": "create",
                  "evidence": "再给我推荐合适的方案"}, id="unrequested-create"),
]


@pytest.mark.parametrize("invalid", _INVALID_SIBLINGS)
@pytest.mark.parametrize("position", ["first", "last"])
def test_invalid_compound_sibling_rejects_whole_proposal_without_rewriting(invalid, position):
    scenario = scenarios()[0]
    turn = scenario["turns"][0]
    context, drafts, resolver = fixture_context({**scenario, "text": turn["text"]})
    proposal = deepcopy(turn["offlineOutput"])
    proposal["ops"].insert(0 if position == "first" else len(proposal["ops"]), deepcopy(invalid))
    original = deepcopy(proposal)
    before = drafts[0].model_dump()
    edit, _ = compile_operations(proposal, context, drafts, resolver)
    assert proposal == original and drafts[0].model_dump() == before
    assert edit.action == "clarify"
    assert edit.target_agents is None and edit.max_agents is None
    assert not edit.refresh_agents and not edit.add_references and not edit.clear_limits
    assert edit.display_name is None and not edit.semantic_operations
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["proposedOperations"] == original["ops"]
    assert audit["effectiveOperations"] == [] and audit["outcome"] == "rejected"
