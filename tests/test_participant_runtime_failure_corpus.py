"""Runtime-inspired synthetic gold; actual SQLite predecessors, no LLM calls.

Correct model fixtures exercise protocol execution, not language accuracy.
Recommendation transport failure is injected separately from semantic gold,
so an already-committed quantity cannot be replayed as a second increment.
"""
import asyncio
from copy import deepcopy
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import OperationResult
from scripts.evaluate_participant_conversations import (
    RecommendationStub, evaluate_conversations, load_scenarios,
)


PATH = Path(__file__).resolve().parents[1] / "group_formation_eval/conversations_runtime_failures_20260916_v1.json"


def scenarios():
    return load_scenarios(PATH)[1]


def replay(scenario):
    original = deepcopy(scenario)
    report = asyncio.run(evaluate_conversations([scenario], mode="replay", live=False,
        parser_protocol="legacy", repeat=1, concurrency=1))
    assert scenario == original
    assert report["skippedScenarios"] == []
    assert report["providerMode"] == "offline"
    assert report["productionReadinessEvidence"] is False
    return report


def failures(report):
    return [{"id": row["id"], "errors": row["errors"], "mismatches": row.get("mismatches"),
        "stateMismatches": row["stateMismatches"]} for row in report["turns"] if not row["passed"]]


def test_runtime_corpus_has_independent_synthetic_gold_without_turn_resets():
    payload, rows = load_scenarios(PATH)
    assert payload["split"] == "development"
    assert payload["provenance"].startswith("synthetic_")
    assert len(rows) == 6 and sum(len(row["turns"]) for row in rows) == 27
    assert len({row["id"] for row in rows}) == len(rows)
    for scenario in rows:
        assert scenario["excludeMemberIds"] == ["huang", "cha", "finance", "supply"]
        for turn in scenario["turns"]:
            assert not {"fixture", "memberIds", "draftOverrides", "initialDraftOverrides"}.intersection(turn)
            assert len(turn["expectedReaction"]) >= 20
            assert "oneOf" not in repr(turn["expected"]) + repr(turn["stateExpected"])
            assert turn["stateExpected"]["pendingRequirementCount"] == 0
            assert turn["stateExpected"]["createdGroups"] == 0
            assert turn["registrationExpected"] == {"newCalls": 0}
            output = OperationResult.model_validate(turn["offlineOutput"])
            for operation in output.ops:
                assert operation.evidence in turn["text"]
    start = rows[0]["turns"][0]
    assert start["stateExpected"]["nameSource"] == {"notContains": "explicit"}
    assert start["stateExpected"]["purpose"] == "讨论一句话建群的响应速度"


@pytest.mark.parametrize("scenario", scenarios(), ids=lambda sample: sample["id"])
def test_runtime_corpus_replays_actual_persisted_trajectory(scenario):
    report = replay(scenario)
    for row, turn in zip(report["turns"], scenario["turns"]):
        assert row["registrationAudit"]["newCalls"] == 0, row["id"]
        assert row["registrationAudit"]["expectedMatches"] is True, row["id"]
        assert row["stateActual"]["createdGroups"] == 0, row["id"]
        if row["expected"]["action"] == "start":
            assert row["stateActual"]["displayName"], row["id"]
            assert row["stateActual"]["nameSource"] in {"default", "suggested"}, row["id"]
        if (row["actual"]["semanticOperations"] and any(operation["op"] == "members"
                for operation in turn["offlineOutput"]["ops"])):
            expected_ops = OperationResult.model_validate(turn["offlineOutput"]).model_dump()["ops"]
            audit = row["actual"]["semanticMetrics"]["decisionAudit"]
            assert audit["proposedOperations"] == expected_ops
            assert audit["effectiveOperations"] == expected_ops
            assert row["actual"]["semanticOperations"] == expected_ops
        if row["expected"]["action"] in {"query", "ignore"}:
            assert row["businessFieldsChanged"] == [], row["id"]
            assert row["persistedFieldsChanged"] == [], row["id"]
    assert report["passed"], failures(report)


def test_retry_after_recommendation_failure_does_not_add_two_twice(monkeypatch):
    scenario = next(row for row in scenarios() if row["id"] == "runtime_retry_keeps_quantity")
    original_recommend = RecommendationStub.recommend
    observed = []

    async def fail_once(self, context, purpose, maximum, **kwargs):
        observed.append({"purpose": purpose, "targetCount": kwargs.get("target_count")})
        if not self.calls:
            self.calls += 1
            raise TimeoutError("synthetic_recommendation_timeout")
        return await original_recommend(self, context, purpose, maximum, **kwargs)

    monkeypatch.setattr(RecommendationStub, "recommend", fail_once)
    report = replay(scenario)
    rows = report["turns"]
    assert rows[0]["stateActual"]["agentRecommendation"] is None
    assert [row["stateActual"]["targetAgents"] for row in rows] == [2, 2, 2]
    assert [row["recommendationStubCalls"] for row in rows] == [1, 1, 0]
    assert len(observed) == 2
    assert [call["targetCount"] for call in observed] == [2, 2]
    for call in observed:
        assert "分析接口响应速度" in call["purpose"]
        assert "响应诊断组" not in call["purpose"]
    assert rows[1]["stateActual"]["proposalCounts"] == [2, 2, 2]
    assert rows[1]["stateActual"]["selectedAgentIds"] == []
    assert rows[2]["persistedFieldsChanged"] == []
    assert report["passed"], failures(report)
