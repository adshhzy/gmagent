"""Exact-size alternatives remain real, unique and within hard policy limits."""
import asyncio
from unittest.mock import AsyncMock

from gmagent.group_formation.participant_agents import ParticipantAgentResolver
from gmagent.group_formation.participant_operations import OperationResult, compile_operations
from gmagent.group_formation.recommender import (
    _bounded_roster_alternatives, _pareto_frontier, recommend_teams,
)
from gmagent.group_formation.schema import (
    AgentDirectorySnapshot, AgentMatch, DirectoryAgent, GroupBrief, TeamRecommendation,
)
from gmagent.group_formation.service import GroupFormationService
from scripts.evaluate_participant_operations import fixture_context


def team(name, *, score=85, cost=4, missing=(), covered=("research",), optional=()):
    return TeamRecommendation(
        id=name, label="balanced", score=score, estimated_cost=cost, currency="CNY",
        required_coverage=1 if not missing else .5, explanation="合成团队",
        missing_required_capabilities=list(missing),
        covered_required_capabilities=list(covered), covered_optional_capabilities=list(optional),
        agents=[AgentMatch(agent_id=name, display_name=name, contribution_score=score,
                           estimated_cost=cost, reason="合成能力")],
    )


def snapshot():
    return AgentDirectorySnapshot(version="test-alternatives", agents=[
        DirectoryAgent(id=f"a{i}", display_name=f"Research{i}",
                       capabilities=[{"id": "research", "name": "research"}],
                       pricing={"estimatedCostPerRun": 1 + i / 10})
        for i in range(5)
    ])


def brief():
    return GroupBrief(goal="research", required_capabilities=[{"id": "research"}],
                      constraints={"minAgents": 2, "maxAgents": 2})


def recommend(b=None, *, alternatives=True, catalog=None, page=0):
    return recommend_teams(b or brief(), catalog or snapshot(), tenant_id="t", platform="test",
                           requester_id="owner", requester_permissions=[],
                           max_recommendations=3, recommendation_page=page,
                           preserve_alternatives=alternatives)


def test_equal_metric_rosters_cannot_mutually_eliminate_the_entire_frontier():
    a, b = team("a"), team("b")
    assert [x.id for x in _pareto_frontier([b, a])] == ["a"]
    assert [x.id for x in _pareto_frontier([a, b])] == ["a"]


def test_equal_metric_distinct_rosters_can_be_explicit_alternatives():
    a, b = team("a"), team("b")
    assert {x.id for x in _bounded_roster_alternatives([a], [a, b])} == {"a", "b"}


def test_strict_coverage_improvement_wins_regardless_of_identifier_order():
    for strong_id, weak_id in [("z", "a"), ("a", "z")]:
        strong = team(strong_id, optional=("review",))
        weak = team(weak_id)
        assert [x.id for x in _pareto_frontier([weak, strong])] == [strong_id]
        assert [x.id for x in _pareto_frontier([strong, weak])] == [strong_id]


def test_alternatives_do_not_lower_coverage_quality_or_allow_large_cost_increases():
    best = team("best", optional=("review",))
    close = team("close", score=82, cost=5, optional=("review",))
    lower_quality = team("weak", score=79, optional=("review",))
    expensive = team("expensive", cost=6.1, optional=("review",))
    lost_optional = team("lost-optional")
    lost_required = team("lost-required", missing=("research",), covered=(), optional=("review",))
    pool = [best, close, lower_quality, expensive, lost_optional, lost_required]
    assert {x.id for x in _bounded_roster_alternatives([best], pool)} == {"best", "close"}


def test_roster_duplicate_with_different_id_is_not_an_extra_choice():
    a = team("a")
    duplicate = a.model_copy(update={"id": "duplicate"})
    assert len(_bounded_roster_alternatives([a], [a, duplicate])) == 1


def test_exact_size_offers_real_unique_alternatives_without_padding():
    result = recommend()
    assert len(result.recommendations) == 3
    rosters = [frozenset(a.agent_id for a in p.agents) for p in result.recommendations]
    assert len(set(rosters)) == 3
    assert all(len(r) == 2 for r in rosters)
    assert all(not p.missing_required_capabilities for p in result.recommendations)


def test_ordinary_default_recommendation_keeps_pareto_filter():
    result = recommend(alternatives=False)
    assert len(result.recommendations) == 1


def test_permission_budget_exclusion_and_pins_remain_hard_with_alternatives():
    catalog = snapshot()
    catalog.agents[-1].required_permissions = ["restricted"]
    b = brief()
    b.required_agent_ids = ["a0"]
    b.excluded_agent_ids = ["a3"]
    b.constraints.max_estimated_cost = 2.2
    result = recommend(b, catalog=catalog)
    assert result.recommendations
    assert len(result.recommendations) <= 2
    for p in result.recommendations:
        ids = {a.agent_id for a in p.agents}
        assert "a0" in ids and not ids.intersection({"a3", "a4"})
        assert len(ids) == 2 and p.estimated_cost <= 2.2


def test_infeasible_exact_size_is_not_filled_with_invalid_agents():
    b = brief()
    b.constraints.min_agents = b.constraints.max_agents = 6
    assert recommend(b).recommendations == []


def test_unique_available_team_is_not_duplicated_to_fill_three_cards():
    catalog = snapshot().model_copy(update={"agents": snapshot().agents[:2]})
    assert len(recommend(catalog=catalog).recommendations) == 1


def test_next_page_can_present_other_real_exact_size_rosters():
    first = {p.id for p in recommend(page=0).recommendations}
    second = {p.id for p in recommend(page=1).recommendations}
    assert len(first) == len(second) == 3 and first != second


def test_participant_bridge_reuses_brief_and_requests_alternatives_only_for_exact_size():
    class Directory:
        def snapshot(self):
            return snapshot()

    service = GroupFormationService(Directory(), store=None)
    service.recommend_async = AsyncMock(side_effect=AssertionError("must reuse brief"))
    prior = service.recommend_brief(brief(), tenant_id="t", platform="test",
                                    requester_id="owner", requester_permissions=[])
    original = prior.model_dump()
    context, _, _ = fixture_context({"id": "alternatives", "text": "再加一个", "fixture": "mixed"})
    result = asyncio.run(ParticipantAgentResolver(service).recommend(
        context, "research", 3, target_count=3, reuse_brief=True, prior_recommendation=prior))
    assert result and len(result.recommendations) == 3
    assert all(len(p.agents) == 3 for p in result.recommendations)
    assert prior.model_dump() == original
    service.recommend_async.assert_not_called()


def test_recommendation_count_error_is_not_misreported_as_selecting_a_card():
    context, drafts, resolver = fixture_context({
        "id": "proposal-count", "text": "给一些三个Agent的方案", "fixture": "mixed"})
    result = OperationResult.model_validate({"route": "related", "draft": 1, "ask": None,
        "ops": [{"op": "recommend", "target": None, "mode": "first", "value": 3,
                 "evidence": context.text}]})
    edit, _ = compile_operations(result, context, drafts, resolver)
    assert edit.action == "clarify"
    assert "方案套数与成员人数" in edit.clarification_reason
    assert "按当前编号选择" not in edit.clarification_reason
    assert edit.selected_agent_proposal is None and not edit.confirm_after_edit
