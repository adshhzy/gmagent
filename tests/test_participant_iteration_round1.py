"""Round 1: veto incomplete/contradictory proposals without repairing them."""
from copy import deepcopy
from dataclasses import replace
import pytest

from gmagent.group_formation.participant_field_constraints import source_guards
from gmagent.group_formation.participants import ParticipantEdit
from gmagent.group_formation.llm_interpreter import LLMGroupFormationAnalysis
from test_participant_operation_iteration import compiler, compile_, op
from test_group_formation_participants import setup
from test_participant_name_contracts import seed
from test_group_formation_dialogue_deadline import service, create, respond, AnalysisInterpreter
from formation_contract_assertions import assert_no_execution


@pytest.mark.parametrize("phrase", ["名单先留着", "成员名单保持不变", "名单暂时不动"])
@pytest.mark.parametrize("utterance", ["拉两个Agent", "不需要Agent"])
def test_whole_roster_protection_vetoes_agent_change_in_either_order(compiler, phrase, utterance):
    mutation = (op("count", utterance, target="agent", mode="exact", value=2) if utterance == "拉两个Agent"
                else op("set", utterance, target="agentPolicy", value="forbidden"))
    before = compiler[1].model_dump()
    for text in (utterance + "，" + phrase, phrase + "，" + utterance):
        edit = compile_(compiler, text, [mutation])
        assert_no_execution(edit)
        assert edit.semantic_metrics["constraintField"] in {"agent_roster", "agent_policy"}
        assert compiler[1].model_dump() == before


@pytest.mark.parametrize("text", ["群名叫「名单先留着」", "如果名单先留着", "他说名单先留着", "名单先留着吗？"])
def test_quoted_conditional_or_question_cannot_create_roster_guard(text):
    assert not source_guards(text)


def test_human_only_protection_does_not_freeze_agents(compiler):
    edit = compile_(compiler, "真人名单先别动，拉两个Agent",
        [op("count", "拉两个Agent", target="agent", mode="exact", value=2)])
    assert edit.action == "edit" and edit.target_agents == 2


def test_storage_rechecks_roster_guard_and_keeps_failed_requirement(setup):
    svc, context, groups = setup
    prior = seed(svc, context)
    current = replace(context, text="拉两个Agent，名单先留着", message_id="r1-protection")
    saved = svc.apply(current, ParticipantEdit(action="edit", agent_policy="requested", refresh_agents=True,
        target_agents=2), draft_id=prior.id, expected_revision=prior.revision)
    assert saved.participants == prior.participants and saved.target_agents == prior.target_agents
    assert saved.pending_requirements and not groups
    assert svc.repository.load(current) == saved
    checked = svc.apply(replace(current, text="确认建群", message_id="r1-confirm"),
        ParticipantEdit(action="confirm"), draft_id=saved.id, expected_revision=saved.revision)
    assert checked.status == "needs_input" and not groups


def test_quantity_conflict_reports_both_fields_without_clearing_target(compiler):
    edit = compile_(compiler, "Agent上限两个", [op("count", "Agent上限两个", target="agent", mode="max", value=2)])
    assert_no_execution(edit)
    assert edit.semantic_metrics["stateConflict"] is True
    assert "目标为3" in edit.clarification_reason and "上限为2" in edit.clarification_reason
    assert compiler[1].target_agents == 3


def test_partial_budget_and_role_proposal_cannot_claim_success(tmp_path):
    analysis = LLMGroupFormationAnalysis(decision="active_session_feedback", confidence=.98,
        required_capability_ids=["quality_review"], changed_fields=["requiredCapabilities"])
    original = analysis.model_dump()
    svc = service(tmp_path, AnalysisInterpreter(analysis))
    prior = create(svc)
    result = respond(svc, prior, "预算减半，并安排独立把关")
    assert result.kind == "clarification"
    assert result.interpretation_trace.feedback_decision_reason == "missing_model_numeric_slot"
    assert svc.get_session(prior.id).model_dump() == prior.model_dump()
    assert analysis.model_dump() == original


def test_complete_relative_budget_and_role_proposal_executes(tmp_path):
    from gmagent.group_formation.protocol import RelativeCostChange, ListChange
    from test_group_formation_stage7_safety import wire, respond as send
    svc = service(tmp_path)
    prior = create(svc)
    proposed = wire(
        RelativeCostChange(kind="relative_cost", field="constraints.maxEstimatedCost",
            op="scale", factor=.5, basis="current", evidence="预算减半"),
        ListChange(kind="list", field="requiredCapabilityIds", op="add",
            values=["quality_review"], evidence="安排独立复核"))
    before = deepcopy(proposed.model_dump())
    result = send(svc, prior, "预算减半，安排独立复核", proposed)
    assert result.kind == "updated"
    assert result.session.brief.constraints.max_estimated_cost == 50
    assert "quality_review" in {c.id for c in result.session.brief.required_capabilities}
    assert svc.get_session(prior.id) == result.session
    assert proposed.model_dump() == before
