"""Regression for the September 11 simulator run; no live invitations."""
import asyncio
from dataclasses import replace

import pytest

from formation_contract_assertions import assert_no_execution

from gmagent.group_formation.continuation import route_plan
from gmagent.group_formation.participants import ParticipantEdit
from gmagent.group_formation.participant_operations import compile_operations
from test_group_formation_participants import setup, send


PURPOSE = "我想建一个群去研讨下下一阶段客户项目采购的事情"


def test_initial_purpose_is_not_a_missing_title(setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, PURPOSE)
    assert draft.purpose == "研讨下下一阶段客户项目采购的事情"
    assert "采购" in draft.display_name
    assert not any(q["field"] == "purpose" for q in draft.pending_questions)
    assert any(q["field"] == "human_members" for q in draft.pending_questions)
    assert draft.agent_policy == "not_requested"


def test_unknown_postposed_invitee_does_not_drop_known_person(setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, PURPOSE)
    follow = replace(ctx, text="把韩舟和黄挺拉上", message_id="invite")
    assert route_plan(service, follow)["kind"] == "strong"
    updated, _ = send(service, follow)
    assert updated.id == draft.id
    assert "supply" in {p.directory_id for p in updated.participants}
    assert updated.unresolved[0]["reference"] == "黄挺"


@pytest.mark.parametrize("op_name", ["count", "recommend"])
@pytest.mark.parametrize("text,n", [("给我同时推荐3个Agent入群", 3),
                                    ("再推荐两个合适的Agent", 2)])
def test_agent_quantity_is_not_proposal_quantity(setup, op_name, text, n):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, PURPOSE)
    edit, mode = compile_operations({"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": op_name, "target": "agent", "mode": "exact" if op_name == "count" else "first",
         "value": n, "evidence": text}]}, replace(ctx, text=text), [draft], service.resolver)
    if op_name == "recommend":
        assert_no_execution(edit)
        return
    assert mode == "llm_ops", edit
    assert edit.target_agents == n and edit.refresh_agents
    assert edit.max_recommendations is None and edit.agent_policy == "requested"


@pytest.mark.parametrize("text", ["不要推荐3个Agent入群", "如果推荐3个Agent入群", "他说推荐3个Agent入群"])
def test_quantity_normalization_does_not_authorize_nonrequests(setup, text):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, PURPOSE)
    edit, _ = compile_operations({"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": "recommend", "target": "agent", "mode": "first", "value": 3,
         "evidence": "推荐3个Agent入群"}]}, replace(ctx, text=text), [draft], service.resolver)
    assert edit.action == "clarify" and not edit.refresh_agents


def test_weak_parser_timeout_is_not_unrelated(setup, monkeypatch):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, PURPOSE)
    async def unavailable(*args, **kwargs):
        raise TimeoutError()
    monkeypatch.setattr("gmagent.group_formation.participants.run_structured_skill", unavailable)
    edit, mode = asyncio.run(service.interpret(replace(ctx, text="把韩舟和黄挺拉上"), draft,
                                              route_candidates=[draft]))
    assert edit.action == "clarify" and mode == "llm_unavailable"
    assert edit.semantic_metrics["failureCategory"] == "TimeoutError"


def test_failed_recommendation_survives_unrelated_member_edits(setup):
    service, ctx, _ = setup
    draft, _ = send(service, ctx, PURPOSE)
    failed = replace(ctx, text="给我同时推荐3个Agent入群", message_id="failed")
    result = service.apply(failed, ParticipantEdit(action="clarify", semantic_metrics={"rejectionCode": "proposal"}))
    assert result.pending_requirements and not result.target_agents
    updated, _ = send(service, ctx, "拉上韩舟", "next")
    assert updated.pending_requirements and updated.status == "needs_input"
    confirmed, _ = send(service, ctx, "确认建群", "confirm")
    assert confirmed.status != "created"


def test_six_turn_roster_and_purpose_regression(setup):
    service, ctx, _ = setup
    ctx = replace(ctx, group_members=ctx.group_members + (
        {"id": "cheng", "displayName": "程雨-门店运营", "actorType": "human"},
        {"id": "shi", "displayName": "石磊-内容直播", "actorType": "human"}))
    first, _ = send(service, ctx, PURPOSE)
    second, _ = send(service, ctx, "把程雨和黄挺拉上", "m2")
    request = replace(ctx, text="给我同时推荐3个Agent入群", message_id="m3")
    edit, mode = compile_operations({"route": "related", "draft": 1, "ask": None, "ops": [
        {"op": "count", "target": "agent", "mode": "exact", "value": 3, "evidence": request.text}]},
        request, [second], service.resolver)
    third = service.apply(request, edit, mode)  # No recommender fixture: request must still be retained.
    assert third.target_agents == 3
    send(service, ctx, "拉上石磊", "m4")
    send(service, ctx, "拉上黄挺", "m5")
    final, _ = send(service, ctx, "把程雨和查勇拉上", "m6")
    assert final.id == first.id and final.purpose == first.purpose
    assert {p.directory_id for p in final.participants} == {"owner", "cheng", "shi"}
    assert {p["reference"] for p in final.unresolved} == {"黄挺", "查勇"}
    assert final.agent_policy == "requested" and final.target_agents == 3
