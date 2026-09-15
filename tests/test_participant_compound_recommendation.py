"""Quantity + explicit recommendation is one immutable, atomic proposal.

Synthetic correct proposals drive the positive paths. Incorrect complete batches
are rejection controls, never requests for the backend to repair model output.
Every successive turn consumes the draft persisted by the preceding turn.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_typed_protocol import parse_typed_result
from gmagent.group_formation.participants import ParticipantEdit, ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_participant_operations import fixture_context
from test_participant_operation_iteration import op


def seeded(tmp_path, *, cap=4, target=2):
    context, _, _ = fixture_context(dict(id="compound-seed", text="建群分析技术趋势", fixture="start"))
    _, fixtures, _ = fixture_context(dict(id="synthetic-plans", text="", fixture="mixed"))
    recommendation = fixtures[0].agent_recommendation.model_copy(deep=True)
    recommendation.brief.max_recommendations = 3
    recommendation.brief.recommendation_page = 0
    service = ParticipantFormationService(IntegrationStore(tmp_path / "compound-recommendation.sqlite3"))
    draft = service.apply(context, ParticipantEdit(action="start", purpose="分析技术趋势",
        display_name="技术群", add_references=["黄挺"], agent_policy="requested",
        max_agents=cap, target_agents=target, refresh_agents=True),
        agent_recommendation=recommendation)
    assert service.repository.load(context) == draft
    return service, context, draft


def wire_proposal(operations, protocol):
    if protocol == "legacy":
        return dict(route="related", draft=1, ask=None, ops=deepcopy(operations))
    actions = []
    for item in operations:
        if item["op"] == "count":
            actions.append(dict(kind="quantity", target=item["target"], relation=item["mode"],
                value=item["value"], evidence=item["evidence"]))
        elif item["op"] == "recommend":
            actions.append(dict(kind="recommend", mode=item["mode"], count=item["value"],
                evidence=item["evidence"]))
        else:
            raise AssertionError("typed fixture contains an unhandled action")
    return parse_typed_result(json.dumps(dict(route="related", draft=1, ask=None,
        actions=actions), ensure_ascii=False))


def compile_turn(service, context, prior, text, operations, protocol="legacy"):
    context = replace(context, text=text, message_id=f"compound-turn-{prior.revision + 1}")
    proposed = wire_proposal(operations, protocol)
    original = deepcopy(proposed if isinstance(proposed, dict) else proposed.model_dump())
    edit, route = compile_operations(proposed, context, [prior], service.resolver)
    assert (proposed if isinstance(proposed, dict) else proposed.model_dump()) == original
    audit = edit.semantic_metrics["decisionAudit"]
    assert audit["proposedOperations"] == original["ops"]
    return context, edit, route, original["ops"]


def business(draft):
    return {name: deepcopy(getattr(draft, name)) for name in (
        "purpose", "display_name", "references", "participants", "agent_policy", "max_agents",
        "max_agents_source", "max_humans", "target_humans", "max_total_members", "target_total_members",
        "target_agents", "selected_agent_ids", "agent_recommendation", "external_group_id")}


def recommendation_call(service, context, prior, edit):
    calls = []
    class Resolver:
        async def recommend(self, current, purpose, maximum, **kwargs):
            calls.append(dict(maximum=maximum, **kwargs))
            return None
    service.agent_resolver = Resolver()
    before = deepcopy(edit.model_dump())
    asyncio.run(service.prepare_agent_recommendation(context, prior, edit))
    assert edit.model_dump() == before
    return calls


@pytest.mark.parametrize("protocol", ["legacy", "typed"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("mode,expected_count,expected_page", [("first", 3, 0), ("more", 5, 0), ("refresh", 3, 1)])
def test_explicit_size_and_suggestions_execute_both_original_actions(
        tmp_path, protocol, reverse, mode, expected_count, expected_page):
    service, context, prior = seeded(tmp_path)
    text = "给一些三个Agent的方案"
    operations = [op("count", text, target="agent", mode="exact", value=3),
                  op("recommend", text, mode=mode)]
    if reverse:
        operations.reverse()
    current, edit, route, original = compile_turn(service, context, prior, text, operations, protocol)
    assert edit.action == "edit"
    assert edit.target_agents == 3 and edit.max_agents is None and edit.max_recommendations is None
    assert edit.recommendation_mode == mode and edit.refresh_agents and edit.agent_policy == "requested"
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == original
    assert edit.semantic_metrics.get("noEffectOperationIndices", []) == []
    calls = recommendation_call(service, current, prior, edit)
    assert len(calls) == 1
    assert (calls[0]["maximum"], calls[0]["target_count"], calls[0]["max_recommendations"],
            calls[0]["recommendation_page"]) == (4, 3, expected_count, expected_page)
    result = service.apply(current, edit, route, expected_revision=prior.revision)
    saved = service.repository.load(context)
    assert result == saved and saved.target_agents == 3 and saved.max_agents == prior.max_agents
    assert saved.purpose == prior.purpose and saved.display_name == prior.display_name
    assert saved.references == prior.references and saved.participants == prior.participants
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == original
    assert not saved.external_group_id


@pytest.mark.parametrize("protocol", ["legacy", "typed"])
@pytest.mark.parametrize("reverse", [False, True])
def test_person_count_and_plan_count_have_separate_execution_parameters(tmp_path, protocol, reverse):
    service, context, prior = seeded(tmp_path)
    text = "Agent总共三个，给两套Agent方案"
    operations = [op("count", "Agent总共三个", target="agent", mode="exact", value=3),
                  op("recommend", "给两套Agent方案", mode="more", value=2)]
    if reverse:
        operations.reverse()
    current, edit, route, original = compile_turn(service, context, prior, text, operations, protocol)
    assert edit.action == "edit" and edit.target_agents == 3 and edit.max_recommendations == 2
    calls = recommendation_call(service, current, prior, edit)
    assert len(calls) == 1 and calls[0]["target_count"] == 3 and calls[0]["max_recommendations"] == 2
    service.apply(current, edit, route, expected_revision=prior.revision)
    saved = service.repository.load(context)
    assert saved.target_agents == 3 and saved.max_agents == 4
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == original


@pytest.mark.parametrize("reverse", [False, True])
def test_cap_and_recommendation_do_not_turn_the_cap_into_a_target(tmp_path, reverse):
    service, context, prior = seeded(tmp_path, cap=3)
    text = "Agent上限四个，给更多Agent方案"
    operations = [op("count", "Agent上限四个", target="agent", mode="max", value=4),
                  op("recommend", "给更多Agent方案", mode="more")]
    if reverse:
        operations.reverse()
    current, edit, route, _ = compile_turn(service, context, prior, text, operations)
    assert edit.action == "edit" and edit.max_agents == 4 and edit.target_agents is None
    calls = recommendation_call(service, current, prior, edit)
    assert len(calls) == 1 and calls[0]["target_count"] == 2 and calls[0]["maximum"] == 4
    service.apply(current, edit, route, expected_revision=prior.revision)
    saved = service.repository.load(context)
    assert saved.max_agents == 4 and saved.target_agents == 2


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_target_and_cap_reject_entire_recommendation_batch(tmp_path, reverse):
    service, context, prior = seeded(tmp_path, cap=2)
    text = "给一些三个Agent的方案"
    operations = [op("count", text, target="agent", mode="exact", value=3),
                  op("recommend", text, mode="more")]
    if reverse:
        operations.reverse()
    current, edit, route, original = compile_turn(service, context, prior, text, operations)
    assert edit.action == "clarify" and not edit.refresh_agents
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert recommendation_call(service, current, prior, edit) == []
    result = service.apply(current, edit, route, expected_revision=prior.revision)
    saved = service.repository.load(context)
    assert business(saved) == business(prior)
    # A read-only clarification carries its audit in the response, without
    # manufacturing a database write solely to persist diagnostic metadata.
    assert result.routing_trace["decisionAudit"]["proposedOperations"] == original
    assert result.routing_trace["decisionAudit"]["effectiveOperations"] == []


@pytest.mark.parametrize("text,count_mode,count_value,recommend_value", [
    ("给一些三个Agent的方案", "exact", 3, 3),  # Agent人数不是方案套数。
    ("给一些三个Agent的方案", "delta", 3, None),  # 不准纠正delta为exact。
    ("再加入一个Agent", "delta", 1, None),  # 人数增加不是请求更多套方案。
    ("如果给一些三个Agent的方案呢", "exact", 3, None),
    ("不要给一些三个Agent的方案", "exact", 3, None),
    ("他说给一些三个Agent的方案", "exact", 3, None),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_wrong_or_unauthorized_sibling_does_not_execute_legal_prefix(
        tmp_path, text, count_mode, count_value, recommend_value, reverse):
    service, context, prior = seeded(tmp_path)
    operations = [op("count", text, target="agent", mode=count_mode, value=count_value),
                  op("recommend", text, mode="more", value=recommend_value)]
    if reverse:
        operations.reverse()
    current, edit, route, original = compile_turn(service, context, prior, text, operations)
    assert edit.action == "clarify" and not edit.semantic_operations
    assert edit.target_agents is None and edit.max_recommendations is None and not edit.refresh_agents
    assert recommendation_call(service, current, prior, edit) == []
    result = service.apply(current, edit, route, expected_revision=prior.revision)
    saved = service.repository.load(context)
    assert business(saved) == business(prior)
    assert result.routing_trace["decisionAudit"]["proposedOperations"] == original
    assert result.routing_trace["decisionAudit"]["effectiveOperations"] == []


def test_recommendation_cannot_borrow_a_numeric_plan_limit_from_history(tmp_path):
    service, context, prior = seeded(tmp_path)
    text = "给一些三个Agent的方案"
    current, edit, route, _ = compile_turn(service, context, prior, text, [
        op("count", text, target="agent", mode="exact", value=3),
        op("recommend", text, mode="more", value=prior.agent_recommendation.brief.max_recommendations)])
    assert edit.action == "clarify"
    service.apply(current, edit, route, expected_revision=prior.revision)
    assert business(service.repository.load(context)) == business(prior)


@pytest.mark.parametrize("reverse", [False, True])
def test_zero_target_and_requesting_agent_recommendations_are_atomic_conflict(tmp_path, reverse):
    service, context, prior = seeded(tmp_path)
    text = "Agent总共零个，给更多Agent方案"
    operations = [op("count", "Agent总共零个", target="agent", mode="exact", value=0),
                  op("recommend", "给更多Agent方案", mode="more")]
    if reverse:
        operations.reverse()
    current, edit, route, original = compile_turn(service, context, prior, text, operations)
    assert edit.action == "clarify", "order must not choose between forbidden and requested"
    assert not edit.refresh_agents and edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    result = service.apply(current, edit, route, expected_revision=prior.revision)
    assert business(service.repository.load(context)) == business(prior)
    assert result.routing_trace["decisionAudit"]["proposedOperations"] == original


def test_following_delta_uses_the_successfully_persisted_size_without_reset(tmp_path):
    service, context, prior = seeded(tmp_path, cap=4)
    first = "给一些三个Agent的方案"
    current, edit, route, _ = compile_turn(service, context, prior, first, [
        op("count", first, target="agent", mode="exact", value=3),
        op("recommend", first, mode="more")])
    assert edit.action == "edit"
    service.apply(current, edit, route, expected_revision=prior.revision)
    after_first = service.repository.load(context)
    assert after_first.target_agents == 3
    second = "再加入一个Agent"
    current, edit, route, original = compile_turn(service, context, after_first, second, [
        op("count", second, target="agent", mode="delta", value=1)])
    assert edit.action == "edit" and edit.target_agents == 4 and edit.recommendation_mode is None
    service.apply(current, edit, route, expected_revision=after_first.revision)
    saved = service.repository.load(context)
    assert saved.target_agents == 4 and saved.max_agents == 4
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == original
    third = "Agent上限还是四个"
    current, edit, route, _ = compile_turn(service, context, saved, third, [
        op("count", third, target="agent", mode="max", value=4)])
    service.apply(current, edit, route, expected_revision=saved.revision)
    final = service.repository.load(context)
    assert final.target_agents == 4 and final.max_agents == 4 and not final.external_group_id


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_recommendation_modes_are_not_last_write_wins(tmp_path, reverse):
    service, context, prior = seeded(tmp_path)
    text = "Agent总共三个，给更多Agent方案，再换一批Agent方案"
    operations = [op("count", "Agent总共三个", target="agent", mode="exact", value=3),
                  op("recommend", "给更多Agent方案", mode="more"),
                  op("recommend", "再换一批Agent方案", mode="refresh")]
    if reverse:
        operations.reverse()
    current, edit, route, original = compile_turn(service, context, prior, text, operations)
    assert edit.action == "clarify"
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert recommendation_call(service, current, prior, edit) == []
    result = service.apply(current, edit, route, expected_revision=prior.revision)
    assert business(service.repository.load(context)) == business(prior)
    assert result.routing_trace["decisionAudit"]["proposedOperations"] == original


@pytest.mark.parametrize("reverse", [False, True])
def test_unknown_plan_sibling_rejects_size_and_recommendation_together(tmp_path, reverse):
    service, context, prior = seeded(tmp_path)
    text = "给一些三个Agent的方案，再选第六套"
    operations = [op("count", "给一些三个Agent的方案", target="agent", mode="exact", value=3),
                  op("recommend", "给一些三个Agent的方案", mode="more"),
                  op("select", "再选第六套", value=6)]
    if reverse:
        operations.reverse()
    current, edit, route, original = compile_turn(service, context, prior, text, operations)
    assert edit.action == "clarify" and edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == []
    assert recommendation_call(service, current, prior, edit) == []
    result = service.apply(current, edit, route, expected_revision=prior.revision)
    assert business(service.repository.load(context)) == business(prior)
    assert result.routing_trace["decisionAudit"]["proposedOperations"] == original


@pytest.mark.parametrize("reverse", [False, True])
def test_explicit_target_withdrawal_plus_recommendation_retains_the_cap(tmp_path, reverse):
    service, context, prior = seeded(tmp_path)
    text = "取消Agent精确目标，给更多Agent方案"
    operations = [op("count", "取消Agent精确目标", target="agent", mode="clear_target"),
                  op("recommend", "给更多Agent方案", mode="more")]
    if reverse:
        operations.reverse()
    current, edit, route, original = compile_turn(service, context, prior, text, operations)
    assert edit.action == "edit" and edit.clear_limits == ["target_agents"]
    assert edit.target_agents is None and edit.max_agents is None and edit.recommendation_mode == "more"
    calls = recommendation_call(service, current, prior, edit)
    assert len(calls) == 1 and calls[0]["maximum"] == 4 and calls[0]["target_count"] is None
    service.apply(current, edit, route, expected_revision=prior.revision)
    saved = service.repository.load(context)
    assert saved.target_agents is None and saved.max_agents == 4
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == original
