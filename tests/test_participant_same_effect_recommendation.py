"""GF-22: same-source first/count proposals share effects, not decisions.

Only complete, correct proposals drive these positive tests. Both original
operations must survive compilation and persistence. Conversations consume the
actual prior SQLite state; synthetic recommendations never call an LLM or IM.
"""
import asyncio
from copy import deepcopy
from dataclasses import replace
import inspect
import json

import pytest

from gmagent.group_formation.participant_operations import compile_operations
from gmagent.group_formation.participant_agents import ParticipantAgentResolver
from gmagent.group_formation.participant_typed_protocol import parse_typed_result
from gmagent.group_formation.participants import ParticipantEdit, ParticipantFormationService
from gmagent.integration_store import IntegrationStore
from scripts.evaluate_participant_conversations import RecommendationStub
from scripts.evaluate_participant_operations import fixture_context


class RecordingRecommendations(RecommendationStub):
    def __init__(self):
        super().__init__()
        self.observed = []

    async def recommend(self, context, purpose, maximum, **kwargs):
        self.observed.append({"purpose": purpose, "maximum": maximum,
            "target": kwargs.get("target_count"), "count": kwargs.get("max_recommendations", 3),
            "page": kwargs.get("recommendation_page", 0)})
        return await super().recommend(context, purpose, maximum, **kwargs)


def seed(tmp_path, *, target=1, count=5, page=3, with_recommendation=True):
    context, _, _ = fixture_context(dict(id="same-effect-seed", text="建群讨论供应链风险", fixture="start"))
    resolver = RecordingRecommendations()
    recommendation = asyncio.run(resolver.recommend(context, "供应链风险复盘", 5,
        target_count=target, max_recommendations=count, recommendation_page=page))
    service = ParticipantFormationService(IntegrationStore(tmp_path / "same-effect.sqlite3"),
        agent_resolver=resolver)
    prior = service.apply(context, ParticipantEdit(action="start", purpose="供应链风险复盘",
        display_name="采购协作群", add_references=["黄挺"], max_agents=5,
        target_agents=target, agent_policy="requested", refresh_agents=True),
        agent_recommendation=recommendation if with_recommendation else None)
    assert service.repository.load(context) == prior
    if with_recommendation:
        assert len(prior.agent_recommendation.recommendations) == count
        assert prior.agent_recommendation.brief.max_recommendations == count
        assert prior.agent_recommendation.brief.recommendation_page == page
    else:
        assert prior.agent_recommendation is None
    resolver.calls = 0
    resolver.observed.clear()
    return service, context, prior, resolver


def proposal(text, relation, value, *, protocol, reverse=False, include_first=True):
    operations = [dict(op="count", target="agent", mode=relation, value=value, evidence=text)]
    if include_first:
        operations.append(dict(op="recommend", target=None, mode="first", value=None, evidence=text))
    if reverse:
        operations.reverse()
    if protocol == "legacy":
        return dict(route="related", draft=1, ask=None, ops=operations)
    actions = [dict(kind="quantity", target="agent", relation=item["mode"], value=item["value"],
        evidence=item["evidence"]) if item["op"] == "count" else
        dict(kind="recommend", mode="first", count=None, evidence=item["evidence"])
        for item in operations]
    return parse_typed_result(json.dumps(dict(route="related", draft=1, ask=None,
        actions=actions), ensure_ascii=False))


def execute(service, context, prior, proposed, *, expect_shared):
    original = deepcopy(proposed if isinstance(proposed, dict) else proposed.model_dump())
    original_state = prior.model_dump()
    edit, mode = compile_operations(proposed, context, [prior], service.resolver)
    assert (proposed if isinstance(proposed, dict) else proposed.model_dump()) == original
    assert prior.model_dump() == original_state
    assert edit.action == "edit" and edit.refresh_agents
    assert edit.semantic_operations == original["ops"]
    assert edit.semantic_metrics["decisionAudit"]["proposedOperations"] == original["ops"]
    assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == original["ops"]
    assert edit.semantic_metrics["decisionAudit"]["outcome"] == "validated"
    assert edit.semantic_metrics["decisionAudit"]["noEffectOperationIndices"] == []
    if expect_shared:
        quantity_index = next(i for i, item in enumerate(original["ops"]) if item["op"] == "count")
        recommendation_index = next(i for i, item in enumerate(original["ops"]) if item["op"] == "recommend")
        assert edit.semantic_metrics["sharedRecommendationEffects"] == [{
            "recommendationOperationIndex": recommendation_index,
            "quantityOperationIndices": [quantity_index], "mode": "first",
            "preservesProposalCountAndPage": True}]
        assert edit.recommendation_mode == "first" and edit.max_recommendations is None
    else:
        assert not edit.semantic_metrics.get("sharedRecommendationEffects")
        assert edit.recommendation_mode is None
    before_prepare = deepcopy(edit.model_dump())
    calls_before = service.agent_resolver.calls
    recommendation = asyncio.run(service.prepare_agent_recommendation(context, prior, edit))
    assert service.agent_resolver.calls == calls_before + 1
    assert edit.model_dump() == before_prepare
    assert recommendation is not None
    service.apply(context, edit, mode, expected_revision=prior.revision,
        agent_recommendation=recommendation)
    saved = service.repository.load(context)
    assert saved.revision == prior.revision + 1
    assert saved.routing_trace["decisionAudit"]["proposedOperations"] == original["ops"]
    assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == original["ops"]
    assert saved.routing_trace["decisionAudit"]["noEffectOperationIndices"] == []
    assert saved.routing_trace["operations"] == original["ops"]
    if expect_shared:
        assert saved.routing_trace["sharedRecommendationEffects"] == edit.semantic_metrics["sharedRecommendationEffects"]
    assert saved.purpose == prior.purpose and saved.display_name == prior.display_name
    assert saved.references == prior.references
    assert [person.directory_id for person in saved.participants if person.kind == "human"] == [
        person.directory_id for person in prior.participants if person.kind == "human"]
    assert not saved.external_group_id
    return saved


@pytest.mark.parametrize("protocol", ["legacy", "typed"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("count,page", [(3, 0), (5, 3)])
@pytest.mark.parametrize("text,relation,value,target,cap", [
    ("拉两个合适的Agent", "exact", 2, 2, 5),
    ("再增加一个Agent", "delta", 1, 2, 5),
    ("Agent最多四个", "max", 4, 1, 4),
])
def test_shared_first_preserves_each_original_action_and_existing_page(
        tmp_path, protocol, reverse, count, page, text, relation, value, target, cap):
    service, context, prior, resolver = seed(tmp_path, count=count, page=page)
    current = replace(context, text=text, message_id="same-effect-current")
    proposed = proposal(text, relation, value, protocol=protocol, reverse=reverse)
    saved = execute(service, current, prior, proposed, expect_shared=True)
    assert saved.target_agents == target and saved.max_agents == cap
    assert saved.max_agents_source == "explicit"
    assert resolver.calls == 1 and len(resolver.observed) == 1
    assert resolver.observed[0]["target"] == target
    assert resolver.observed[0]["maximum"] == cap
    assert resolver.observed[0]["count"] == count and resolver.observed[0]["page"] == page
    assert "供应链风险复盘" in resolver.observed[0]["purpose"]
    assert len(saved.agent_recommendation.recommendations) == count
    assert saved.agent_recommendation.brief.max_recommendations == count
    assert saved.agent_recommendation.brief.recommendation_page == page
    assert [len(item.agents) for item in saved.agent_recommendation.recommendations] == [target] * count
    assert saved.pending_requirements == []


@pytest.mark.parametrize("protocol", ["legacy", "typed"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("second_has_first", [False, True])
def test_actual_two_turn_chain_establishes_then_increments_target(
        tmp_path, protocol, reverse, second_has_first):
    # Existing unselected recommendations do not establish an actual Agent
    # quantity. The second utterance must consume the first persisted result.
    service, context, prior, resolver = seed(tmp_path, target=None, count=5, page=3)
    assert prior.target_agents is None and prior.selected_agent_ids == []
    first_text = "拉两个合适的Agent"
    first = replace(context, text=first_text, message_id="same-effect-first")
    execute(service, first, prior, proposal(first_text, "exact", 2,
        protocol=protocol, reverse=reverse), expect_shared=True)
    after_first = service.repository.load(context)
    assert after_first.target_agents == 2 and not after_first.pending_requirements
    second_text = "再增加一个Agent"
    second = replace(context, text=second_text, message_id="same-effect-second")
    saved = execute(service, second, after_first, proposal(second_text, "delta", 1,
        protocol=protocol, reverse=reverse, include_first=second_has_first),
        expect_shared=second_has_first)
    assert saved.target_agents == 3 and saved.max_agents == 5
    assert saved.pending_requirements == [] and saved.selected_agent_ids == []
    assert resolver.calls == 2
    assert [(call["target"], call["count"], call["page"]) for call in resolver.observed] == [
        (2, 5, 3), (3, 5, 3)]
    assert len(saved.agent_recommendation.recommendations) == 5
    assert saved.agent_recommendation.brief.recommendation_page == 3
    assert [len(item.agents) for item in saved.agent_recommendation.recommendations] == [3] * 5


class NoNetworkFormationSpy:
    """Stop at the interpreter/ranker boundary, not at the production bridge.

    The fixed synthetic response is only a shape-valid interpreter result.
    Ranking is intentionally observed, not presented as real Agent quality.
    """
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def recommend_async(self, request, **kwargs):
        self.calls.append(("interpret", request.model_dump(), deepcopy(kwargs)))
        return self.response.model_copy(deep=True)

    def recommend_brief(self, brief, **kwargs):
        self.calls.append(("rank", brief.model_dump(), deepcopy(kwargs)))
        return self.response.model_copy(update={"brief": brief})


class RecordingProductionBridge(ParticipantAgentResolver):
    def __init__(self, formation):
        super().__init__(formation)
        self.raw_arguments = []
        self.bound_arguments = []

    async def recommend(self, *args, **kwargs):
        self.raw_arguments.append(deepcopy(kwargs))
        bound = inspect.signature(super().recommend).bind(*args, **kwargs)
        bound.apply_defaults()
        self.bound_arguments.append(deepcopy(bound.arguments))
        return await super().recommend(*args, **kwargs)


@pytest.mark.parametrize("protocol", ["legacy", "typed"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("with_recommendation", [False, True])
@pytest.mark.parametrize("prior_target", [None, 2])
@pytest.mark.parametrize("text,relation,value", [
    ("Agent最多四个", "max", 4), ("拉两个合适的Agent", "exact", 2),
])
def test_real_bridge_count_only_and_shared_first_have_identical_execution_parameters(
        tmp_path, protocol, reverse, with_recommendation, prior_target, text, relation, value):
    service, context, prior, _ = seed(tmp_path, target=prior_target,
        with_recommendation=with_recommendation)
    current = replace(context, text=text, message_id="production-bridge-count")
    _, sample_drafts, _ = fixture_context(dict(id="bridge-synthetic-result", text=text))
    interpreted_response = sample_drafts[0].agent_recommendation
    snapshots = []
    for include_first in (False, True):
        proposed = proposal(text, relation, value, protocol=protocol,
            reverse=reverse, include_first=include_first)
        original = deepcopy(proposed if isinstance(proposed, dict) else proposed.model_dump())
        edit, mode = compile_operations(proposed, current, [prior], service.resolver)
        assert edit.action == "edit" and mode == "llm_ops"
        assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == original["ops"]
        formation = NoNetworkFormationSpy(interpreted_response)
        bridge = RecordingProductionBridge(formation)
        service.agent_resolver = bridge
        response = asyncio.run(service.prepare_agent_recommendation(current, prior, edit))
        assert response is not None and len(bridge.bound_arguments) == 1
        bound = bridge.bound_arguments[0]
        expected_count, expected_page = (5, 3) if with_recommendation else (3, 0)
        expected_target = 2 if relation == "exact" else prior_target
        assert bound["target_count"] == expected_target
        assert bound["max_recommendations"] == expected_count
        assert bound["recommendation_page"] == expected_page
        assert bound["reuse_brief"] is with_recommendation
        assert response.brief.max_recommendations == expected_count
        assert response.brief.recommendation_page == expected_page
        assert sum(call[0] == "interpret" for call in formation.calls) == int(not with_recommendation)
        assert sum(call[0] == "rank" for call in formation.calls) == 1
        snapshots.append((bound, formation.calls, response.brief.model_dump()))
    assert snapshots[0] == snapshots[1]
    # Both observations use the same real initial state; this is a paired
    # execution-contract test, not two sequential user turns or gold resets.
    assert service.repository.load(context) == prior


@pytest.mark.parametrize("protocol", ["legacy", "typed"])
@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_name_and_max_only_preserve_existing_plan_count_without_first(
        tmp_path, protocol, reverse):
    outcomes = []
    for include_first in (False, True):
        # Separate actual stores let each equivalent proposal execute from an
        # identical real initial state, without resetting any conversation.
        service, context, prior, recorder = seed(tmp_path / str(include_first), target=None)
        text = "群名改为评审组，Agent最多四个"
        current = replace(context, text=text, message_id="mixed-name-count")
        count = dict(op="count", target="agent", mode="max", value=4, evidence="Agent最多四个")
        operations = [dict(op="set", target="name", mode=None, value="评审组", evidence="群名改为评审组"), count]
        if include_first:
            operations.append(dict(op="recommend", target=None, mode="first", value=None, evidence="Agent最多四个"))
        if reverse:
            operations.reverse()
        if protocol == "typed":
            actions = [dict(kind="name", value="评审组", evidence=item["evidence"])
                if item["op"] == "set" else dict(kind="quantity", target="agent", relation="max",
                    value=4, evidence=item["evidence"]) if item["op"] == "count" else
                dict(kind="recommend", mode="first", count=None, evidence=item["evidence"])
                for item in operations]
            proposed = parse_typed_result(json.dumps(dict(route="related", draft=1, ask=None,
                actions=actions), ensure_ascii=False))
        else:
            proposed = dict(route="related", draft=1, ask=None, ops=operations)
        edit, mode = compile_operations(proposed, current, [prior], service.resolver)
        assert edit.action == "edit" and mode == "llm_ops"
        assert edit.semantic_metrics["decisionAudit"]["effectiveOperations"] == operations
        assert edit.semantic_metrics["decisionAudit"]["noEffectOperationIndices"] == []
        if include_first:
            assert edit.semantic_metrics["sharedRecommendationEffects"]
        recommendation = asyncio.run(service.prepare_agent_recommendation(current, prior, edit))
        assert recorder.calls == 1
        assert recorder.observed[0]["count"] == 5 and recorder.observed[0]["page"] == 3
        service.apply(current, edit, mode, expected_revision=prior.revision,
            agent_recommendation=recommendation)
        saved = service.repository.load(context)
        assert saved.display_name == "评审组" and saved.purpose == prior.purpose
        assert saved.target_agents is None and saved.max_agents == 4
        assert saved.agent_recommendation.brief.max_recommendations == 5
        assert saved.agent_recommendation.brief.recommendation_page == 3
        assert saved.routing_trace["decisionAudit"]["effectiveOperations"] == operations
        assert saved.pending_requirements == []
        outcomes.append((saved.display_name, saved.purpose, saved.target_agents,
            saved.max_agents, recorder.observed, saved.references,
            [len(item.agents) for item in saved.agent_recommendation.recommendations]))
    assert outcomes[0] == outcomes[1]
