"""Correct proposals plus persistent predecessors; no live model or IM calls."""
import asyncio
from copy import deepcopy
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import OperationResult
from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios


PATH = Path(__file__).resolve().parents[1] / "group_formation_eval/conversations_query_recovery_20260916_v1.json"


def test_query_recovery_gold_only_seeds_once_and_declares_current_operations():
    payload, scenarios = load_scenarios(PATH)
    assert payload["split"] == "development" and payload["provenance"].startswith("synthetic_")
    assert len(scenarios) == 3 and sum(len(s["turns"]) for s in scenarios) == 11
    for scenario in scenarios:
        assert scenario["excludeMemberIds"] == ["huang", "cha", "finance", "supply"]
        for turn in scenario["turns"]:
            assert not {"fixture", "memberIds", "draftOverrides", "initialDraftOverrides"}.intersection(turn)
            assert len(turn["expectedReaction"]) > 20
            result = OperationResult.model_validate(turn["offlineOutput"])
            assert all(op.evidence in turn["text"] for op in result.ops)
            assert "oneOf" not in repr(turn["expected"]) + repr(turn["stateExpected"])
            for op in result.ops:
                if op.op == "resolve_pending":
                    assert op.mode in {"complete", "partial"}
                    assert all(result.ops[i - 1].op in {"members", "set", "count", "select", "answer_identity"}
                               for i in op.value[1:])
                    assert all(other.op != "control" for other in result.ops)


@pytest.mark.parametrize("scenario", load_scenarios(PATH)[1], ids=lambda s: s["id"])
def test_query_recovery_uses_real_sqlite_predecessors(scenario):
    before = deepcopy(scenario)
    report = asyncio.run(evaluate_conversations([scenario], mode="replay", live=False,
        parser_protocol="legacy", repeat=1, concurrency=1))
    assert scenario == before
    assert report["providerMode"] == "offline" and report["productionReadinessEvidence"] is False
    assert not report["skippedScenarios"]
    for row, turn in zip(report["turns"], scenario["turns"]):
        assert row["registrationAudit"]["expectedMatches"] is True, row["id"]
        if turn["expected"]["action"] == "query":
            assert row["persistedFieldsChanged"] == [], row["id"]
        audit = row["actual"]["semanticMetrics"].get("decisionAudit")
        if audit:
            assert audit["proposedOperations"] == turn["offlineOutput"]["ops"], row["id"]
    failures = [{"id": row["id"], "errors": row["errors"], "mismatches": row.get("mismatches"),
                 "stateMismatches": row["stateMismatches"]} for row in report["turns"] if not row["passed"]]
    assert report["passed"], failures
