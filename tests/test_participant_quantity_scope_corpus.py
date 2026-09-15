"""Independent quantity-scope gold and real persisted offline trajectories.

Curated model proposals exercise execution, not model language accuracy. A
failing trajectory remains a failure; no per-turn fixture reset is permitted.
"""
import asyncio
from copy import deepcopy
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import OperationResult
from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios
from scripts.evaluate_participant_operations import fixture_context


PATH = Path(__file__).resolve().parents[1] / "group_formation_eval/conversations_quantity_scope_20260915_v1.json"


def scenarios():
    return load_scenarios(PATH)[1]


def test_scope_corpus_has_explicit_gold_and_only_one_initial_state():
    payload, rows = load_scenarios(PATH)
    assert payload["split"] == "development" and payload["provenance"].startswith("synthetic_")
    assert len(rows) == 7 and sum(len(s["turns"]) for s in rows) == 26
    assert len({s["id"] for s in rows}) == len(rows)
    for scenario in rows:
        _, drafts, _ = fixture_context({**scenario, "text": scenario["turns"][0]["text"]})
        assert len(drafts) == 1
        for key, value in scenario["draftOverrides"].items():
            assert drafts[0].model_dump(by_alias=True)[key] == value
        for turn in scenario["turns"]:
            assert not {"fixture", "draftOverrides", "initialDraftOverrides"}.intersection(turn)
            assert len(turn["expectedReaction"]) >= 15
            assert turn["stateExpected"]["createdGroups"] == 0
            assert "pendingRequirementCount" in turn["stateExpected"]


def test_scope_corpus_uses_complete_correct_proposals_not_wrong_clear_repair():
    seen_modes, seen_targets = set(), set()
    for scenario in scenarios():
        for turn in scenario["turns"]:
            output = OperationResult.model_validate(turn["offlineOutput"])
            for operation in output.ops:
                assert operation.evidence in turn["text"]
                if operation.op == "count":
                    seen_modes.add(operation.mode)
                    seen_targets.add(operation.target)
                    assert operation.mode != "clear"
                    if operation.mode in {"clear_target", "clear_max"}:
                        assert operation.value is None
            if turn.get("allowPendingRequirementAppend"):
                assert turn["expected"]["action"] == "clarify"
                assert turn["expected"]["mutationAllowed"] is False
                assert turn["allowClarificationMetadata"] is True
                assert turn["stateExpected"]["pendingRequirementCount"] == 1
    assert seen_modes == {"max", "exact", "clear_target", "clear_max"}
    assert seen_targets == {"agent", "human", "total"}


@pytest.mark.parametrize("scenario", scenarios(), ids=lambda s: s["id"])
def test_scope_corpus_replays_real_prior_state_and_preserves_oracles(scenario):
    before = deepcopy(scenario)
    report = asyncio.run(evaluate_conversations([scenario], mode="replay", live=False,
        parser_protocol="legacy", repeat=1, concurrency=1))
    assert scenario == before
    assert report["skippedScenarios"] == []
    assert report["providerMode"] == "offline" and report["productionReadinessEvidence"] is False
    assert report["summary"]["turnRuns"] == len(scenario["turns"])
    failures = [{"id": row["id"], "errors": row["errors"], "mismatches": row.get("mismatches"),
                 "stateMismatches": row["stateMismatches"]}
                for row in report["turns"] if not row["passed"]]
    assert not failures, failures
    assert all(row["stateActual"]["createdGroups"] == 0 for row in report["turns"])
    pending_fields = {
        "quantity_scope_agent_cap_pending": "max_agents",
        "quantity_scope_agent_target_pending": "target_agents",
        "quantity_scope_human_cap_pending": "max_humans",
    }
    for row in report["turns"]:
        if row["stateExpected"]["pendingRequirementCount"] == 1:
            pending = row["stateActual"]["pendingRequirements"]
            assert len(pending) == 1
            assert [slot["field"] for slot in pending[0]["quantityRequirements"]] == [pending_fields[scenario["id"]]]
