"""GF-31: execution checks data and state, never re-parses the utterance.

Injected semantic errors below test decision ownership, not model accuracy.
All identities and state are synthetic; registrar calls are mock-only.
"""
from dataclasses import replace
import asyncio

import pytest

from gmagent.group_formation.agent_target_policy import target_policy, recover_legacy_policy
from gmagent.group_formation.participant_field_constraints import (
    source_guards, guard_projection, proposal_guards, check_guards,
    FieldConstraintViolation, pending_constraint, resolve_constraint,
)
from gmagent.group_formation.participant_followup_bindings import identity_questions, validate_identity_answer
from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup
from test_participant_followup_semantics import identity_fixture
from test_participant_name_contracts import seed
from test_participant_operation_iteration import compiler, op


@pytest.mark.parametrize("text", ["真人上限保持不变", "群名别动", "其他都不要动", "不能取消Agent上限"])
def test_source_alone_never_creates_an_execution_guard(text):
    assert source_guards(text) == []
    assert guard_projection(text) == []


@pytest.mark.parametrize("text", ["名单外边那位，按之前说的选", "不要选测试那个", "同事说就选测试那个", "群名叫测试那个"])
def test_identity_validation_checks_candidate_not_language(compiler, text):
    context, draft, resolver = identity_fixture(compiler)
    current = replace(context, text=text)
    question = identity_questions(current, draft, resolver)[0]
    result = validate_identity_answer(question["id"], "ji-qa", text, current, draft, resolver)
    assert result == {"questionId": question["id"], "reference": "季晨", "candidateId": "ji-qa",
                      "revision": draft.revision, "evidence": text}


@pytest.mark.parametrize("variant", ["candidate", "question", "evidence", "revision", "scope"])
def test_identity_validation_keeps_objective_binding_checks(compiler, variant):
    context, draft, resolver = identity_fixture(compiler)
    current = replace(context, text="就那位吧")
    question_id = identity_questions(current, draft, resolver)[0]["id"]
    candidate_id, evidence = "ji-qa", current.text
    if variant == "candidate":
        candidate_id = "not-in-question"
    elif variant == "question":
        question_id = "iq_wrong"
    elif variant == "evidence":
        evidence = "not-in-message"
    elif variant == "revision":
        draft.revision += 1
    else:
        current = replace(current, origin_group_key="other-group")
    assert validate_identity_answer(question_id, candidate_id, evidence, current, draft, resolver) is None


def test_host_does_not_infer_omitted_guard_from_text(setup):
    service, context, groups = setup
    prior = seed(service, context)
    current = replace(context, text="群名不要改为模型明确提出的名字", message_id="model-decides-name")
    proposal = dict(route="related", draft=1, ask=None,
        ops=[op("set", current.text, target="name", value="模型明确提出的名字")])
    edit, mode = compile_operations(proposal, current, [prior], service.resolver)
    assert edit.action == "edit"  # Deliberately wrong model semantics must stay visible.
    saved = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert saved.display_name == "模型明确提出的名字"
    assert saved.routing_trace["decisionAudit"]["proposedOperations"] == proposal["ops"]
    assert not groups


@pytest.mark.parametrize("target,field", [("name", "display_name"), ("purpose", "purpose"), ("agentPolicy", "agent_policy")])
def test_explicit_model_field_assertion_is_objective(compiler, target, field):
    _, draft, _ = compiler
    operation = op("set", "任意原文", target=target, mode="keep")
    guards = proposal_guards([operation], draft)
    assert guards[0].fields == {field}
    changed = draft.model_copy(update={field: "changed"})
    with pytest.raises(FieldConstraintViolation):
        check_guards(guards, draft, after=changed)


def test_transaction_rechecks_structured_no_effect_guard(setup):
    service, context, groups = setup
    prior = seed(service, context)
    current = replace(context, text="随便一个不包含字段词表的句子", message_id="structured-guard")
    keep = op("set", current.text, target="name", mode="keep")
    edit = ParticipantEdit(action="edit", display_name="不同的新名字", semantic_metrics={
        "decisionAudit": {"proposedOperations": [keep], "outcome": "validated", "effectiveOperations": []}})
    saved = service.apply(current, edit, "llm_ops", draft_id=prior.id, expected_revision=prior.revision)
    assert saved.display_name == prior.display_name
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == []
    assert not groups


def test_legacy_adapter_proposal_is_not_reparsed_or_echo_fields_dropped(setup, monkeypatch):
    service, context, groups = setup
    prior = seed(service, context)
    current = replace(context, text="这个说法超出了旧动词白名单", message_id="legacy-boundary")
    proposal = ParticipantEdit(action="edit", purpose=prior.purpose, remove_references=["finance"], max_humans=7)
    before = proposal.model_dump()
    async def model(*args, **kwargs):
        return proposal, {}
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", model)
    edit, mode = asyncio.run(service.interpret(current, prior, route_candidates=[prior]))
    assert mode == "llm" and edit.remove_references == ["finance"] and edit.max_humans == 7
    assert edit.purpose == prior.purpose
    assert proposal.model_dump() == before
    assert edit.semantic_metrics["proposedLegacyEdit"] == before


def test_count_policy_never_classifies_adverbs_or_reloads_history():
    assert target_policy("必须严格恰好两个Agent") == "ordinary"
    assert target_policy("随便", "strict") == "strict"
    assert recover_legacy_policy(None, None, None) is False


def test_field_conflict_preserves_source_without_inventing_fields(compiler):
    context, _, _ = compiler
    context = replace(context, text="群名保持不变，改名，顺便还有一件事")
    requirement = pending_constraint(context, "display_name")
    assert requirement["text"] == context.text and requirement["opaque"]
    assert requirement["remainingFields"] == []
    _, resolved = resolve_constraint(requirement, context, ParticipantEdit(action="edit", display_name="更新"))
    assert not resolved


def test_recommender_receives_complete_unmasked_source(setup):
    service, context, _ = setup
    prior = seed(service, context)
    current = replace(context, text="拉上何嘉，让Agent协助何嘉复核；另外请保留全文这个要求")
    purpose = service.agent_purpose(current, prior, ParticipantEdit(action="edit", add_references=["何嘉"]))
    assert current.text in purpose


def test_initial_missing_purpose_is_not_filled_from_raw_message(setup):
    service, context, _ = setup
    current = replace(context, text="这个文本没有被模型提为用途", message_id="missing-model-purpose")
    saved = service.apply(current, ParticipantEdit(action="start"), "llm_ops")
    assert saved.purpose == ""
