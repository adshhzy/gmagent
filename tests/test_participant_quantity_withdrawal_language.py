"""Public language-contract corpus: correct proposals, real prior-turn state.

No live model or user session is used. Wrong-model-output rejection belongs in
separate safety tests, not in this corpus's positive clear_max demonstrations.
"""
from __future__ import annotations

import asyncio
import copy
from pathlib import Path

import pytest

from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios


CASES = Path(__file__).resolve().parents[1] / "group_formation_eval/conversations_quantity_withdrawal_language_20260915_v1.json"
INITIAL = {"maxAgents": 4, "maxAgentsSource": "explicit", "targetAgents": 2,
           "maxHumans": 4, "targetHumans": 2, "maxTotalMembers": 8, "targetTotalMembers": 4}
SUBJECTS = {
    "agent": ("max_agents", "maxAgents", 8),
    "human": ("max_humans", "maxHumans", None),
    "total": ("max_total_members", "maxTotalMembers", None),
}
IDS = [f"withdrawal_language_{subject}_{prefix}" for subject in SUBJECTS for prefix in ("nengbuneng", "kebukeyi")]


def test_public_corpus_has_all_six_contrasts_and_eighteen_turns_without_fixture_resets():
    payload, scenarios = load_scenarios(CASES)
    assert payload["split"] == "development"
    assert payload["provenance"].startswith("synthetic_development_")
    assert [scenario["id"] for scenario in scenarios] == IDS
    assert sum(len(scenario["turns"]) for scenario in scenarios) == 18
    for scenario in scenarios:
        assert scenario["fixture"] == "mixed"
        assert scenario["memberIds"] == ["owner", "huang"]
        assert scenario["draftOverrides"] == INITIAL
        assert all("fixture" not in turn and "draftOverrides" not in turn for turn in scenario["turns"])
        assert all(turn["expectedReaction"] and not turn.get("allowPendingRequirementAppend") for turn in scenario["turns"])


@pytest.mark.parametrize("scenario_id", IDS)
def test_gold_uses_only_complete_correct_proposals_not_backend_semantic_correction(scenario_id):
    _, [scenario] = load_scenarios(CASES, scenario_ids=[scenario_id])
    subject = scenario_id.split("_")[-2]
    clear_field, state_field, cleared_cap = SUBJECTS[subject]
    denial, polite, query = scenario["turns"]
    assert denial["text"].endswith("，看看名单")
    assert denial["offlineOutput"]["ops"] == [{"op": "query", "mode": "status", "evidence": "看看名单"}]
    assert denial["expected"] == {"action": "query", "fields": {"queryKind": "status"}, "mutationAllowed": False}
    assert polite["text"].startswith("能不能" if scenario_id.endswith("nengbuneng") else "可不可以")
    assert polite["offlineOutput"]["ops"] == [{"op": "count", "target": subject, "mode": "clear_max",
                                               "value": None, "evidence": polite["text"]}]
    assert polite["expected"] == {"action": "edit", "fields": {"clearLimits": [clear_field]}, "mutationAllowed": True}
    assert query["offlineOutput"]["ops"] == [{"op": "query", "mode": "status", "evidence": query["text"]}]
    assert polite["stateExpected"] == query["stateExpected"]
    for field, old in INITIAL.items():
        wanted = cleared_cap if field == state_field else "default" if subject == "agent" and field == "maxAgentsSource" else old
        assert denial["stateExpected"][field] == old
        assert polite["stateExpected"][field] == wanted


@pytest.mark.parametrize("scenario_id", IDS)
def test_denial_then_polite_withdrawal_preserves_targets_and_last_query_consumes_persisted_state(scenario_id):
    _, [scenario] = load_scenarios(CASES, scenario_ids=[scenario_id])
    original = copy.deepcopy(scenario)
    report = asyncio.run(evaluate_conversations([scenario], live=False, parser_protocol="legacy"))
    assert scenario == original
    rows = report["turns"]
    assert len(rows) == 3
    assert [row["passed"] for row in rows] == [True, True, True], [
        {"text": row["text"], "errors": row["errors"], "stateMismatches": row["stateMismatches"]} for row in rows]
    assert report["providerMode"] == "offline" and report["summary"]["llmCalledTurns"] == 0
    assert report["summary"]["recommendationStubCalls"] == 0
    assert report["productionReadinessEvidence"] is False
    denial, edited, query = [row["stateActual"] for row in rows]
    assert denial["revision"] == 3
    assert edited["revision"] > denial["revision"]
    for key in (*INITIAL, "revision", "lastRelatedAt", "sourceMessageIds", "pendingRequirements",
                "humanIds", "references", "displayName", "purpose"):
        assert query[key] == edited[key], key
    for state in (denial, edited, query):
        assert state["pendingRequirements"] == [] and state["createdGroups"] == 0
        assert state["targetAgents"] == 2 and state["targetHumans"] == 2 and state["targetTotalMembers"] == 4
        assert state["humanIds"] == ["huang", "owner"]
