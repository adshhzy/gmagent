"""Read-only bridge from participant drafts to the established Agent recommender."""
from __future__ import annotations

import asyncio

from .schema import GroupRecommendationRequest
from .recommender import agent_hard_filter_reason
from .llm_interpreter import _total_timeout_seconds


class ParticipantAgentResolver:
    def __init__(self, formation_service):
        self.service = formation_service

    async def recommend(self, context, purpose, maximum, *, force_mock=False,
                        target_count=None, max_recommendations=3, recommendation_page=0,
                        prior_recommendation=None, reuse_brief=False):
        request = GroupRecommendationRequest(
            tenant_id=context.tenant_id, platform=context.platform,
            requester_id=context.requester_id,
            requester_permissions=list(context.requester_permissions),
            purpose=purpose[:4000], max_recommendations=max_recommendations,
            constraint_overrides={"maxAgents": maximum, **({"minAgents": target_count} if target_count is not None else {})},
        )
        # Preserve the existing semantic interpreter and its policy extraction.
        # No human-directory text is added to the Agent catalog or its IDs.
        try:
            response = prior_recommendation if reuse_brief and prior_recommendation else await asyncio.wait_for(
                self.service.recommend_async(request, force_mock=force_mock),
                timeout=_total_timeout_seconds() + 2,
            )
        except Exception:
            # An error must not silently relax an unparsed network/budget rule.
            return None
        brief = response.brief.model_copy(deep=True)
        # The validated current draft owns participant counts. Reapplying a
        # model-inferred or historical ceiling silently discarded user changes.
        brief.constraints.max_agents = maximum
        if target_count is not None:
            if not 1 <= target_count <= maximum:
                return None
            brief.constraints.min_agents = target_count
            brief.constraints.max_agents = target_count
        else:
            brief.constraints.min_agents = min(brief.constraints.min_agents, maximum)
        brief.max_recommendations = max_recommendations
        brief.recommendation_page = recommendation_page
        return self.service.recommend_brief(
            brief, tenant_id=context.tenant_id, platform=context.platform,
            requester_id=context.requester_id,
            requester_permissions=list(context.requester_permissions), max_recommendations=max_recommendations,
            preserve_alternatives=target_count is not None and max_recommendations > 1,
        )

    def validate_selected(self, context, recommendation, selected_ids):
        snapshot = self.service.directory.snapshot()
        by_id = {a.id: a for a in snapshot.agents}
        if snapshot.version != recommendation.directory_snapshot_version:
            return [], "Agent 目录已更新，请重新推荐和选择后再确认。"
        return self.validate_custom(context, recommendation.brief, selected_ids)

    def validate_custom(self, context, brief, selected_ids):
        """Validate the actual roster against the current directory, not a proposal ID."""
        by_id = {a.id: a for a in self.service.directory.snapshot().agents}
        agents = []
        for identifier in selected_ids:
            agent = by_id.get(identifier)
            if agent is None or agent_hard_filter_reason(
                agent, brief, tenant_id=context.tenant_id,
                platform=context.platform, requester_id=context.requester_id,
                requester_permissions=list(context.requester_permissions),
            ):
                return [], "已选 Agent 当前不可用或不满足权限／安全条件，请重新推荐。"
            agents.append(agent)
        constraints = brief.constraints
        if constraints.max_estimated_cost is not None and sum(a.pricing.estimated_cost_per_run for a in agents) > constraints.max_estimated_cost:
            return [], "已选 Agent 的当前总费用超过预算，请重新推荐。"
        return agents, None

    @staticmethod
    def custom_summary(brief, agents):
        from .recommender import _rank_agent, _build_team_recommendation
        team = _build_team_recommendation([_rank_agent(a, brief) for a in agents], brief)
        return {"estimatedCost": team.estimated_cost, "currency": team.currency,
                "requiredCoverage": team.required_coverage if brief.required_capabilities else None,
                "missingRequiredCapabilities": team.missing_required_capabilities}
