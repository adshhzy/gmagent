"""Cheap formation count routing and bounded reference safety; no live model."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from gmagent.group_formation.continuation import recent_quantity_targets, route_plan
from test_group_formation_participants import setup, send


def own_message(ctx, text, now, *, message_id="recent-count", **extra):
    return {"messageId": message_id, "authorId": ctx.requester_id, "text": text,
            "timestamp": now, **extra}


def history(ctx, *messages, text="改成3个吧"):
    return replace(ctx, message_id="follow-up", text=text,
                   external_context={"participantRecentConversation": list(messages)})


@pytest.mark.parametrize("text", [
    "再增加两个Agent", "Agent改成2个", "Agent数目增加到4", "再减少两个智能体",
    "请把真人上限调到4人", "总人数改成5人", "可以把Agent上限调到4个吗？",
])
def test_explicit_count_resumes_dormant_draft_without_llm_in_router(setup, monkeypatch, text):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: draft.last_related_at + 600)
    plan = route_plan(service, replace(ctx, text=text))
    assert plan["kind"] == "strong" and plan["draft"].id == draft.id
    assert service.repository.load(ctx).model_dump() == draft.model_dump()
    assert service.continuation_metrics["llmCalls"] == 0


@pytest.mark.parametrize("text", [
    "Agent最近好火", "新闻说Agent数量增加了两个", "如果Agent增加两个会怎么样",
    "今天午饭吃2碗面", "把午饭预算改成50元", "他说再增加两个Agent", "增加2页Agent介绍",
])
def test_dormant_ordinary_chat_is_not_a_quantity_instruction(setup, monkeypatch, text):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: draft.last_related_at + 600)
    assert route_plan(service, replace(ctx, text=text)) is None
    assert service.continuation_metrics["llmCalls"] == 0


@pytest.mark.parametrize("iso_timestamp", [False, True])
def test_recent_missed_count_anchors_dormant_short_correction(setup, monkeypatch, iso_timestamp):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    now = draft.last_related_at + 600
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: now)
    stamp = datetime.fromtimestamp(now - 67, timezone.utc).isoformat() if iso_timestamp else now - 67
    continuation = history(ctx, own_message(ctx, "再增加两个Agent", stamp))
    assert recent_quantity_targets(draft, continuation) == ["agent"]
    plan = route_plan(service, continuation)
    assert plan["kind"] == "strong" and plan["draft"].id == draft.id
    assert service.repository.load(ctx).model_dump() == draft.model_dump()


@pytest.mark.parametrize("change", [
    {"timestamp": -181}, {"timestamp": 1}, {"timestamp": "invalid"},
    {"timestamp": "2026-09-10T09:00:00"}, {"authorId": "other"}, {"timestamp": None},
])
def test_untrusted_stale_or_future_history_cannot_resume_bare_count(setup, monkeypatch, change):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    now = draft.last_related_at + 600
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: now)
    overrides = dict(change)
    if isinstance(overrides.get("timestamp"), (int, float)):
        overrides["timestamp"] += now
    continuation = history(ctx, own_message(ctx, "Agent改成2个", now - 5, **overrides))
    assert recent_quantity_targets(draft, continuation) == []
    assert route_plan(service, continuation) is None


def test_accepted_count_trace_survives_nonnumeric_chitchat_but_not_new_numeric_topic(setup):
    service, ctx, _ = setup
    original, _ = send(service, ctx)
    draft = original.model_copy(update={"routing_trace": {"operations": [
        {"op": "count", "target": "agent", "mode": "exact", "value": 2}]}})
    now = draft.last_related_at
    assert recent_quantity_targets(draft, history(ctx, own_message(ctx, "今天天气不错", now))) == ["agent"]
    assert recent_quantity_targets(draft, history(ctx, own_message(ctx, "午饭先点2碗面", now))) == []
    assert recent_quantity_targets(draft, history(ctx, own_message(ctx, "新闻说Agent增加了2个", now))) == []


def test_missing_timestamp_requires_bound_source_and_recent_draft(setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    trace = own_message(ctx, "Agent改成2个", None, message_id=ctx.message_id)
    assert recent_quantity_targets(draft, history(ctx, trace)) == ["agent"]
    assert recent_quantity_targets(draft, history(ctx, {**trace, "messageId": "not-owned"})) == []
    paused = draft.model_copy(update={"dialogue_state": "paused"})
    assert recent_quantity_targets(paused, history(ctx, trace)) == []


def test_multiple_quantity_subjects_ask_instead_of_guessing(setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    continuation = history(ctx, own_message(ctx, "Agent最多4个，真人最多5人", draft.last_related_at))
    assert recent_quantity_targets(draft, continuation) == ["agent", "human"]
    assert route_plan(service, continuation)["kind"] == "ambiguity"
    assert service.repository.load(ctx).model_dump() == draft.model_dump()


def test_short_quantity_without_referent_asks_only_while_draft_recent(setup, monkeypatch):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    continuation = replace(ctx, text="改成3个吧")
    assert route_plan(service, continuation)["kind"] == "ambiguity"
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: draft.last_related_at + 600)
    assert route_plan(service, continuation) is None


def test_two_dormant_drafts_need_unique_bound_sources_for_explicit_count(setup, monkeypatch):
    service, ctx, _ = setup
    first, _ = send(service, ctx)
    second, second_ctx = send(service, ctx, "另外帮忙建一个成本复盘群", "second-start")
    now = second.last_related_at + 600
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: now)
    edit = replace(ctx, text="再增加两个Agent")
    assert route_plan(service, edit)["kind"] == "ambiguity"
    bound = own_message(ctx, "Agent改成2个", now - 600, message_id=second_ctx.message_id)
    plan = route_plan(service, history(ctx, bound, text=edit.text))
    assert plan["kind"] == "strong" and plan["draft"].id == second.id
    # The same expired source does not authorize short quantities or creation.
    assert route_plan(service, history(ctx, bound))["kind"] == "ambiguity"
    assert route_plan(service, history(ctx, bound, text="确认建群"))["kind"] == "ambiguity"
    competing = own_message(ctx, "真人上限改成5人", now - 610, message_id=ctx.message_id)
    assert route_plan(service, history(ctx, competing, bound, text=edit.text))["kind"] == "ambiguity"
    other = {**bound, "authorId": "stranger"}
    assert route_plan(service, history(ctx, other, text=edit.text))["kind"] == "ambiguity"
    assert {d.id for d in service.repository.list_drafts(ctx)} == {first.id, second.id}


def test_new_empty_pending_questions_own_labelled_answer_not_old_named_group(setup):
    service, ctx, _ = setup
    old, _ = send(service, ctx, "拉韩舟建一个干群")
    fresh, _ = send(service, ctx, "另外建一个群", "empty-start")
    answer = replace(ctx, text="群名：干群，拉黄挺和查勇，讨论下一阶段826SP的事情")
    plan = route_plan(service, answer)
    assert plan["kind"] == "strong" and plan["draft"].id == fresh.id
    assert plan["correlated"] is True
    # A trusted old-card reply always beats the new-draft question focus.
    reply = replace(answer, reply_to_message_id=ctx.message_id)
    assert route_plan(service, reply)["draft"].id == old.id


def test_two_empty_pending_drafts_do_not_invent_focus(setup):
    service, ctx, _ = setup
    send(service, ctx, "帮忙建一个群")
    send(service, ctx, "另外建一个群", "empty-again")
    assert route_plan(service, replace(ctx, text="群名：研发讨论"))["kind"] == "ambiguity"


def test_window_zero_disables_quantity_anaphora_not_explicit_resume(setup, monkeypatch):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    monkeypatch.setenv("GM_PARTICIPANT_CONTINUATION_WINDOW_SECONDS", "0")
    continuation = history(ctx, own_message(ctx, "Agent改成2个", draft.last_related_at))
    assert recent_quantity_targets(draft, continuation) == []
    assert route_plan(service, continuation) is None
    assert route_plan(service, replace(ctx, text="再增加两个Agent"))["kind"] == "strong"
