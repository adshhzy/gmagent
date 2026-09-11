from __future__ import annotations

from pathlib import Path

import pytest

from gmagent.group_formation.directory import JsonAgentDirectory
from gmagent.group_formation.recommender import (
    _select_recommendation_variants,
    recommend_teams,
)
from gmagent.group_formation.schema import (
    AgentMatch,
    CapabilityRequirement,
    GroupBrief,
    TeamRecommendation,
)


ROOT = Path(__file__).resolve().parents[1]


def team(identifier, size, missing, *, coverage, score=80):
    return TeamRecommendation(
        id=identifier,
        label="partial" if missing else "balanced",
        agents=[AgentMatch(
            agent_id=f"{identifier}-{index}", display_name=f"Agent {index}",
            contribution_score=50, estimated_cost=1, reason="test coverage",
        ) for index in range(size)],
        score=score, required_coverage=coverage,
        missing_required_capabilities=missing,
        estimated_cost=size, currency="CNY", explanation="test team",
    )


def select(teams, *, count=3, page=0):
    return _select_recommendation_variants(
        teams, GroupBrief(goal="analysis and report review"),
        max_recommendations=count, recommendation_page=page,
    )


@pytest.mark.parametrize("count", [1, 3, 5])
@pytest.mark.parametrize("page", [0, 1, 5])
def test_partial_cards_prioritize_mandatory_coverage_before_compactness(count, page):
    candidates = [
        team("half-singleton", 1, ["writing", "review"], coverage=.5, score=99),
        team("two-writer", 2, ["review"], coverage=.75, score=80),
        team("two-reviewer", 2, ["writing"], coverage=.75, score=78),
    ]
    recommendations = select(candidates, count=count, page=page)
    assert recommendations
    assert all(item.required_coverage == .75 for item in recommendations)
    assert all(len(item.agents) == 2 for item in recommendations)
    assert all(item.label == "partial" for item in recommendations)


def test_partial_card_does_not_discard_low_weight_mandatory_needs():
    recommendations = select([
        team("two-gaps", 1, ["mandatory-small-a", "mandatory-small-b"], coverage=.95),
        team("one-gap", 2, ["mandatory-large"], coverage=.5),
    ])
    assert [item.id for item in recommendations] == ["one-gap"]


def test_partial_equal_gap_count_uses_weighted_coverage_before_size():
    recommendations = select([
        team("weak-singleton", 1, ["important"], coverage=.5),
        team("strong-pair", 2, ["less-important"], coverage=.9),
    ])
    assert [item.id for item in recommendations] == ["strong-pair"]


def test_partial_equal_coverage_still_offers_compact_first():
    recommendations = select([
        team("large", 3, ["review"], coverage=.75, score=99),
        team("small", 2, ["review"], coverage=.75, score=70),
    ])
    assert [item.id for item in recommendations] == ["small", "large"]


def test_complete_recommendations_keep_the_original_compact_and_balanced_order():
    recommendations = select([
        team("partial", 1, ["review"], coverage=.75, score=100),
        team("complete-large", 3, [], coverage=1, score=99),
        team("complete-small", 2, [], coverage=1, score=70),
    ])
    assert [item.id for item in recommendations] == ["complete-small", "complete-large"]
    assert [item.label for item in recommendations] == ["compact", "balanced"]


def test_empty_recommendation_pool_stays_empty():
    assert select([]) == []


def sales_brief(*, cap=2):
    return GroupBrief(
        goal="基于销售数据做分析，撰写销售复盘报告，并复核报告质量",
        required_capabilities=[CapabilityRequirement(id=capability) for capability in (
            "data_analysis", "content_writing", "report_generation", "quality_review",
        )],
        constraints={"minAgents": 1, "maxAgents": cap},
    )


def recommend(brief):
    return recommend_teams(
        brief, JsonAgentDirectory(ROOT / "agent_directory" / "agents.json").snapshot(),
        tenant_id="web-chat-simulator", platform="gm-chat-simulator",
        requester_id="user-sales-ivy", requester_permissions=[],
        max_recommendations=5,
    )


def test_actual_sales_directory_shrink_to_two_preserves_best_available_coverage():
    brief = sales_brief()
    result = recommend(brief)
    assert result.recommendations
    assert all(len(item.agents) == 2 for item in result.recommendations)
    assert all(item.required_coverage == .75 for item in result.recommendations)
    assert all(len(item.missing_required_capabilities) == 1 for item in result.recommendations)
    assert result.capability_gaps == result.recommendations[0].missing_required_capabilities
    assert len(brief.required_capabilities) == 4
    assert brief.constraints.max_agents == 2


def test_actual_sales_directory_partial_still_obeys_pinned_and_excluded_agents():
    brief = sales_brief()
    brief.required_agent_ids = ["agent-writer"]
    brief.excluded_agent_ids = ["agent-design", "agent-engineer"]
    result = recommend(brief)
    assert result.recommendations
    for recommendation in result.recommendations:
        agent_ids = {item.agent_id for item in recommendation.agents}
        assert "agent-writer" in agent_ids
        assert not (agent_ids & {"agent-design", "agent-engineer"})
        assert len(agent_ids) <= 2
        assert recommendation.missing_required_capabilities


def test_actual_sales_directory_budget_filter_remains_hard():
    brief = sales_brief()
    brief.constraints.max_estimated_cost = 5
    result = recommend(brief)
    assert result.recommendations
    assert all(item.estimated_cost <= 5 for item in result.recommendations)
    assert all(len(item.agents) <= 2 for item in result.recommendations)


def test_actual_sales_directory_three_people_still_covers_all_requirements():
    result = recommend(sales_brief(cap=3))
    assert result.recommendations
    assert not result.capability_gaps
    assert all(item.required_coverage == 1 for item in result.recommendations)
    assert all(len(item.agents) <= 3 for item in result.recommendations)
