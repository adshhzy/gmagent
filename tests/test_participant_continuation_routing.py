"""Bounded participant continuation contracts; no live LLM or IM effects."""
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from gmagent.group_formation.continuation import compact_draft, is_recent, route_plan, window_seconds
from gmagent.group_formation.participants import (
    ParticipantEdit, parse_participant_edit, participant_edit_output_schema,
)
from gmagent.group_formation.participant_operations import parse_operation_result
from test_group_formation_participants import setup, send
from test_group_formation_participants_core import core_fixture, event


def test_generic_help_start_owns_human_draft_without_inferred_agents(setup):
    service, ctx, groups = setup
    ctx = replace(ctx, text="帮忙建一个数据分析群")
    assert route_plan(service, ctx)["kind"] == "start"
    draft, _ = send(service, ctx)
    assert draft.agent_policy == "not_requested"
    assert not draft.agent_recommendation
    assert all(person.kind == "human" for person in draft.participants)
    assert draft.status == "needs_input" and not groups


def test_numbered_partial_purpose_answer_keeps_member_question(setup):
    service, ctx, groups = setup
    draft, _ = send(service, ctx, "帮忙建一个群")
    answer = replace(ctx, message_id="purpose-answer", text="1) 群用途是数据分析复盘")
    plan = route_plan(service, answer)
    assert plan["kind"] == "strong" and plan["draft"].id == draft.id
    updated, _ = send(service, answer)
    assert updated.id == draft.id and updated.purpose == "数据分析复盘"
    assert updated.status == "needs_input"
    assert any(question["field"] == "human_members" for question in updated.pending_questions)
    assert not groups


def test_short_window_weak_answer_is_scoped_to_requester(setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, "帮忙建一个数据分析群")
    continuation = replace(ctx, message_id="weak-answer", text="我们主要聊本月数据复盘")
    plan = route_plan(service, continuation)
    assert plan["kind"] == "weak"
    assert [item.id for item in plan["drafts"]] == [draft.id]
    other = replace(continuation, requester_id="finance", requester_name="何嘉")
    assert route_plan(service, other) is None
    assert service.repository.load(other) is None


def test_expired_weak_chat_is_cheap_but_explicit_resume_remains_available(setup, monkeypatch):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: draft.last_related_at + 181)
    assert not is_recent(draft)
    assert route_plan(service, replace(ctx, text="我们主要聊本月数据复盘")) is None
    resume = route_plan(service, replace(ctx, text="继续刚才的建群"))
    assert resume["kind"] == "strong" and resume["draft"].id == draft.id
    assert service.continuation_metrics["llmCalls"] == 0


def test_pause_stops_weak_routing_and_retains_resumable_draft(setup):
    service, ctx, _ = setup
    first, _ = send(service, ctx)
    paused, _ = send(service, ctx, "暂停建群", "pause-message")
    assert paused.id == first.id and paused.dialogue_state == "paused"
    assert not is_recent(paused)
    assert route_plan(service, replace(ctx, text="我们主要聊本月数据复盘")) is None
    assert route_plan(service, replace(ctx, text="回到建群流程"))["kind"] == "strong"


@pytest.mark.parametrize("text", [
    "可以把 Agent 上限调到4个吗？", "能否拉上何嘉？", "群名叫「研发讨论」",
    "真人最多4人，不要改Agent数量", "继续建群，Agent数目增加到4个", "查看当前名单，再拉何嘉",
])
def test_partial_keywords_do_not_bypass_semantic_scope(setup, text):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    edit, complete = service.parse(replace(ctx, text=text), draft)
    if text == "群名叫「研发讨论」":
        # GF-13: complete, explicitly delimited naming is now safely parsed
        # locally. The prior requirement to use an LLM was an implementation
        # constraint, not business authority; retain stronger state assertions.
        assert complete is True
        assert edit.display_name == "研发讨论" and edit.name_source == "explicit"
        assert not edit.add_references and not edit.remove_references and not edit.refresh_agents
        changed = service.apply(replace(ctx, text=text, message_id="quoted-name-contract"), edit)
        assert changed.id == draft.id and changed.purpose == draft.purpose
        assert changed.participants == draft.participants and changed.agent_policy == draft.agent_policy
    else:
        assert complete is False


def test_independent_requesters_can_each_continue_their_own_draft(setup):
    service, ctx, _ = setup
    first, _ = send(service, ctx)
    other = replace(ctx, requester_id="finance", requester_name="何嘉", message_id="other-start")
    second, _ = send(service, other, "帮忙建一个成本复盘群")
    assert first.id != second.id
    own_plan = route_plan(service, replace(ctx, text="群用途是销售复盘"))
    other_plan = route_plan(service, replace(other, text="群用途是成本复盘"))
    assert own_plan["draft"].id == first.id
    assert other_plan["draft"].id == second.id
    assert service.repository.load(ctx, second.id) is None


def test_two_drafts_reject_bare_choice_and_accept_exact_reply(setup):
    service, ctx, _ = setup
    first, _ = send(service, ctx)
    second_ctx = replace(ctx, message_id="second-start", text="另外帮忙建一个成本复盘群")
    assert route_plan(service, second_ctx)["kind"] == "start"
    second, _ = send(service, second_ctx)
    before = {draft.id: draft.model_dump() for draft in service.repository.list_drafts(ctx)}
    plan = route_plan(service, replace(ctx, message_id="ambiguous-answer", text="第二个吧"))
    assert plan["kind"] == "ambiguity"
    assert {draft.id for draft in plan["drafts"]} == {first.id, second.id}
    specific = route_plan(service, replace(ctx, text="就这些", reply_to_message_id=ctx.message_id))
    assert specific["kind"] == "strong" and specific["draft"].id == first.id
    assert {draft.id: draft.model_dump() for draft in service.repository.list_drafts(ctx)} == before


def test_unrelated_llm_result_does_not_mutate_or_refresh_draft(setup, monkeypatch):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    before = service.repository.load(ctx).model_dump()
    calls = []

    async def unrelated(request, **kwargs):
        calls.append(request)
        return ParticipantEdit(action="ignore"), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", unrelated)
    edit, mode = asyncio.run(service.interpret(
        replace(ctx, text="午饭就吃面条吧", message_id="ordinary-message"), draft,
        route_candidates=[draft],
    ))
    assert edit.action == "ignore" and mode == "llm_unrelated"
    assert len(calls) == 1 and calls[0]["text"] == "午饭就吃面条吧"
    assert calls[0]["drafts"][0]["n"] == 1
    assert service.continuation_metrics["unrelated"] == 1
    assert service.repository.load(ctx).model_dump() == before


def test_compact_prompt_excludes_diagnostics_and_bounds_recent_context(setup, monkeypatch):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    secret = "diagnostic-must-not-enter-continuation-prompt"
    recommendation = SimpleNamespace(
        brief=SimpleNamespace(private_debug=secret),
        recommendations=[SimpleNamespace(id="proposal-1", explanation="说明" * 1000,
            agents=[SimpleNamespace(agent_id="data-agent", display_name="DataAgent", reason="理由" * 1000)])],
    )
    compact_input = draft.model_copy(update={"agent_recommendation": recommendation})
    projected = compact_draft(compact_input)
    assert secret not in json.dumps(projected)
    assert "agentRecommendation" not in projected and "brief" not in projected
    assert len(projected["proposals"][0]["explanation"]) <= 240
    assert len(projected["proposals"][0]["agents"][0]["reason"]) <= 160
    calls = []

    async def capture(request, **kwargs):
        calls.append((request, kwargs))
        return ParticipantEdit(action="ignore"), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", capture)
    recent = [{"text": f"普通聊天 {i}"} for i in range(12)]
    asyncio.run(service.interpret(replace(ctx, text="午饭就吃面条吧",
        external_context={"participantRecentConversation": recent}), compact_input,
        route_candidates=[compact_input]))
    assert len(calls) == 1
    request, options = calls[0]
    assert request["recent"] == [{"people": [], "peopleCount": 0}] * 3
    assert "普通聊天" not in json.dumps(request, ensure_ascii=False)
    assert secret not in json.dumps(request)
    assert options["retry_limit"] == 0 and options["retry_structured_output"] is False
    assert options["parse_output"] is parse_operation_result
    assert options["max_output_tokens"] == 1024  # GF-33 compound-output ceiling.


def test_weak_answer_parsed_once_and_reused_through_standalone_module(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    calls = []

    async def parse_answer(request, **kwargs):
        calls.append(request)
        return ParticipantEdit(action="edit", purpose="本月数据复盘"), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", parse_answer)

    async def run():
        first = await core.ingest_group_formation_event(event(1, "帮忙建一个群"))
        draft = first["analysis"]["groupDraft"]
        runtime = core.get_runtime(first["group"]["groupKey"])
        answer = event(2, "我们主要聊本月数据复盘").model_copy(update={"force_mock": False})
        with patch.object(runtime.engine, "ingest_message", side_effect=AssertionError("must bypass generic intent")):
            result = await core.ingest_group_formation_event(answer)
        assert result["handled"] is True
        assert result["analysis"]["groupDraft"]["id"] == draft["id"]
        assert result["analysis"]["groupDraft"]["purpose"] == "本月数据复盘"
        assert len(calls) == 1

    asyncio.run(run())


@pytest.mark.parametrize("text", ["好的", "收到", "谢谢大家"])
def test_unthreaded_acknowledgements_do_not_authorize_execution_or_llm(setup, text):
    service, ctx, groups = setup
    draft, _ = send(service, ctx)
    assert route_plan(service, replace(ctx, text=text)) is None
    assert service.continuation_metrics["llmCalls"] == 0 and not groups
    assert service.repository.load(ctx).model_dump() == draft.model_dump()


def test_window_configuration_is_bounded_and_zero_disables_weak_routing(monkeypatch, setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    monkeypatch.setenv("GM_PARTICIPANT_CONTINUATION_WINDOW_SECONDS", "0")
    assert window_seconds() == 0 and not is_recent(draft)
    assert route_plan(service, replace(ctx, text="我们主要聊本月数据复盘")) is None
    monkeypatch.setenv("GM_PARTICIPANT_CONTINUATION_WINDOW_SECONDS", "999999")
    assert window_seconds() <= 1800
    monkeypatch.setenv("GM_PARTICIPANT_CONTINUATION_WINDOW_SECONDS", "invalid")
    assert window_seconds() == 180


def test_strict_edit_output_schema_requires_every_declared_property():
    schema = participant_edit_output_schema()
    assert schema["type"] == "object"
    assert set(schema["required"]) == set(schema["properties"])
    assert schema["additionalProperties"] is False
    assert all("default" not in field for field in schema["properties"].values())
    assert {option["type"] for option in schema["properties"]["maxAgents"]["anyOf"]} == {"integer", "null"}
    # Request fields remain aliases of the runtime parser, not a parallel DTO.
    parsed = ParticipantEdit.model_validate({key: value for key, value in
        ParticipantEdit(action="ignore").model_dump(by_alias=True).items()})
    assert parsed.action == "ignore" and parsed.max_agents is None


@pytest.mark.parametrize("text", ["Agent最近好火", "今天午饭预算多少", "把午饭预算改为五十元"])
def test_paused_draft_does_not_capture_agent_or_lunch_budget_chat(setup, text):
    service, ctx, _ = setup
    send(service, ctx)
    paused, _ = send(service, ctx, "暂停建群", "pause-for-ordinary-chat")
    assert route_plan(service, replace(ctx, text=text)) is None
    assert service.continuation_metrics["llmCalls"] == 0
    assert service.repository.load(ctx).model_dump() == paused.model_dump()


@pytest.mark.parametrize("extra", [{"remove_references": ["何嘉"]}, {"agent_policy": "forbidden"}])
def test_purpose_answer_cannot_authorize_unrequested_removal_or_agent_ban(setup, monkeypatch, extra):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    before = draft.model_dump()

    async def overreach(request, **kwargs):
        return ParticipantEdit(action="edit", target_draft_id=draft.id,
            purpose="本月数据复盘", **extra), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", overreach)
    edit, mode = asyncio.run(service.interpret(
        replace(ctx, text="我们主要聊本月数据复盘", message_id="purpose-not-authority"),
        draft, route_candidates=[draft],
    ))
    assert edit.action == "clarify" and mode == "llm_ungrounded"
    assert not edit.remove_references and edit.agent_policy is None
    assert service.repository.load(ctx).model_dump() == before


@pytest.mark.parametrize("by_alias", [False, True])
def test_provider_string_null_normalizes_only_nullable_scalars(by_alias):
    payload = ParticipantEdit(action="edit").model_dump(by_alias=by_alias)
    nullable = [name for name, field in ParticipantEdit.model_fields.items() if field.default is None]
    for name in nullable:
        field = ParticipantEdit.model_fields[name]
        payload[(field.alias or name) if by_alias else name] = "null"
    parsed = parse_participant_edit(json.dumps(payload))
    assert all(getattr(parsed, name) is None for name in nullable)
    assert parsed.action == "edit" and parsed.add_references == []
    assert parsed.remove_references == [] and parsed.refresh_agents is False


@pytest.mark.parametrize("override", [
    {"action": "null"}, {"action": "execute"}, {"addReferences": "null"},
    {"removeReferences": "null"}, {"refreshAgents": "null"}, {"agentPolicy": "arbitrary"},
    {"maxHumans": "NULL"}, {"addReferences": [None]},
])
def test_string_null_compatibility_does_not_relax_nonnullable_fields_or_enums(override):
    payload = {**ParticipantEdit(action="edit").model_dump(by_alias=True), **override}
    with pytest.raises(ValidationError):
        parse_participant_edit(json.dumps(payload))


@pytest.mark.parametrize("changed", [None, "purpose", "max_humans", "agent_policy"])
def test_llm_snapshot_echo_is_noop_but_ungrounded_changes_remain_rejected(setup, monkeypatch, changed):
    service, ctx, _ = setup
    stored_draft, _ = send(service, ctx)
    draft = stored_draft.model_copy(update={"max_humans": 6, "max_total_members": 10})
    echoes = {name: getattr(draft, name) for name in
        ("purpose", "display_name", "max_humans", "max_total_members", "max_agents", "agent_policy")}
    if changed:
        echoes[changed] = {"purpose": "未提到的全新用途", "max_humans": 99,
                           "agent_policy": "forbidden"}[changed]

    async def echo_with_edit(request, **kwargs):
        return ParticipantEdit(action="edit", target_draft_id=draft.id,
            add_references=["杜妍"], **echoes), {}

    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", echo_with_edit)
    edit, mode = asyncio.run(service.interpret(
        replace(ctx, text="加入杜妍", message_id="echo-test"), draft, route_candidates=[draft]))
    if changed:
        assert edit.action == "clarify" and mode == "llm_ungrounded"
        assert not edit.add_references
    else:
        assert edit.action == "edit" and mode == "llm"
        assert edit.add_references == ["杜妍"]
        assert all(getattr(edit, name) is None for name in echoes)
    assert service.repository.load(ctx).model_dump() == stored_draft.model_dump()
