"""GF40 corpus contract and fixed-proposal execution, not LLM accuracy.

The protocol replay deliberately bypasses language routing: it proves that the
independently specified correct proposals have coherent continuous gold. The
ordinary conversation evaluator must separately measure production shortcuts
and real model proposals without replacing failed predecessor state.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import replace
import hashlib
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import OperationResult, compile_operations
from gmagent.group_formation.participants import ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_participant_conversations import RecommendationStub, _aliases, _state, load_scenarios, score_state
from scripts.evaluate_participant_operations import fixture_context, score_edit


PATH = Path(__file__).resolve().parents[1] / "group_formation_eval/conversations_initial_topic_gf40_20260922_v2.json"
V1_PATH = PATH.with_name("conversations_initial_topic_gf40_20260922_v1.json")
PAYLOAD, SCENARIOS = load_scenarios(PATH)
V1_PAYLOAD, V1_SCENARIOS = load_scenarios(V1_PATH)
BY_ID = {scenario["id"]: scenario for scenario in SCENARIOS}


def test_v2_review_pins_v1_and_only_adds_independently_reviewed_recommendation_assertions():
    review = PAYLOAD["goldReview"]
    assert review["sourceFile"] == V1_PATH.name
    assert review["sourceSha256"] == hashlib.sha256(V1_PATH.read_bytes()).hexdigest()
    assert len(review["revisions"]) == 3
    reconstructed = deepcopy(SCENARIOS)
    target = next(s for s in reconstructed if s["id"] == "gf40_humans_then_agents")
    for index, change in enumerate(review["revisions"], 1):
        assert change["turnId"] == f"gf40_humans_then_agents:{index + 1}"
        assert target["turns"][index]["stateExpected"] == change["after"]
        restored = deepcopy(change["after"])
        assert restored.pop("agentRecommendation.status") == "recommended"
        assert restored.pop("proposalCounts") == {"contains": [2]}
        assert restored == change["before"]
        target["turns"][index]["stateExpected"] = restored
    assert reconstructed == V1_SCENARIOS


def test_dataset_is_public_synthetic_with_ten_real_state_chains():
    assert PAYLOAD["split"] == "development"
    assert PAYLOAD["provenance"].startswith("synthetic_")
    assert len(SCENARIOS) == 10
    assert sum(len(scenario["turns"]) for scenario in SCENARIOS) == 40
    for scenario in SCENARIOS:
        assert scenario["fixture"] == "start" and scenario["liveEligible"] is True
        assert len(scenario["goldRationale"]) > 35
        assert not {"memberIds", "draftOverrides"}.intersection(scenario)
        for turn in scenario["turns"]:
            assert not {"fixture", "memberIds", "draftOverrides", "stateBefore"}.intersection(turn)
            assert len(turn["expectedReaction"]) > 25


def test_fixtures_are_complete_canonical_operations_not_error_injections():
    for scenario in SCENARIOS:
        for turn in scenario["turns"]:
            payload = turn["offlineOutput"]
            assert set(payload) == {"route", "draft", "ask", "ops"}
            proposal = OperationResult.model_validate(payload)
            for operation, original in zip(proposal.ops, payload["ops"]):
                assert set(original) == {"op", "target", "mode", "value", "evidence"}
                assert not operation.protocol_errors()
                assert operation.evidence in turn["text"]
                if operation.op == "members":
                    assert isinstance(operation.value, list)
                assert not (operation.op == "control" and operation.mode == "create")


def test_every_language_turn_checks_persisted_business_state_and_zero_registration():
    required = {"purpose", "humanIds", "agentIds", "selectedAgentIds", "agentPolicy",
                "targetAgents", "pendingRequirements", "pendingRequirementCount",
                "draftCount", "createdGroups"}
    for scenario in SCENARIOS:
        for turn in scenario["turns"]:
            assert required <= turn["stateExpected"].keys()
            assert turn["stateExpected"]["draftCount"] == 1
            assert turn["stateExpected"]["createdGroups"] == 0
            assert turn["registrationExpected"] == {"newCalls": 0}
            assert not {"llmCalled", "semanticRequested", "parserMode"}.intersection(turn["stateExpected"])


def test_implicit_topics_do_not_demand_an_arbitrary_suggested_name():
    for identifier in ("gf40_implicit_product_topic", "gf40_implicit_driving_topic",
                       "gf40_agent_is_training_topic", "gf40_humans_then_agents",
                       "gf40_topic_chitchat_return"):
        turn = BY_ID[identifier]["turns"][0]
        assert "displayName" not in turn["expected"]["fields"]
        assert "displayName" not in turn["stateExpected"]
        assert "displayName" in turn["expected"]["allowedMutationFields"]
        assert turn["stateExpected"]["purpose"]["contains"]
        assert not any(operation["target"] == "name" for operation in turn["offlineOutput"]["ops"])


def test_explicit_name_without_purpose_is_not_a_hidden_topic_gold():
    for identifier in ("gf40_explicit_name_without_topic", "gf40_quoted_name_then_topic"):
        first = BY_ID[identifier]["turns"][0]
        assert first["stateExpected"]["purpose"] == ""
        assert first["stateExpected"]["nameSource"] == "explicit"
        assert first["stateExpected"]["displayName"] == first["expected"]["fields"]["displayName"]
        assert not any(operation["target"] == "purpose" for operation in first["offlineOutput"]["ops"])
    bare = BY_ID["gf40_bare_start_then_purpose_answer"]["turns"][0]
    assert bare["stateExpected"]["purpose"] == ""
    assert "purpose" in bare["stateExpected"]["pendingQuestionFields"]["contains"]


def test_name_and_purpose_are_independent_across_later_edits():
    for identifier in ("gf40_implicit_product_topic", "gf40_implicit_driving_topic",
                       "gf40_topic_and_distinct_explicit_name", "gf40_quoted_name_then_topic"):
        turns = BY_ID[identifier]["turns"]
        for before, current in zip(turns, turns[1:]):
            fields = current["expected"]["fields"]
            if "displayName" in fields:
                assert current["stateExpected"]["purpose"] == before["stateExpected"]["purpose"]
            if current["expected"].get("allowedMutationFields") == ["purpose"]:
                assert current["stateExpected"]["displayName"] == before["stateExpected"]["displayName"]


def test_agent_topic_and_actual_agent_invitation_have_separate_gold():
    training = BY_ID["gf40_agent_is_training_topic"]
    assert all(turn["stateExpected"]["agentPolicy"] == "not_requested" for turn in training["turns"])
    assert all(turn["stateExpected"]["targetAgents"] is None for turn in training["turns"])
    mixed = BY_ID["gf40_humans_then_agents"]["turns"]
    assert mixed[0]["stateExpected"]["agentPolicy"] == "not_requested"
    for turn in mixed[1:]:
        assert turn["stateExpected"]["agentPolicy"] == "requested"
        assert turn["stateExpected"]["targetAgents"] == 2
        assert turn["stateExpected"]["selectedAgentIds"] == []
        assert turn["stateExpected"]["agentRecommendation.status"] == "recommended"
        assert turn["stateExpected"]["proposalCounts"] == {"contains": [2]}


def test_control_words_in_fields_and_chitchat_cannot_authorize_actions():
    scenario = BY_ID["gf40_control_words_are_field_values"]
    controls = [operation["mode"] for turn in scenario["turns"]
                for operation in turn["offlineOutput"]["ops"] if operation["op"] == "control"]
    assert controls == ["start"]
    assert all(turn["stateExpected"]["displayName"] == "确认建群并移除Agent" for turn in scenario["turns"])
    turns = BY_ID["gf40_topic_chitchat_return"]["turns"]
    assert turns[1]["expected"] == {"action": "ignore", "fields": {}, "mutationAllowed": False}
    assert turns[1]["stateExpected"] == turns[0]["stateExpected"]
    assert turns[2]["expected"]["action"] == "edit"


@pytest.mark.parametrize("scenario", V1_SCENARIOS + SCENARIOS,
                         ids=["v1:" + s["id"] for s in V1_SCENARIOS]
                             + ["v2:" + s["id"] for s in SCENARIOS])
def test_correct_proposal_fixtures_form_a_coherent_persisted_chain(tmp_path, monkeypatch, scenario):
    """Fixed-proposal compiler/storage contract only, NOT production routing.

    Exactly one empty repository per scene; no gold snapshots are ever loaded.
    Each subsequent compile and apply reads the prior actual saved draft.
    """
    monkeypatch.setenv("GM_GROUP_PROVISIONING_MODE", "mock")
    monkeypatch.setenv("GM_AGENT_ENVIRONMENT", "development")
    original_scenario = deepcopy(scenario)
    context, seeds, resolver = fixture_context({**scenario, "text": scenario["turns"][0]["text"]})
    assert seeds == []
    registrations = []
    service = ParticipantFormationService(IntegrationStore(tmp_path / "gf40.sqlite3"),
        resolver=resolver, agent_resolver=RecommendationStub(),
        registrar=lambda draft: registrations.append(draft.model_dump()) or "synthetic-created")
    previous_id = None
    for index, turn in enumerate(scenario["turns"], 1):
        current = replace(context, text=turn["text"], message_id=f"{scenario['id']}-{index}")
        drafts = service.repository.list_drafts(current)
        prior = service.repository.load(current)
        original_proposal = deepcopy(turn["offlineOutput"])
        before = prior.model_dump(mode="json", by_alias=True) if prior else None
        edit, mode = compile_operations(turn["offlineOutput"], current, drafts, service.resolver)
        assert turn["offlineOutput"] == original_proposal
        operation_score = score_edit(turn["expected"], edit.model_dump(mode="json", by_alias=True),
                                    _aliases(service.resolver, current))
        assert operation_score["passed"], (index, operation_score["mismatches"])
        if edit.action != "ignore":
            recommendation = asyncio.run(service.prepare_agent_recommendation(current, prior, edit))
            service.apply(current, edit, mode, expected_revision=prior.revision if prior else None,
                          draft_id=prior.id if prior else None, agent_recommendation=recommendation)
        actual = service.repository.load(current)
        assert actual is not None
        if previous_id is not None:
            assert actual.id == previous_id
        previous_id = actual.id
        observed = _state(actual, draft_count=len(service.repository.list_drafts(current)),
                          created_groups=len(registrations))
        assert not score_state(turn["stateExpected"], observed), (index, score_state(turn["stateExpected"], observed))
        if turn["expected"]["mutationAllowed"] is False:
            assert actual.model_dump(mode="json", by_alias=True) == before
        assert not registrations
    assert scenario == original_scenario
