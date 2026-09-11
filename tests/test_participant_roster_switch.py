"""GF-10: roster formats, real group switching and dormant member continuation."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gmagent.group_formation.continuation import route_plan
from gmagent.group_formation.participants import RosterPeopleResolver
from gmagent.integration_schema import IMMessageEvent
from test_group_formation_participants import setup, send
from test_group_formation_participants_core import core_fixture, event


@pytest.mark.parametrize("display,reference", [
    ("仓配-韩川", "韩川"), ("物流-江沐", "江沐"), ("运营-许澄", "许澄"),
    ("事件负责人-程墨", "程墨"), ("财务－罗莎", "罗莎"),
    ("韩川-仓配", "韩川"), ("陆川-数据工程", "陆川"), ("陆川（数据工程）", "陆川"),
])
def test_person_name_is_not_tied_to_display_order(display, reference):
    ctx = SimpleNamespace(group_members=[{"id": "p1", "displayName": display}], requester_permissions=())
    result = RosterPeopleResolver().resolve(reference, ctx)
    assert [p["id"] for p in result] == ["p1"]


def test_roles_are_not_person_aliases_and_duplicate_names_stay_ambiguous():
    ctx = SimpleNamespace(group_members=[
        {"id": "p1", "displayName": "仓配-韩川"},
        {"id": "p2", "displayName": "物流-韩川"},
    ], requester_permissions=())
    resolver = RosterPeopleResolver()
    assert not resolver.resolve("仓配", ctx)
    assert {p["id"] for p in resolver.resolve("韩川", ctx)} == {"p1", "p2"}
    assert [p["id"] for p in resolver.resolve("仓配-韩川", ctx)] == ["p1"]


def test_host_aliases_and_explicit_person_name_are_supported_with_policy_filtering():
    ctx = SimpleNamespace(group_members=[
        {"id": "p1", "displayName": "履约一组", "aliases": ["韩工"], "metadata": {"personName": "韩川"}},
        {"id": "p2", "displayName": "隐私组", "aliases": ["韩工"], "metadata": {"directoryVisible": False}},
        {"id": "bot", "displayName": "机器人", "aliases": ["韩工"], "actorType": "agent"},
    ], requester_permissions=())
    for reference in ("韩工", "韩川"):
        assert [p["id"] for p in RosterPeopleResolver().resolve(reference, ctx)] == ["p1"]


@pytest.mark.parametrize("text", ["拉上韩舟", "拉上黄挺和查勇", "把黄挺和查勇拉上", "去掉何嘉"])
def test_dormant_explicit_members_edit_is_captured_without_router_llm(setup, monkeypatch, text):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: draft.last_related_at + 220)
    plan = route_plan(service, replace(ctx, message_id="after-timeout", text=text))
    assert plan and plan["kind"] == "strong" and plan["draft"].id == draft.id
    assert service.continuation_metrics["llmCalls"] == 0


@pytest.mark.parametrize("text", ["今天天气怎么样", "好的", "如果拉上何嘉会怎样", "他说拉上何嘉", "以后拉上何嘉", "加上预算再算一下"])
def test_dormant_unrelated_or_nonaction_is_not_captured(setup, monkeypatch, text):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: draft.last_related_at + 220)
    assert route_plan(service, replace(ctx, text=text)) is None
    assert service.repository.load(ctx).model_dump() == draft.model_dump()
    assert service.continuation_metrics["llmCalls"] == 0


def test_dormant_members_edit_keeps_group_actor_and_multidraft_scope(setup, monkeypatch):
    service, ctx, _ = setup
    first, _ = send(service, ctx)
    second, _ = send(service, replace(ctx, message_id="second"), "另外建一个成本复盘群")
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: second.last_related_at + 220)
    text = "拉上黄挺和查勇"
    plan = route_plan(service, replace(ctx, text=text))
    assert plan["kind"] == "ambiguity"
    assert {d.id for d in plan["drafts"]} == {first.id, second.id}
    assert route_plan(service, replace(ctx, text=text, requester_id="outsider")) is None
    assert route_plan(service, replace(ctx, text=text, origin_group_key="other")) is None


@pytest.mark.parametrize("text", ["邀请何嘉加入当前群", "把何嘉拉到另一个群", "邀请何嘉参加会议"])
def test_dormant_draft_does_not_take_explicit_other_destinations(setup, monkeypatch, text):
    service, ctx, _ = setup
    draft, _ = send(service, ctx)
    monkeypatch.setattr("gmagent.group_formation.continuation.time.time", lambda: draft.last_related_at + 220)
    assert route_plan(service, replace(ctx, text=text)) is None


def switched_event(index, text, *, group="group-b"):
    payload = event(index, text).model_dump(by_alias=True)
    payload["conversation"] = {"id": group, "name": "履约测试群"}
    payload["members"] = [
        {"id": "owner", "displayName": "梁清", "actorType": "human"},
        {"id": "warehouse", "displayName": "仓配-韩川", "actorType": "human"},
        {"id": "logistics", "displayName": "物流-江沐", "actorType": "human"},
    ]
    return IMMessageEvent.model_validate(payload)


def test_switch_groups_then_timeout_edits_only_new_draft_and_keeps_unknown_people(tmp_path, monkeypatch):
    core = core_fixture(tmp_path, monkeypatch)
    async def run():
        first_event = event(1, "拉韩舟建一个销售复盘群")
        a = await core.ingest_group_formation_event(first_event)
        runtime_a = core.get_runtime(a["group"]["groupKey"])
        ctx_a = core._scenario_dispatch_context(runtime_a, first_event)
        repository = core.participant_formation_service.repository
        before_a = repository.load(ctx_a).model_dump()
        b_event = switched_event(2, "帮我建一个产品洞察群，拉上韩川和江沐")
        b = await core.ingest_group_formation_event(b_event)
        draft = b["analysis"]["groupDraft"]
        assert draft["originGroupKey"] == b["group"]["groupKey"] != a["group"]["groupKey"]
        assert draft["id"] != a["analysis"]["groupDraft"]["id"]
        assert not draft["unresolved"]
        assert {p["directoryId"] for p in draft["participants"]} == {"owner", "warehouse", "logistics"}
        runtime_b = core.get_runtime(b["group"]["groupKey"])
        with patch("gmagent.group_formation.continuation.time.time", return_value=draft["lastRelatedAt"] + 220), \
                patch.object(runtime_b.engine, "ingest_message", side_effect=AssertionError("must bypass generic intent")):
            updated = await core.ingest_group_formation_event(switched_event(3, "拉上黄挺和查勇"))
        latest = updated["analysis"]["groupDraft"]
        assert latest["id"] == draft["id"] and latest["purpose"] == draft["purpose"]
        assert {u["reference"] for u in latest["unresolved"]} == {"黄挺", "查勇"}
        assert {p["directoryId"] for p in latest["participants"]} == {"owner", "warehouse", "logistics"}
        assert repository.load(ctx_a).model_dump() == before_a
        ctx_b = core._scenario_dispatch_context(runtime_b, b_event)
        assert repository.load(ctx_b).references == latest["references"]
        assert repository.load(ctx_b, before_a["id"]) is None
    asyncio.run(run())
