"""Capacity and semantic-cache changes use the same planned roster as apply."""
import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from gmagent.group_formation.continuation import route_plan
from gmagent.group_formation.participants import ParticipantEdit
from test_group_formation_participants import setup, send


def test_capacity_counts_removed_identity_not_only_its_original_spelling(setup):
    service, context, _ = setup
    draft, _ = send(service, context)
    draft.agent_policy = "requested"
    draft.max_agents = 4
    draft.max_total_members = 6
    resolver = AsyncMock()
    service.agent_resolver = resolver
    edit = ParticipantEdit(action="edit", remove_references=["supply"],
                           target_agents=4, refresh_agents=True)
    asyncio.run(service.prepare_agent_recommendation(context, draft, edit))
    assert resolver.recommend.call_args.args[2] == 4
    assert resolver.recommend.call_args.kwargs["target_count"] == 4


def test_cleared_total_cap_is_not_reapplied_to_recommendation(setup):
    service, context, _ = setup
    draft, _ = send(service, context)
    draft.agent_policy = "requested"
    draft.max_agents = 4
    draft.max_total_members = 3
    resolver = AsyncMock()
    service.agent_resolver = resolver
    edit = ParticipantEdit(action="edit", clear_limits=["max_total_members"],
                           target_agents=4, refresh_agents=True)
    asyncio.run(service.prepare_agent_recommendation(context, draft, edit))
    assert resolver.recommend.await_count == 1
    assert resolver.recommend.call_args.args[2] == 4


def test_withdrawing_a_pending_requirement_has_strong_owned_routing(setup):
    service, context, _ = setup
    draft, _ = send(service, context)
    pending_context = replace(context, text="请把林工加上", message_id="pending")
    pending = service.apply(pending_context, ParticipantEdit(action="clarify",
        semantic_metrics={"rejectionCode": "identity"}), draft_id=draft.id)
    request = replace(context, text="撤回上条加人请求", message_id="withdraw")
    plan = route_plan(service, request)
    assert plan["kind"] == "strong" and plan["draft"].id == pending.id
    edit, complete = service.parse(request, pending)
    assert complete and edit.discard_pending_requirement


def test_status_query_explains_all_count_scopes_without_updating_storage(setup):
    service, context, _ = setup
    draft, _ = send(service, context)
    changed = service.apply(replace(context, text="设置人数", message_id="limits"),
        ParticipantEdit(action="edit", max_humans=4, max_agents=3, max_total_members=7,
                        target_humans=3), draft_id=draft.id)
    before = service.repository.load(context, changed.id).model_dump()
    response = service.apply(replace(context, text="三个口径的限制分别是多少", message_id="query"),
        ParticipantEdit(action="query", query_kind="status"), draft_id=changed.id)
    assert "真人：目标 3，上限 4" in response.operation_notice
    assert "Agent：目标 未指定，上限 3" in response.operation_notice
    assert "总成员：目标 未指定，上限 7" in response.operation_notice
    assert service.repository.load(context, changed.id).model_dump() == before


@pytest.mark.parametrize("text", ["查看当前名单", "给我看一眼成员名单", "现在还有谁没确认身份", "三个口径的限制分别是多少"])
def test_whole_readonly_commands_need_no_semantic_roundtrip(setup, text):
    service, context, _ = setup
    draft, _ = send(service, context)
    edit, complete = service.parse(replace(context, text=text), draft)
    assert complete and edit.action == "query" and edit.query_kind == "status"


@pytest.mark.parametrize("text", ["查看当前名单，顺便去掉何嘉", "他说查看当前名单", "查看当前名单并创建"])
def test_readonly_fastpath_never_swallows_additional_edits_or_reported_speech(setup, text):
    service, context, _ = setup
    draft, _ = send(service, context)
    edit, complete = service.parse(replace(context, text=text), draft)
    assert not (complete and edit.action == "query")
