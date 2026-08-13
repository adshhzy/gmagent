from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .brief import build_group_brief
from .directory import AgentDirectory, JsonAgentDirectory
from .intent import GroupFormationIntent, detect_group_formation_intent
from .recommender import recommend_teams
from .schema import (
    GroupRecommendationRequest,
    GroupRecommendationResponse,
)


ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DIRECTORY_PATH = ROOT / "agent_directory" / "agents.json"


class GroupFormationService:
    def __init__(self, directory: AgentDirectory) -> None:
        self.directory = directory

    def detect_intent(self, text: str) -> GroupFormationIntent:
        return detect_group_formation_intent(text)

    def recommend(
        self,
        request: GroupRecommendationRequest | dict[str, Any],
    ) -> GroupRecommendationResponse:
        normalized = (
            request
            if isinstance(request, GroupRecommendationRequest)
            else GroupRecommendationRequest.model_validate(request)
        )
        detected = self.detect_intent(normalized.purpose)
        if detected.matched and detected.purpose != normalized.purpose:
            normalized = normalized.model_copy(update={"purpose": detected.purpose})
        brief = build_group_brief(normalized)
        snapshot = self.directory.snapshot()
        result = recommend_teams(
            brief,
            snapshot,
            tenant_id=normalized.tenant_id,
            platform=normalized.platform,
            requester_id=normalized.requester_id,
            requester_permissions=normalized.requester_permissions,
            max_recommendations=normalized.max_recommendations,
        )
        if not result.recommendations and result.filter_summary.eligible_agents == 0:
            status = "no_eligible_agents"
        elif (
            not result.recommendations
            or all(item.missing_required_capabilities for item in result.recommendations)
        ):
            status = "insufficient_coverage"
        else:
            status = "recommended"
        return GroupRecommendationResponse(
            status=status,
            brief=brief,
            directory_snapshot_version=snapshot.version,
            recommendations=result.recommendations,
            filter_summary=result.filter_summary,
            capability_gaps=result.capability_gaps,
            generated_at=datetime.now(UTC).isoformat(),
        )

    def directory_summary(
        self,
        *,
        tenant_id: str,
        platform: str,
        requester_id: str,
        requester_permissions: list[str] | None = None,
    ) -> dict[str, Any]:
        snapshot = self.directory.snapshot()
        permissions = set(requester_permissions or [])
        visible_agents = [
            agent
            for agent in snapshot.agents
            if agent.visibility != "private"
            and ("*" in agent.tenant_scopes or tenant_id in agent.tenant_scopes)
            and ("*" in agent.platforms or platform in agent.platforms)
            and (
                not agent.allowed_requester_ids
                or requester_id in agent.allowed_requester_ids
            )
            and set(agent.required_permissions).issubset(permissions)
        ]
        return {
            "schemaVersion": "1.0",
            "version": snapshot.version,
            "agentCount": len(visible_agents),
            "agents": [
                {
                    "id": agent.id,
                    "version": agent.version,
                    "displayName": agent.display_name,
                    "description": agent.description,
                    "roles": agent.roles,
                    "status": agent.status,
                    "capabilities": [
                        capability.model_dump(by_alias=True)
                        for capability in agent.capabilities
                    ],
                    "estimatedCostPerRun": agent.pricing.estimated_cost_per_run,
                    "currency": agent.pricing.currency,
                }
                for agent in visible_agents
            ],
        }

    @staticmethod
    def render_message(response: GroupRecommendationResponse) -> str:
        if not response.recommendations:
            gaps = "、".join(response.capability_gaps) or "所需能力"
            return f"我已识别到组建 Agent 团队的需求，但当前目录中没有可用组合，能力缺口：{gaps}。"
        lines = [
            f"我理解这次协作目标是：{response.brief.goal}",
            "第一阶段仅提供只读推荐，不会自动创建群或邀请成员。",
        ]
        label_names = {"compact": "精简", "balanced": "均衡", "enhanced": "增强", "partial": "部分覆盖"}
        for index, team in enumerate(response.recommendations, start=1):
            members = "、".join(item.display_name for item in team.agents)
            gaps = (
                f"；缺口：{'、'.join(team.missing_required_capabilities)}"
                if team.missing_required_capabilities
                else ""
            )
            lines.append(
                f"{index}. {label_names[team.label]}方案：{members}。"
                f"必需能力覆盖 {team.required_coverage:.0%}，预计成本 "
                f"{team.estimated_cost:g} {team.currency}{gaps}"
            )
        return "\n".join(lines)


def create_default_group_formation_service() -> GroupFormationService:
    path = Path(os.getenv("GM_AGENT_DIRECTORY_PATH", str(DEFAULT_DIRECTORY_PATH)))
    return GroupFormationService(JsonAgentDirectory(path))
