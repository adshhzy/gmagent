from __future__ import annotations

import pytest

from gmagent.group_formation.recommender import recommend_teams
from gmagent.group_formation.retrieval import (
    capability_match_score, capability_retrieval_diagnostics, select_candidate_agents,
)
from gmagent.group_formation.schema import (
    AgentDirectorySnapshot, AgentQuality, CapabilityRequirement, DirectoryAgent,
    DirectoryCapability, GroupBrief, GroupFormationConstraints, SemanticAgentAssessment,
)


def _catalog(size: int) -> list[DirectoryAgent]:
    agents = [DirectoryAgent(
        id=f"agent-data-{index:04d}", display_name=f"Data analyst {index}",
        description="销量 数据分析 库存指标 分析报告", roles=["analyst"],
        capabilities=[DirectoryCapability(id="data_analysis", name="数据分析", level=1)],
        quality=AgentQuality(success_rate_30d=1, reliability_score=1),
    ) for index in range(size - 2)]
    agents.extend(DirectoryAgent(
        id=f"rare-inventory-{index}", display_name=f"Inventory specialist {index}",
        description="专注库存周转和安全库存预测的专业助手",
        capabilities=[DirectoryCapability(
            id="inventory_forecasting", name="库存预测", tags=["库存补货", "stock_forecasting"],
            level=0.7,
        )],
        quality=AgentQuality(success_rate_30d=0.7, reliability_score=0.7),
    ) for index in range(2))
    return agents


def _brief() -> GroupBrief:
    return GroupBrief(
        goal="分析销量数据并完成库存补货预测",
        required_capabilities=[
            CapabilityRequirement(id="data_analysis", weight=1),
            CapabilityRequirement(id="stock_forecasting", weight=0.1),
        ],
        constraints=GroupFormationConstraints(max_agents=2),
    )


@pytest.mark.parametrize("size", [100, 1000])
def test_rare_required_capability_survives_both_candidate_and_team_search(size: int) -> None:
    agents, brief = _catalog(size), _brief()
    selected = select_candidate_agents(agents, brief, budget=20)
    ids = {agent.id for agent in selected}
    assert len(ids) == 20
    assert {"rare-inventory-0", "rare-inventory-1"} <= ids
    assert sum(capability_match_score(agent, "data_analysis") > 0 for agent in selected) >= 2
    result = recommend_teams(
        brief, AgentDirectorySnapshot(version=f"large-{size}", agents=agents),
        tenant_id="test", platform="generic", requester_id="alice", requester_permissions=[],
    )
    assert result.recommendations
    assert not result.capability_gaps
    assert all(team.required_coverage == 1 for team in result.recommendations)
    assert all(any(agent.agent_id.startswith("rare-inventory") for agent in team.agents)
               for team in result.recommendations)


def test_candidate_budget_prioritizes_explicit_members_and_capability_coverage() -> None:
    agents, brief = _catalog(100), _brief()
    brief.required_agent_ids = ["agent-data-0097"]
    selected = select_candidate_agents(
        agents, brief, budget=4, current_agent_ids=[agent.id for agent in agents[:20]],
    )
    assert len(selected) == 4
    assert selected[0].id == "agent-data-0097"
    assert {"rare-inventory-0", "rare-inventory-1"} <= {agent.id for agent in selected}


def test_current_semantic_and_lexical_channels_merge_without_exceeding_budget() -> None:
    agents, brief = _catalog(100), _brief()
    brief.semantic_agent_assessments = [SemanticAgentAssessment(
        agent_id="agent-data-0090", relevance_score=0.99, reason="Relevant specialty",
    )]
    selected = select_candidate_agents(
        agents, brief, budget=8, current_agent_ids=["agent-data-0080"],
    )
    ids = {agent.id for agent in selected}
    assert len(ids) == 8
    assert {"agent-data-0080", "agent-data-0090", "rare-inventory-0"} <= ids


def test_required_capability_reservation_does_not_bypass_hard_filter() -> None:
    agents, brief = _catalog(100), _brief()
    agents[-1].required_permissions = ["inventory.use"]
    agents[-2].visibility = "private"
    result = recommend_teams(
        brief, AgentDirectorySnapshot(version="restricted-large", agents=agents),
        tenant_id="test", platform="generic", requester_id="alice", requester_permissions=[],
    )
    assert result.capability_gaps == ["stock_forecasting"]
    assert result.filter_summary.rejection_reasons["requester_permission_missing"] == 1
    assert result.filter_summary.rejection_reasons["private_agent_not_allowed"] == 1
    assert all(not agent.agent_id.startswith("rare-inventory")
               for team in result.recommendations for agent in team.agents)


def test_impossibly_small_budget_is_bounded_and_deterministic() -> None:
    agents, brief = _catalog(100), _brief()
    brief.required_agent_ids = ["agent-data-0097", "agent-data-0096"]
    selected = select_candidate_agents(agents, brief, budget=1)
    assert [agent.id for agent in selected] == ["agent-data-0097"]
    assert not select_candidate_agents(agents, brief, budget=0)


def test_capability_absence_and_retrieval_omission_are_reported_separately() -> None:
    agents, brief = _catalog(100), _brief()
    truncated = capability_retrieval_diagnostics(agents, agents[:20], brief)
    assert next(item for item in truncated if item["capabilityId"] == "stock_forecasting")["status"] == "retrieval_miss"
    absent = capability_retrieval_diagnostics(agents[:-2], agents[:20], brief)
    assert next(item for item in absent if item["capabilityId"] == "stock_forecasting")["status"] == "unavailable"
