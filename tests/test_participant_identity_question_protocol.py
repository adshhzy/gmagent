"""Native answers retain the LLM action and current question/candidate bindings."""
import asyncio
import json
from copy import deepcopy
from dataclasses import replace

import pytest

from gmagent.group_formation.participant_operations import build_operation_context, compile_operations
from gmagent.group_formation.participant_typed_protocol import parse_typed_result
from gmagent.group_formation.participants import ParticipantEdit
from tests.test_participant_operation_iteration import compiler
from tests.test_participant_followup_semantics import identity_fixture, EXTRA
from tests.test_group_formation_participants import setup
from tests.test_participant_name_contracts import seed


def action_for(context, draft, resolver, evidence, name="季晨-测试"):
    payload = build_operation_context(context, [draft], resolver)
    question = payload["drafts"][0]["identityQuestions"][0]
    choice = next(p for p in question["choices"] if p["name"] == name)
    return {"kind": "answer_identity", "question": question["id"], "candidate": choice["ref"],
            "evidence": evidence}


def proposal(actions):
    return parse_typed_result(json.dumps(dict(route="related", draft=1, ask=None, actions=actions)))


@pytest.mark.parametrize("utterance", ["测试那个", "就要测试的", "季晨要测试的", "我要的是季晨-测试",
    "季晨要测试的，名单里那个季晨-测试", "还是测试那个"])
def test_native_answer_is_not_a_replacement(compiler, utterance):
    context, draft, resolver = identity_fixture(compiler)
    context = replace(context, text=utterance)
    action = action_for(context, draft, resolver, utterance)
    parsed = proposal([action])
    before = deepcopy(parsed.model_dump())
    edit, mode = compile_operations(parsed, context, [draft], resolver)
    assert edit.action == "edit" and edit.add_references == ["ji-qa"]
    assert not edit.remove_references and not edit.confirm_after_edit
    assert parsed.model_dump() == before and parsed._raw_operations == [action]
    assert edit.semantic_operations[0]["op"] == "answer_identity"
    assert edit.semantic_metrics["decisionAudit"]["outcome"] == "validated"


@pytest.mark.parametrize("variant", ["wrong_candidate", "stale_question", "no_question", "other_group",
    "other_requester", "missing_roster", "paused", "duplicate_answer", "invalid_sibling"])
def test_invalid_native_answer_never_changes_objects_or_partial_executes(compiler, variant):
    context, draft, resolver = identity_fixture(compiler)
    context = replace(context, text="测试那个")
    action = action_for(context, draft, resolver, context.text)
    if variant == "wrong_candidate":
        action = action_for(context, draft, resolver, context.text, "季晨-设计")
    elif variant == "stale_question":
        draft.revision += 1
    elif variant == "no_question":
        draft.pending_questions = []
    elif variant == "other_group":
        context = replace(context, origin_group_key="other")
    elif variant == "other_requester":
        context = replace(context, requester_id="other")
    elif variant == "missing_roster":
        context = replace(context, group_members=tuple(p for p in context.group_members if p["id"] != "ji-qa"))
    elif variant == "paused":
        draft.dialogue_state = "paused"
    actions = [action]
    if variant == "duplicate_answer":
        actions.append(action)
    if variant == "invalid_sibling":
        actions.append({"kind": "control", "mode": "create", "evidence": context.text})
    prior = draft.model_dump()
    parsed = proposal(actions)
    edit, _ = compile_operations(parsed, context, [draft], resolver)
    assert edit.action == "clarify" and not edit.add_references and not edit.confirm_after_edit
    assert draft.model_dump() == prior and parsed._raw_operations == actions


@pytest.mark.parametrize("utterance", ["不要测试那个", "不是测试那个", "如果选测试那个",
    "同事说选测试那个", "测试那个吗？", "用途是测试那个", "群名叫测试那个", "测试那个或者设计那个"])
def test_native_answer_respects_source_modality(compiler, utterance):
    context, draft, resolver = identity_fixture(compiler)
    context = replace(context, text=utterance)
    action = action_for(context, draft, resolver, "测试那个")
    edit, _ = compile_operations(proposal([action]), context, [draft], resolver)
    assert edit.action == "clarify" and not edit.add_references


def pending(service, context):
    prior = seed(service, context)
    return service.apply(replace(context, text="拉上季晨", message_id="native-pending"),
        ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": "identity"}), draft_id=prior.id)


def test_native_answer_real_interpret_apply_replay_and_cas(setup, monkeypatch):
    service, context, groups = setup
    context = replace(context, group_members=(*context.group_members, *EXTRA))
    prior = pending(service, context)
    current = replace(context, text="测试那个", message_id="native-answer")
    raw_action = action_for(current, prior, service.resolver, current.text)
    async def model(payload, **kwargs):
        assert payload["drafts"][0]["identityQuestions"][0]["id"] == raw_action["question"]
        return kwargs["parse_output"](json.dumps(dict(route="related", draft=1, ask=None, actions=[raw_action]))), {}
    monkeypatch.setenv("GM_PARTICIPANT_OPERATION_PROTOCOL", "typed_repair")
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", model)
    edit, mode = asyncio.run(service.interpret(current, prior, route_candidates=[prior]))
    assert edit.action == "edit"
    saved = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert "ji-qa" in {p.directory_id for p in saved.participants}
    assert not saved.pending_requirements and not groups
    assert service.repository.load(current) == saved
    assert service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision) == saved
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        service.apply(replace(current, message_id="native-stale"), edit, mode, draft_id=prior.id)


@pytest.mark.parametrize("variant", ["roster", "binding", "new_revision"])
def test_transaction_revalidates_native_question_without_optional_cas(setup, variant):
    service, context, groups = setup
    context = replace(context, group_members=(*context.group_members, *EXTRA))
    prior = pending(service, context)
    current = replace(context, text="测试那个", message_id="native-race")
    edit, mode = compile_operations(proposal([action_for(current, prior, service.resolver, current.text)]),
                                    current, [prior], service.resolver)
    assert edit.action == "edit"
    if variant == "roster":
        current = replace(current, group_members=tuple(p for p in context.group_members if p["id"] != "ji-qa"))
    elif variant == "binding":
        edit.semantic_metrics["identityQuestionBindings"][0]["candidateId"] = "ji-design"
    else:
        service.apply(replace(context, text="群名改为复盘群", message_id="new-name"),
                      ParticipantEdit(action="edit", display_name="复盘群", name_source="explicit"), draft_id=prior.id)
    before = service.repository.load(context).model_dump()
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        service.apply(current, edit, mode, draft_id=prior.id)
    assert service.repository.load(context).model_dump() == before and not groups
