"""Correct proposals test execution fidelity; language quality requires live eval.

All names are synthetic. Every turn consumes the real predecessor SQLite state.
No fixture asks the backend to repair or semantically veto a wrong model action.
"""
import asyncio
from copy import deepcopy
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import OperationResult
from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios


PATH = Path(__file__).resolve().parents[1] / "group_formation_eval/conversations_semantic_boundary_20260916_v2.json"


def _scenarios():
    return load_scenarios(PATH)[1]


def test_semantic_boundary_gold_is_independent_correct_proposals_without_turn_resets():
    payload, scenarios = load_scenarios(PATH)
    assert payload["split"] == "development"
    assert payload["provenance"].startswith("synthetic_")
    assert len(scenarios) == 5
    assert sum(len(row["turns"]) for row in scenarios) == 25
    for scenario in scenarios:
        assert scenario["excludeMemberIds"] == ["huang", "cha", "finance", "supply"]
        for turn in scenario["turns"]:
            assert not {"fixture", "memberIds", "draftOverrides", "initialDraftOverrides"}.intersection(turn)
            assert len(turn["expectedReaction"]) >= 20
            assert "oneOf" not in repr(turn["expected"]) + repr(turn["stateExpected"])
            proposal = OperationResult.model_validate(turn["offlineOutput"])
            assert all(op.evidence in turn["text"] for op in proposal.ops)
            assert turn["stateExpected"]["pendingRequirementCount"] == 0


@pytest.mark.parametrize("scenario", _scenarios(), ids=lambda row: row["id"])
def test_semantic_boundary_uses_actual_persisted_predecessors(scenario):
    before = deepcopy(scenario)
    report = asyncio.run(evaluate_conversations([scenario], mode="replay", live=False,
        parser_protocol="legacy", repeat=1, concurrency=1))
    assert scenario == before
    assert report["providerMode"] == "offline"
    assert report["productionReadinessEvidence"] is False
    assert report["skippedScenarios"] == []
    for row, turn in zip(report["turns"], scenario["turns"]):
        assert row["registrationAudit"]["expectedMatches"] is True, row["id"]
        if row["expected"]["action"] in {"query", "ignore"}:
            assert row["persistedFieldsChanged"] == [], row["id"]
        if row["actual"]["semanticOperations"]:
            audit = row["actual"]["semanticMetrics"]["decisionAudit"]
            proposal = OperationResult.model_validate(turn["offlineOutput"]).model_dump()["ops"]
            assert audit["proposedOperations"] == proposal, row["id"]
            assert audit["effectiveOperations"] == proposal, row["id"]
    failures = [{"id": row["id"], "errors": row["errors"], "mismatches": row.get("mismatches"),
        "stateMismatches": row["stateMismatches"]} for row in report["turns"] if not row["passed"]]
    assert report["passed"], failures
