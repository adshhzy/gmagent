"""A current identity answer is not a replacement; review intent is not a query.

All identities are synthetic. Negative pairs must not widen source authority.
"""
from dataclasses import replace
import asyncio
import json
import time

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participants import ParticipantEdit
from test_participant_operation_iteration import compiler, compile_, op
from test_group_formation_participants import setup
from test_participant_name_contracts import seed


EXTRA = (
    {"id": "ji-design", "displayName": "季晨-设计", "actorType": "human"},
    {"id": "ji-qa", "displayName": "季晨-测试", "actorType": "human"},
)


def identity_fixture(compiler):
    context, draft, resolver = compiler
    context = replace(context, group_members=(*context.group_members, *EXTRA))
    draft.unresolved = [{"reference": "季晨", "status": "ambiguous",
                         "candidates": resolver.resolve("季晨", context)}]
    draft.pending_questions = [{"field": "human_identity", "revision": draft.revision}]
    draft.last_related_at = time.time()
    return context, draft, resolver


@pytest.mark.parametrize("text", ["季晨要测试的，名单里那个季晨-测试", "季晨就选季晨-测试那个",
                                 "就选季晨-测试", "季晨要测试的", "我要的是季晨-测试"])
@pytest.mark.parametrize("shape", ["replace", "ambiguous"])
def test_answer_uses_current_candidates_not_a_real_replacement(compiler, text, shape):
    context, draft, resolver = identity_fixture(compiler)
    operations = [op("members", text, target="human", mode="replace", value=["季晨", "季晨-测试"])]
    proposal = dict(route="related", draft=1, ops=operations, ask=None) if shape == "replace" else dict(
        route="ambiguous", draft=1, ops=[], ask="identity")
    before = draft.model_dump()
    edit, _ = compile_operations(proposal, replace(context, text=text), [draft], resolver)
    assert edit.action == "edit" and edit.add_references == ["ji-qa"]
    assert not edit.remove_references and not edit.confirm_after_edit
    assert edit.semantic_metrics.get("identityAnswerBinding") == {
        "reference": "季晨", "candidateId": "ji-qa", "revision": draft.revision}
    assert draft.model_dump() == before


@pytest.mark.parametrize("text", ["季晨不要测试的", "不是季晨-测试", "如果选季晨-测试",
    "同事说就选季晨-测试", "选季晨-测试吗？", "群名叫就选季晨-测试", "用途是就选季晨-测试",
    "选季晨-测试或者季晨-设计", "就选季晨-测试，拉上何嘉", "就选季晨-测试并建群",
    "季晨要测试的，另一个删掉", "季晨要测试的，真人上限调成五个", "那位就行"])
def test_choice_recovery_never_drops_tail_or_negation(compiler, text):
    context, draft, resolver = identity_fixture(compiler)
    edit, _ = compile_operations(dict(route="ambiguous", draft=1, ops=[], ask="identity"),
                                replace(context, text=text), [draft], resolver)
    assert edit.action == "clarify" and not edit.add_references


@pytest.mark.parametrize("variant", ["stale", "no_question", "no_candidates", "multiple_drafts",
    "other_group", "other_actor", "paused", "created", "missing_roster", "nonempty_ambiguous"])
def test_identity_binding_requires_live_current_scope(compiler, variant):
    context, draft, resolver = identity_fixture(compiler)
    drafts = [draft]
    proposal = dict(route="ambiguous", draft=1, ops=[], ask="identity")
    if variant == "stale":
        draft.pending_questions[0]["revision"] = draft.revision - 1
    elif variant == "no_question":
        draft.pending_questions = []
    elif variant == "no_candidates":
        draft.unresolved = []
    elif variant == "multiple_drafts":
        drafts.append(draft.model_copy(update={"id": "other"}))
    elif variant == "other_group":
        context = replace(context, origin_group_key="other")
    elif variant == "other_actor":
        context = replace(context, requester_id="other")
    elif variant == "paused":
        draft.dialogue_state = "paused"
    elif variant == "created":
        draft.status = "created"
    elif variant == "missing_roster":
        context = replace(context, group_members=tuple(p for p in context.group_members if p["id"] != "ji-qa"))
    elif variant == "nonempty_ambiguous":
        proposal["ops"] = [op("control", "建群", mode="create")]
    edit, _ = compile_operations(proposal, replace(context, text="就选季晨-测试"), drafts, resolver)
    assert edit.action == "clarify" and not edit.add_references


def test_wrong_model_person_and_invalid_sibling_are_not_discarded(compiler):
    bound = identity_fixture(compiler)
    text = "季晨要测试的，名单里那个季晨-测试"
    for operations in (
        [op("members", text, target="human", mode="replace", value=["季晨", "季晨-设计"])],
        [op("members", text, target="human", mode="replace", value=["季晨", "季晨-测试"]),
         op("count", "五个Agent", target="agent", mode="exact", value=5)],
    ):
        edit = compile_(bound, text, operations)
        assert edit.action == "clarify" and not edit.add_references


@pytest.mark.parametrize("reason", ["我还要核对", "我还需要核对一下", "我还没看完方案"])
def test_pause_review_reason_is_not_a_second_query(compiler, reason):
    text = "名单先留着，暂时别建群，" + reason
    edit = compile_(compiler, text, [op("members", "名单先留着", target="human", mode="keep"),
        op("control", "暂时别建群", mode="pause"), op("query", reason, mode="status")])
    assert edit.action == "pause" and not edit.query_after_edit
    assert not edit.remove_references and not edit.add_references
    assert "deferred_review_reason" in edit.semantic_metrics["normalizations"]


@pytest.mark.parametrize("reason", ["查看名单", "我还要核对谁在群里", "帮我核对一下", "解释方案一"])
def test_genuine_queries_are_not_discarded_to_execute_pause(compiler, reason):
    edit = compile_(compiler, "暂停建群，" + reason, [op("control", "暂停建群", mode="pause"),
        op("query", reason, mode="status")])
    assert edit.action == "clarify"


def test_choice_real_pending_state_replay_and_confirm_gate(setup, monkeypatch):
    service, context, groups = setup
    context = replace(context, group_members=(*context.group_members, *EXTRA,
        {"id": "ye-sales", "displayName": "叶衡-销售", "actorType": "human"},
        {"id": "ye-rd", "displayName": "叶衡-研发", "actorType": "human"}))
    prior = seed(service, context)
    request = replace(context, text="请把季晨和叶衡都加上", message_id="identity-request")
    prior = service.apply(request, ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": "identity"}),
                          draft_id=prior.id, expected_revision=prior.revision)
    assert set(prior.pending_requirements[0]["references"]) == {"季晨", "叶衡"}
    async def model(*args, **kwargs):
        return kwargs["parse_output"](json.dumps(dict(route="ambiguous", draft=1, ops=[], ask="identity"))), {}
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", model)
    current = replace(context, text="季晨要测试的，名单里那个季晨-测试", message_id="identity-answer")
    edit, mode = asyncio.run(service.interpret(current, prior, route_candidates=[prior]))
    saved = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert "ji-qa" in {p.directory_id for p in saved.participants}
    assert saved.pending_requirements[0]["references"] == ["叶衡"]
    assert saved.pending_requirements and not groups
    assert service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision) == saved
    assert service.repository.load(current) == saved
    confirmed = service.apply(replace(context, text="确认建群", message_id="identity-confirm"),
        ParticipantEdit(action="confirm"), draft_id=saved.id, expected_revision=saved.revision)
    assert confirmed.status == "needs_input" and not groups


@pytest.mark.parametrize("change", ["revision", "current_roster", "forged_binding"])
def test_transaction_rechecks_binding_even_without_optional_cas(setup, change):
    service, context, groups = setup
    context = replace(context, group_members=(*context.group_members, *EXTRA))
    prior = seed(service, context)
    prior = service.apply(replace(context, text="拉上季晨", message_id="pending-bind"),
        ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": "identity"}), draft_id=prior.id)
    current = replace(context, text="季晨要测试的", message_id="bound-edit")
    edit, mode = compile_operations(dict(route="ambiguous", draft=1, ops=[], ask="identity"),
                                   current, [prior], service.resolver)
    assert edit.action == "edit"
    if change == "revision":
        service.apply(replace(context, text="群名改为复盘小组", message_id="newer-edit"),
            ParticipantEdit(action="edit", display_name="复盘小组", name_source="explicit"), draft_id=prior.id)
    elif change == "current_roster":
        current = replace(current, group_members=tuple(p for p in current.group_members if p["id"] != "ji-qa"))
    else:
        edit.semantic_metrics["identityAnswerBinding"]["candidateId"] = "ji-design"
    before = service.repository.load(context).model_dump()
    with pytest.raises(ValueError, match="draft_revision_conflict"):
        service.apply(current, edit, mode, draft_id=prior.id)
    assert service.repository.load(context).model_dump() == before and not groups


@pytest.mark.parametrize("phrase", ["包括我", "也包括我自己", "包括我在内"])
@pytest.mark.parametrize("value", [["梁清"], ["owner"]])
def test_already_included_requester_is_not_an_extra_roster_write(compiler, phrase, value):
    compiler[1].pending_questions = [{"field": "human_members", "revision": compiler[1].revision}]
    text = "真人最多两位，" + phrase
    edit = compile_(compiler, text, [op("count", "真人最多两位", target="human", mode="max", value=2),
        op("members", phrase, target="human", mode="add", value=value)])
    assert edit.action == "edit" and edit.max_humans == 2
    assert not edit.add_references and not edit.remove_references
    assert "requester_already_included" in edit.semantic_metrics["normalizations"]


@pytest.mark.parametrize("phrase,value", [("包括我和何嘉", ["梁清", "何嘉"]),
    ("包括我", ["何嘉"]), ("别包括我", ["梁清"]), ("包括我", ["梁清", "查勇"])])
def test_requester_noop_never_discards_other_objects_or_negation(compiler, phrase, value):
    edit = compile_(compiler, "真人最多两位，" + phrase, [
        op("count", "真人最多两位", target="human", mode="max", value=2),
        op("members", phrase, target="human", mode="add", value=value)])
    assert "requester_already_included" not in edit.semantic_metrics.get("normalizations", [])


def test_requester_noop_is_verified_in_real_persisted_references(setup):
    service, context, groups = setup
    prior = seed(service, context)
    current = replace(context, text="真人最多两位，包括我", message_id="self-included")
    edit, mode = compile_operations(dict(route="related", draft=1, ask=None, ops=[
        op("count", "真人最多两位", target="human", mode="max", value=2),
        op("members", "包括我", target="human", mode="add", value=["梁清-新品负责人"])]),
        current, [prior], service.resolver)
    saved = service.apply(current, edit, mode, draft_id=prior.id, expected_revision=prior.revision)
    assert saved.references == prior.references and saved.participants == prior.participants
    assert saved.max_humans == 2 and saved.status == "needs_input" and not groups
