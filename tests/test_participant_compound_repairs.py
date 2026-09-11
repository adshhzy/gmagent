"""New-request, compound-edit and postposed member-exclusion regressions.

Only temporary fixture repositories and mocked parsers are used; no live LLM.
"""
from __future__ import annotations

import asyncio
import copy
from dataclasses import replace

import pytest

from gmagent.group_formation.continuation import route_plan
from gmagent.group_formation.participant_operations import build_operation_context, compile_operations
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup, send


def op(kind, evidence, *, target=None, mode=None, value=None):
    return {"op": kind, "target": target, "mode": mode, "value": value, "evidence": evidence}


def compile_for(service, context, draft, operations):
    return compile_operations({"route": "related", "draft": 1, "ops": operations, "ask": None},
                              context, [draft], service.resolver)


@pytest.mark.parametrize("text", ["另外建一个…群", "另建一个销售复盘群", "再建一个销售复盘群",
                                  "请另外帮我建一个销售复盘群", "另外开个销售讨论群"])
def test_explicit_new_request_creates_independent_draft_without_old_business_state(setup, text):
    service, context, _ = setup
    old, _ = send(service, context)
    before = copy.deepcopy(old.model_dump())
    current = replace(context, text=text, message_id="independent-request")
    assert service.is_new_request(current) and service.claims(current)
    assert route_plan(service, current)["kind"] == "start"
    edit, complete = service.parse(current, old)
    assert complete and edit.action == "start"
    new = service.apply(current, edit, expected_revision=old.revision)
    assert new.id != old.id and not new.references
    assert new.agent_policy == "not_requested" and new.selected_agent_ids == []
    assert service.repository.load(context, old.id).model_dump() == before
    if "…" in text:
        assert new.display_name == "新建协作群"
        assert any(question["field"] == "purpose" for question in new.pending_questions)


@pytest.mark.parametrize("text", ["不要另外建一个群", "如果另外建一个群", "他说另外建一个群"])
def test_non_request_prefix_does_not_gain_explicit_new_authority(setup, text):
    service, context, _ = setup
    send(service, context)
    assert not service.claims(replace(context, text=text))


def test_new_human_request_does_not_inherit_old_agent_budget_context(setup):
    service, context, _ = setup
    old, _ = send(service, context)
    old.agent_policy = "requested"
    old.agent_request = "旧用途机密指令"
    current = replace(context, text="另外建一个成本复盘群，讨论预算", message_id="new-budget")
    edit, complete = service.parse(current, old)
    assert complete and edit.action == "start" and edit.agent_policy is None and not edit.refresh_agents
    purpose = service.agent_purpose(current, old, ParticipantEdit(action="start"))
    assert old.purpose not in purpose and old.agent_request not in purpose


def test_compound_name_members_and_discussion_purpose_are_applied_together(setup, monkeypatch):
    service, context, _ = setup
    old, _ = send(service, context, "帮忙建一个LLM分析群")
    context = replace(context, text="群名：干，拉黄挺和查勇，讨论下一阶段826SP的事情", message_id="compound")

    async def forbidden_live_call(*args, **kwargs):
        raise AssertionError("complete deterministic compound must not call an LLM")

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", forbidden_live_call)
    edit, mode = asyncio.run(service.interpret(context, old))
    assert mode == "deterministic"
    assert edit.display_name == "干" and edit.add_references == ["黄挺", "查勇"]
    assert edit.purpose == "讨论下一阶段826SP的事情"
    changed = service.apply(context, edit, draft_id=old.id, expected_revision=old.revision)
    assert changed.id == old.id and changed.display_name == "干"
    assert changed.purpose == "讨论下一阶段826SP的事情"
    assert changed.references == ["黄挺", "查勇"]
    assert {item["reference"] for item in changed.unresolved} == {"黄挺", "查勇"}


@pytest.mark.parametrize("text", ["群名：干，拉韩舟，讨论下一阶段826SP的事情，群用途是发布协调",
                                  "群名：干，群用途是发布协调，拉韩舟"])
def test_explicit_and_natural_purpose_clauses_are_not_lost_in_compounds(setup, text):
    service, context, _ = setup
    old, _ = send(service, context)
    edit, complete = service.parse(replace(context, text=text), old)
    assert complete and edit.display_name == "干" and edit.add_references == ["韩舟"]
    assert "发布协调" in edit.purpose
    if "讨论" in text:
        assert "讨论下一阶段826SP的事情" in edit.purpose


@pytest.mark.parametrize("text", ["群名：干，拉韩舟，顺便把保密级别设为高", "群名：干，拉韩舟讨论发布计划"])
def test_partial_compound_is_not_misreported_as_complete(setup, text):
    service, context, _ = setup
    old, _ = send(service, context)
    _, complete = service.parse(replace(context, text=text), old)
    assert not complete


@pytest.mark.parametrize("negative", ["不用拉了", "不必再邀请", "无需再加", "不用继续拉"])
def test_postposed_member_exclusion_is_compiled_atomically_with_addition(setup, negative):
    service, context, _ = setup
    old, _ = send(service, context, "拉黄挺和查勇建一个群")
    remove_text = "黄挺和查勇" + negative
    context = replace(context, text=remove_text + "，拉韩舟和程雨", message_id="replace-members")
    _, complete = service.parse(context, old)
    assert not complete  # the deterministic parser must not partially add only
    edit, mode = compile_for(service, context, old, [
        op("members", remove_text, target="human", mode="remove", value=["黄挺", "查勇"]),
        op("members", "拉韩舟和程雨", target="human", mode="add", value=["韩舟", "程雨"]),
    ])
    assert mode == "llm_ops" and edit.remove_references == ["黄挺", "查勇"]
    assert edit.add_references == ["supply", "程雨"]
    changed = service.apply(context, edit, mode, draft_id=old.id, expected_revision=old.revision)
    assert "黄挺" not in changed.references and "查勇" not in changed.references
    assert "supply" in changed.references and "程雨" in changed.references


@pytest.mark.parametrize("text,evidence,mode", [
    ("黄挺不用拉了", "黄挺不用拉了", "add"),
    ("黄挺不用拉了", "黄挺", "add"),
    ("不要移除黄挺", "移除黄挺", "remove"),
    ("不要不拉黄挺", "不拉黄挺", "remove"),
])
def test_member_negation_cannot_be_removed_from_evidence(setup, text, evidence, mode):
    service, context, _ = setup
    old, _ = send(service, context, "拉黄挺建一个群")
    edit, _ = compile_for(service, replace(context, text=text), old,
        [op("members", evidence, mode=mode, value=["黄挺"])])
    assert edit.action == "clarify" and not edit.add_references and not edit.remove_references


def test_member_authority_and_name_must_belong_to_the_same_clause(setup):
    service, context, _ = setup
    old, _ = send(service, context, "拉黄挺建一个群")
    text = "黄挺不用拉了，拉韩舟"
    edit, _ = compile_for(service, replace(context, text=text), old,
        [op("members", text, mode="remove", value=["韩舟"])])
    assert edit.action == "clarify" and not edit.remove_references


@pytest.mark.parametrize("text", ["Agent改成2个", "改成3个吧", "真人设为5位"])
def test_exact_quantity_changes_cannot_become_presence_only_fast_edits(setup, text):
    service, context, _ = setup
    old, _ = send(service, context)
    _, complete = service.parse(replace(context, text=text), old)
    assert not complete
    _, maximum_complete = service.parse(replace(context, text="Agent上限改为3"), old)
    assert maximum_complete


@pytest.mark.parametrize("source,target", [("Agent改成2个", "agent"), ("真人上限4人", "human"),
                                          ("总人数最多6个", "total")])
def test_unique_recent_quantity_subject_is_projected_and_grounded(setup, monkeypatch, source, target):
    service, context, _ = setup
    old, _ = send(service, context)
    old.last_related_at = 1000
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: 1000)
    context = replace(context, text="改成3个吧", external_context={"participantRecentConversation": [
        {"messageId": "quantity-request", "authorId": context.requester_id, "timestamp": 990, "text": source}]})
    payload = build_operation_context(context, [old], service.resolver)
    assert payload["drafts"][0]["quantityTargets"] == [target]
    edit, mode = compile_for(service, context, old,
        [op("count", context.text, target=target, mode="exact", value=3)])
    assert mode == "llm_ops" and getattr(edit, {"agent": "target_agents", "human": "target_humans",
                                               "total": "target_total_members"}[target]) == 3


@pytest.mark.parametrize("problem", ["other_actor", "expired", "newer_budget", "multiple", "paused", "wrong_target"])
def test_implicit_count_never_borrows_untrusted_or_ambiguous_subject(setup, monkeypatch, problem):
    service, context, _ = setup
    old, _ = send(service, context)
    old.last_related_at = 1000
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: 1000)
    recent = [{"messageId": "quantity-request", "authorId": context.requester_id,
               "timestamp": 990, "text": "Agent改成2个"}]
    if problem == "other_actor":
        recent[0]["authorId"] = "someone-else"
    elif problem == "expired":
        recent[0]["timestamp"] = 700
    elif problem == "newer_budget":
        recent.append({"messageId": "lunch", "authorId": context.requester_id, "timestamp": 995, "text": "午饭预算30元"})
    elif problem == "multiple":
        recent[0]["text"] = "Agent改成2个，真人最多4人"
    elif problem == "paused":
        old.dialogue_state = "paused"
    context = replace(context, text="改成3个吧", external_context={"participantRecentConversation": recent})
    edit, _ = compile_for(service, context, old, [op("count", context.text,
        target="human" if problem == "wrong_target" else "agent", mode="exact", value=3)])
    assert edit.action == "clarify" and edit.target_agents is None and edit.target_humans is None


def test_implicit_subject_cannot_hide_currency_units_with_short_evidence(setup, monkeypatch):
    service, context, _ = setup
    old, _ = send(service, context)
    old.last_related_at = 1000
    old.routing_trace = {"operations": [{"op": "count", "target": "agent", "mode": "exact", "value": 2}]}
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: 1000)
    context = replace(context, text="预算改成3元")
    edit, _ = compile_for(service, context, old,
        [op("count", "改成3", target="agent", mode="exact", value=3)])
    assert edit.action == "clarify" and edit.target_agents is None
