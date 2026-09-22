"""GF39 continuous query corpus: language gold separate from injected errors."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from gmagent.group_formation.participant_operations import OperationResult, compile_operations
from gmagent.group_formation.participants import ParticipantEdit
from scripts.evaluate_participant_conversations import evaluate_conversations, load_scenarios
from test_group_formation_participants import setup


PATH = Path(__file__).resolve().parents[1] / "group_formation_eval/conversations_query_recovery_gf39_20260922_v1.json"
PAYLOAD, SCENARIOS = load_scenarios(PATH)


def test_language_gold_and_injected_protocol_failures_have_separate_denominators():
    assert len(SCENARIOS) == 4 and sum(len(s["turns"]) for s in SCENARIOS) == 13
    assert len(PAYLOAD["protocolScenarios"]) == 2
    for scenario in SCENARIOS:
        assert scenario["liveEligible"] is True
        for turn in scenario["turns"]:
            assert not {"fixture", "memberIds", "draftOverrides"}.intersection(turn)
            assert len(turn["expectedReaction"]) > 20
            assert {"displayName", "purpose", "humanIds", "agentIds", "pendingRequirements",
                    "createdGroups", "draftCount"} <= turn["stateExpected"].keys()
            proposal = OperationResult.model_validate(turn["offlineOutput"])
            assert all(not operation.protocol_errors() and operation.evidence in turn["text"]
                       for operation in proposal.ops)
            assert turn["stateExpected"]["createdGroups"] == 0
    for case in PAYLOAD["protocolScenarios"]:
        assert case["liveEligible"] is False
        assert case["offlineOutputRole"] == "injected_invalid_proposal_not_semantic_gold"
        assert case["id"] not in {s["id"] for s in SCENARIOS}


def test_scalar_and_array_fixtures_do_not_change_language_gold():
    scalar, array = (SCENARIOS[index]["turns"][0] for index in (0, 1))
    assert scalar["text"] == array["text"]
    assert scalar["expected"] == array["expected"]
    assert scalar["stateExpected"] == array["stateExpected"]
    assert scalar["offlineOutput"]["ops"][0]["value"] == 99
    assert array["offlineOutput"]["ops"][0]["value"] == [99]


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["id"])
def test_continuous_language_cases_use_real_predecessors(scenario):
    original = deepcopy(scenario)
    report = asyncio.run(evaluate_conversations([scenario], mode="replay", live=False,
        parser_protocol="legacy", repeat=1, concurrency=1))
    assert scenario == original
    assert report["providerMode"] == "offline" and report["productionReadinessEvidence"] is False
    assert not report["skippedScenarios"]
    failures = [{"id": row["id"], "errors": row["errors"], "mismatches": row.get("mismatches"),
                 "stateMismatches": row["stateMismatches"]} for row in report["turns"] if not row["passed"]]
    assert report["passed"], failures
    for row, turn in zip(report["turns"], scenario["turns"]):
        assert row["registrationAudit"]["expectedMatches"] is True
        if turn["expected"]["mutationAllowed"] is False:
            assert row["persistedFieldsChanged"] == [], row["id"]
        if row["semanticRequested"]:
            assert row["actual"]["semanticMetrics"]["decisionAudit"]["proposedOperations"] == turn["offlineOutput"]["ops"]


@pytest.mark.parametrize("case", PAYLOAD["protocolScenarios"], ids=lambda case: case["id"])
def test_injected_protocol_failure_never_executes_prefix_and_allows_next_query(setup, case):
    service, context, registrations = setup
    prior = service.apply(context, ParticipantEdit(action="start", display_name="原项目组",
        purpose="合成失败恢复检查", add_references=["韩舟"]))
    current = replace(context, text=case["text"], message_id=case["id"])
    original = deepcopy(case["offlineOutput"])
    edit, mode = compile_operations(case["offlineOutput"], current, [prior], service.resolver)
    assert case["offlineOutput"] == original
    assert edit.action == "clarify" and not edit.semantic_operations
    saved = service.apply(current, edit, mode, expected_revision=prior.revision, draft_id=prior.id)
    assert saved.display_name == prior.display_name and saved.purpose == prior.purpose
    assert saved.references == prior.references
    assert len(saved.pending_requirements) == 1 and saved.pending_requirements[0]["opaque"] is True
    assert saved.pending_requirements[0]["originalText"] == current.text
    assert saved.routing_trace["decisionAudit"]["proposedOperations"] == original["ops"]
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == []
    followup = case["followup"]
    current = replace(context, text=followup["text"], message_id=case["id"] + "-followup")
    edit, mode = compile_operations(followup["offlineOutput"], current, [saved], service.resolver)
    response = service.apply(current, edit, mode, expected_revision=saved.revision, draft_id=saved.id)
    assert response.pending_requirements == saved.pending_requirements
    assert service.repository.load(context, saved.id) == saved
    assert not registrations
