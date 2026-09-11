from __future__ import annotations

import hashlib
import itertools
import math
import re
from collections import Counter
from dataclasses import dataclass

from .retrieval import select_candidate_agents
from .schema import (
    AgentDirectorySnapshot,
    AgentMatch,
    DirectoryAgent,
    FilterSummary,
    GroupBrief,
    TeamRecommendation,
)


_EFFECT_RANK = {
    "none": 0,
    "read_only": 1,
    "reversible": 2,
    "privileged": 3,
    "destructive": 4,
}


@dataclass(frozen=True)
class RankedAgent:
    agent: DirectoryAgent
    required_matches: tuple[str, ...]
    optional_matches: tuple[str, ...]
    semantic_score: float
    base_score: float
    llm_relevance_score: float | None = None
    llm_reason: str = ""


@dataclass(frozen=True)
class RecommendationResult:
    recommendations: list[TeamRecommendation]
    filter_summary: FilterSummary
    capability_gaps: list[str]


def recommend_teams(
    brief: GroupBrief,
    snapshot: AgentDirectorySnapshot,
    *,
    tenant_id: str,
    platform: str,
    requester_id: str,
    requester_permissions: list[str],
    max_recommendations: int = 3,
    recommendation_page: int = 0,
    preserve_alternatives: bool = False,
) -> RecommendationResult:
    rejection_reasons: Counter[str] = Counter()
    eligible: list[DirectoryAgent] = []
    for agent in snapshot.agents:
        reason = agent_hard_filter_reason(
            agent,
            brief,
            tenant_id=tenant_id,
            platform=platform,
            requester_id=requester_id,
            requester_permissions=requester_permissions,
        )
        if reason:
            rejection_reasons[reason] += 1
        else:
            eligible.append(agent)

    filter_summary = FilterSummary(
        total_agents=len(snapshot.agents),
        eligible_agents=len(eligible),
        rejected_agents=len(snapshot.agents) - len(eligible),
        rejection_reasons=dict(sorted(rejection_reasons.items())),
    )
    if not eligible:
        return RecommendationResult(
            recommendations=[],
            filter_summary=filter_summary,
            capability_gaps=[item.id for item in brief.required_capabilities],
        )

    all_ranked = sorted(
        (_rank_agent(agent, brief) for agent in eligible),
        key=lambda item: (-item.base_score, item.agent.id),
    )
    candidate_ids = {
        agent.id
        for agent in select_candidate_agents(
            eligible,
            brief,
            budget=max(20, len(brief.required_agent_ids)),
            ranking_scores={item.agent.id: item.base_score for item in all_ranked},
        )
    }
    ranked = [item for item in all_ranked if item.agent.id in candidate_ids]
    teams = _generate_teams(ranked, brief)
    meaningful_teams = _prune_non_contributing_teams(teams)
    quality_teams = _pareto_frontier(meaningful_teams)
    # The default card should contain only efficient choices. An explicit
    # request for more than three recommendations broadens the pool to other
    # meaningful alternatives, but never restores strictly non-contributing
    # padding teams.
    selection_pool = (
        meaningful_teams
        if max_recommendations > 3
        else quality_teams
    )
    if preserve_alternatives and brief.constraints.min_agents == brief.constraints.max_agents:
        # An exact-size participant draft asks for selectable rosters, not just
        # a Pareto-optimal point. Keep bounded, equally capable alternatives;
        # never relax size, hard filters, mandatory coverage or budget to fill
        # card slots. The established unconstrained recommender is unchanged.
        selection_pool = _bounded_roster_alternatives(quality_teams, meaningful_teams)
    recommendations = _select_recommendation_variants(
        selection_pool,
        brief,
        max_recommendations=max_recommendations,
        recommendation_page=recommendation_page,
    )
    if not recommendations and meaningful_teams:
        recommendations = [max(
            meaningful_teams,
            key=lambda item: (item.score, -len(item.agents)),
        )]
    capability_gaps = (
        list(recommendations[0].missing_required_capabilities)
        if recommendations
        else [item.id for item in brief.required_capabilities]
    )
    return RecommendationResult(
        recommendations=recommendations,
        filter_summary=filter_summary,
        capability_gaps=capability_gaps,
    )


def agent_hard_filter_reason(
    agent: DirectoryAgent,
    brief: GroupBrief,
    *,
    tenant_id: str,
    platform: str,
    requester_id: str,
    requester_permissions: list[str],
) -> str | None:
    """Return the deterministic policy reason that makes an Agent ineligible."""
    constraints = brief.constraints
    if agent.status != "available":
        return "agent_not_available"
    if agent.availability.health == "unavailable":
        return "agent_unhealthy"
    if agent.availability.max_concurrency <= agent.availability.current_load:
        return "agent_capacity_exhausted"
    if "*" not in agent.tenant_scopes and tenant_id not in agent.tenant_scopes:
        return "tenant_not_allowed"
    if "*" not in agent.platforms and platform not in agent.platforms:
        return "platform_not_supported"
    if agent.visibility == "private" and requester_id not in agent.allowed_requester_ids:
        return "private_agent_not_allowed"
    if agent.allowed_requester_ids and requester_id not in agent.allowed_requester_ids:
        return "requester_not_allowed"
    if not set(agent.required_permissions).issubset(set(requester_permissions)):
        return "requester_permission_missing"
    if constraints.data_classification not in agent.security.allowed_data_classifications:
        return "data_classification_not_allowed"
    if constraints.region and "*" not in agent.security.regions and constraints.region not in agent.security.regions:
        return "region_not_allowed"
    if constraints.network_access == "forbidden" and agent.security.requires_network_access:
        return "network_access_forbidden"
    if max((_EFFECT_RANK[item] for item in agent.security.tool_effects), default=0) > _EFFECT_RANK[constraints.max_tool_effect]:
        return "tool_effect_exceeds_policy"
    if agent.id in brief.excluded_agent_ids:
        return "agent_explicitly_excluded"
    agent_capabilities = {_normalize(item.id) for item in agent.capabilities}
    if any(_normalize(item) in agent_capabilities for item in brief.excluded_capabilities):
        return "capability_explicitly_excluded"
    if constraints.max_estimated_cost is not None:
        if agent.pricing.currency != constraints.currency:
            return "pricing_currency_mismatch"
        if agent.pricing.estimated_cost_per_run > constraints.max_estimated_cost:
            return "single_agent_exceeds_budget"
    return None


def _rank_agent(agent: DirectoryAgent, brief: GroupBrief) -> RankedAgent:
    required_matches = tuple(
        item.id
        for item in brief.required_capabilities
        if _capability_match_score(agent, item.id) > 0
    )
    optional_matches = tuple(
        item.id
        for item in brief.optional_capabilities
        if _capability_match_score(agent, item.id) > 0
    )
    semantic_score = _semantic_similarity(brief.goal, _agent_search_text(agent))
    required_weight = sum(item.weight for item in brief.required_capabilities) or 1
    required_score = sum(
        item.weight * _capability_match_score(agent, item.id)
        for item in brief.required_capabilities
    ) / required_weight
    optional_weight = sum(item.weight for item in brief.optional_capabilities) or 1
    optional_score = sum(
        item.weight * _capability_match_score(agent, item.id)
        for item in brief.optional_capabilities
    ) / optional_weight
    availability = max(
        0.0,
        1 - agent.availability.current_load / max(1, agent.availability.max_concurrency),
    )
    quality = (agent.quality.success_rate_30d + agent.quality.reliability_score) / 2
    base_score = 100 * (
        0.42 * required_score
        + 0.12 * optional_score
        + 0.18 * semantic_score
        + 0.12 * quality
        + 0.08 * availability
        + 0.08 * agent.security.trust_level
    )
    assessment = next(
        (
            item
            for item in brief.semantic_agent_assessments
            if item.agent_id == agent.id
        ),
        None,
    )
    if assessment is not None:
        # LLM relevance is advisory and deliberately bounded. Exact capability
        # coverage and all hard filters remain deterministic authorities.
        base_score = 0.82 * base_score + 18 * assessment.relevance_score
    return RankedAgent(
        agent=agent,
        required_matches=required_matches,
        optional_matches=optional_matches,
        semantic_score=semantic_score,
        base_score=max(0, min(100, base_score)),
        llm_relevance_score=(
            assessment.relevance_score if assessment is not None else None
        ),
        llm_reason=assessment.reason if assessment is not None else "",
    )


def _generate_teams(ranked: list[RankedAgent], brief: GroupBrief) -> list[TeamRecommendation]:
    max_size = min(brief.constraints.max_agents, len(ranked))
    if max_size <= 0:
        return []
    # Beam search keeps phase-one latency bounded even for a larger directory.
    beam: list[tuple[int, ...]] = [()]
    completed: dict[tuple[str, ...], TeamRecommendation] = {}
    for _size in range(1, max_size + 1):
        expanded: set[tuple[int, ...]] = set()
        for team in beam:
            start = team[-1] + 1 if team else 0
            for index in range(start, len(ranked)):
                candidate = (*team, index)
                selected = [ranked[item] for item in candidate]
                if not _within_budget(selected, brief):
                    continue
                expanded.add(candidate)
        scored = []
        required_agent_ids = set(brief.required_agent_ids)
        for team in expanded:
            members = [ranked[index] for index in team]
            # A common capability's higher quality score must not eliminate
            # the only branch covering a rare mandatory capability. Weight
            # expresses preference among covered needs, not permission to
            # discard a low-weight mandatory need before final selection.
            coverage_count = len({
                capability for member in members for capability in member.required_matches
            })
            pinned_count = len(required_agent_ids & {member.agent.id for member in members})
            scored.append((
                coverage_count, pinned_count, _team_partial_score(members, brief), team,
            ))
        scored.sort(key=lambda item: (-item[0], -item[1], -item[2], item[3]))
        beam = [team for _, _, _, team in scored[:120]]
        for team in beam:
            selected = [ranked[index] for index in team]
            if len(selected) < brief.constraints.min_agents:
                continue
            if not set(brief.required_agent_ids).issubset(
                {item.agent.id for item in selected}
            ):
                continue
            if (
                brief.constraints.network_access == "required"
                and not any(
                    item.agent.security.requires_network_access
                    for item in selected
                )
            ):
                continue
            recommendation = _build_team_recommendation(
                selected,
                brief,
            )
            key = tuple(item.agent_id for item in recommendation.agents)
            completed[key] = recommendation
        if not beam:
            break
    return sorted(
        completed.values(),
        key=lambda item: (
            bool(item.missing_required_capabilities),
            -item.score,
            len(item.agents),
            item.id,
        ),
    )


def _build_team_recommendation(
    ranked: list[RankedAgent],
    brief: GroupBrief,
) -> TeamRecommendation:
    required = brief.required_capabilities
    optional = brief.optional_capabilities
    required_total = sum(item.weight for item in required) or 1
    covered_required = [
        item.id
        for item in required
        if any(_capability_match_score(agent.agent, item.id) > 0 for agent in ranked)
    ]
    required_coverage = sum(
        item.weight
        for item in required
        if item.id in covered_required
    ) / required_total
    covered_optional = [
        item.id
        for item in optional
        if any(_capability_match_score(agent.agent, item.id) > 0 for agent in ranked)
    ]
    optional_total = sum(item.weight for item in optional) or 1
    optional_coverage = sum(
        item.weight
        * max(
            (
                _capability_match_score(agent.agent, item.id)
                for agent in ranked
            ),
            default=0,
        )
        for item in optional
    ) / optional_total if optional else 0
    missing = [item.id for item in required if item.id not in covered_required]
    quality = sum(
        (item.agent.quality.success_rate_30d + item.agent.quality.reliability_score) / 2
        for item in ranked
    ) / len(ranked)
    latency_values = [
        item.agent.quality.p95_latency_seconds
        for item in ranked
        if item.agent.quality.p95_latency_seconds is not None
    ]
    speed_fit = 1 / (
        1 + (sum(latency_values) / len(latency_values) if latency_values else 30) / 30
    )
    semantic = max((item.semantic_score for item in ranked), default=0)
    trust = sum(item.agent.security.trust_level for item in ranked) / len(ranked)
    redundancy = _redundancy(ranked)
    size_penalty = max(0, len(ranked) - max(1, math.ceil(len(required) / 2))) / max(1, brief.constraints.max_agents)
    cost = sum(item.agent.pricing.estimated_cost_per_run for item in ranked)
    cost_fit = _cost_fit(cost, brief)
    quality_weight = 0.10
    cost_weight = 0.08
    speed_weight = 0.0
    if brief.optimization_preference == "cost":
        cost_weight += 0.12
    elif brief.optimization_preference == "quality":
        quality_weight += 0.12
    elif brief.optimization_preference == "speed":
        speed_weight += 0.12
    positive_weight = (
        0.52 + 0.10 + 0.12 + quality_weight + 0.08 + cost_weight + speed_weight
    )
    score = 100 * ((
        0.52 * required_coverage
        + 0.10 * optional_coverage
        + 0.12 * semantic
        + quality_weight * quality
        + 0.08 * trust
        + cost_weight * cost_fit
        + speed_weight * speed_fit
    ) / positive_weight - 0.06 * redundancy - 0.04 * size_penalty)
    guidance_scores = [
        item.llm_relevance_score
        for item in ranked
        if item.llm_relevance_score is not None
    ]
    if guidance_scores:
        guidance_fit = sum(guidance_scores) / len(guidance_scores)
        score += 8 * (guidance_fit - 0.5)
    hint_fit = _team_hint_fit(ranked, brief)
    if brief.suggested_team_compositions:
        score += 4 * hint_fit
    matches: list[AgentMatch] = []
    for item in ranked:
        reason_parts: list[str] = []
        if item.required_matches:
            reason_parts.append("覆盖必需能力 " + "、".join(item.required_matches))
        if item.optional_matches:
            reason_parts.append("补充能力 " + "、".join(item.optional_matches))
        if item.llm_reason:
            reason_parts.append("语义评估：" + item.llm_reason)
        if not reason_parts:
            reason_parts.append("与目标描述语义相关")
        matches.append(AgentMatch(
            agent_id=item.agent.id,
            display_name=item.agent.display_name,
            roles=item.agent.roles,
            matched_required_capabilities=list(item.required_matches),
            matched_optional_capabilities=list(item.optional_matches),
            contribution_score=round(item.base_score, 2),
            estimated_cost=item.agent.pricing.estimated_cost_per_run,
            reason="；".join(reason_parts),
        ))
    key = "|".join(item.agent.id for item in ranked)
    recommendation_id = "gfr_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    explanation = (
        f"覆盖 {len(covered_required)}/{len(required)} 项必需能力"
        f"，共 {len(ranked)} 个 Agent，预计成本 {cost:g} {brief.constraints.currency}。"
    )
    if guidance_scores:
        explanation += " 已结合 LLM 对目标、角色互补性和 Agent 专长的语义评估。"
    return TeamRecommendation(
        id=recommendation_id,
        label="partial" if missing else "balanced",
        agents=matches,
        score=round(max(0, min(100, score)), 2),
        required_coverage=round(required_coverage, 4),
        covered_required_capabilities=covered_required,
        missing_required_capabilities=missing,
        covered_optional_capabilities=covered_optional,
        estimated_cost=round(cost, 4),
        currency=brief.constraints.currency,
        explanation=explanation,
    )


def _select_recommendation_variants(
    teams: list[TeamRecommendation],
    brief: GroupBrief,
    *,
    max_recommendations: int,
    recommendation_page: int,
) -> list[TeamRecommendation]:
    full = [item for item in teams if not item.missing_required_capabilities]
    pool = full or teams
    if not full and pool:
        # When the latest size/budget limit makes complete coverage impossible,
        # first minimize the remaining mandatory gaps. Choosing the smallest
        # team before coverage can otherwise put a half-covered singleton
        # ahead of a two-person team that meets most of the request. Weights
        # rank equal gap counts; they do not make a mandatory need optional.
        best_coverage = max(
            (-len(item.missing_required_capabilities), item.required_coverage)
            for item in pool
        )
        pool = [
            item for item in pool
            if (-len(item.missing_required_capabilities), item.required_coverage)
            == best_coverage
        ]
    if not pool:
        return []
    selected: list[TeamRecommendation] = []
    compact = max(
        pool,
        key=lambda item: (-len(item.agents), item.score, -item.estimated_cost),
    )
    compact = compact.model_copy(update={"label": "compact" if full else "partial"})
    selected.append(compact)
    if max_recommendations > 1:
        balanced_candidates = [item for item in pool if item.id != compact.id]
        if balanced_candidates:
            balanced = max(balanced_candidates, key=lambda item: (item.score, -item.estimated_cost, -len(item.agents)))
            selected.append(balanced.model_copy(update={"label": "balanced" if full else "partial"}))
    if max_recommendations > 2:
        enhanced_candidates = [
            item for item in pool
            if item.id not in {selected_item.id for selected_item in selected}
        ]
        if enhanced_candidates:
            enhanced = max(
                enhanced_candidates,
                key=lambda item: (
                    len(item.covered_optional_capabilities),
                    item.score,
                    len(item.agents),
                ),
            )
            selected.append(enhanced.model_copy(update={"label": "enhanced" if full else "partial"}))
    selected_ids = {item.id for item in selected}
    for candidate in pool:
        if candidate.id in selected_ids:
            continue
        selected.append(candidate.model_copy(update={
            "label": "alternative" if full else "partial",
        }))
        selected_ids.add(candidate.id)

    count = max(1, min(5, max_recommendations))
    if len(selected) <= count:
        return selected
    start = (max(0, recommendation_page) * count) % len(selected)
    end = start + count
    if end <= len(selected):
        return selected[start:end]
    return selected[start:] + selected[:end - len(selected)]


def _prune_non_contributing_teams(
    teams: list[TeamRecommendation],
) -> list[TeamRecommendation]:
    """Drop supersets whose extra members add neither coverage nor score."""
    result: list[TeamRecommendation] = []
    for candidate in teams:
        candidate_ids = {item.agent_id for item in candidate.agents}
        has_better_subset = any(
            _agent_ids(other) < candidate_ids
            and _coverage_contains(other, candidate)
            and other.score >= candidate.score
            for other in teams
        )
        if not has_better_subset:
            result.append(candidate)
    return result


def _bounded_roster_alternatives(
    frontier: list[TeamRecommendation], meaningful: list[TeamRecommendation],
) -> list[TeamRecommendation]:
    """Retain nearby feasible rosters without trading away declared coverage."""
    if not meaningful:
        return frontier
    complete = [team for team in meaningful if not team.missing_required_capabilities]
    pool = complete or meaningful
    best = max(pool, key=lambda team: (
        -len(team.missing_required_capabilities), team.required_coverage,
        team.score, len(team.covered_optional_capabilities), -team.estimated_cost, team.id,
    ))
    selected = list(frontier)
    rosters = {frozenset(_agent_ids(team)) for team in selected}
    for team in pool:
        roster = frozenset(_agent_ids(team))
        if (roster in rosters
                or set(team.missing_required_capabilities) != set(best.missing_required_capabilities)
                or not _coverage_contains(team, best)
                or team.score < best.score - 5
                or team.estimated_cost > best.estimated_cost * 1.5):
            continue
        selected.append(team.model_copy(update={
            "explanation": team.explanation + " 这是同人数、同等能力覆盖的备选成员组合，请同时比较评分与费用。",
        }))
        rosters.add(roster)
    return selected


def _pareto_frontier(
    teams: list[TeamRecommendation],
) -> list[TeamRecommendation]:
    """Keep teams not dominated on coverage, score, cost, and team size."""
    return [
        candidate
        for candidate in teams
        if not any(
            other.id != candidate.id and _team_dominates(other, candidate)
            for other in teams
        )
    ]


def _team_dominates(
    left: TeamRecommendation,
    right: TeamRecommendation,
) -> bool:
    if not _coverage_contains(left, right):
        return False
    no_worse = (
        left.score >= right.score
        and left.estimated_cost <= right.estimated_cost
        and len(left.agents) <= len(right.agents)
    )
    if not no_worse:
        return False
    return (
        left.score > right.score
        or left.estimated_cost < right.estimated_cost
        or len(left.agents) < len(right.agents)
        or set(left.covered_required_capabilities) > set(right.covered_required_capabilities)
        or set(left.covered_optional_capabilities) > set(right.covered_optional_capabilities)
        # Tied metrics must not make both rosters dominate each other. A stable
        # representative retains the previous default of deduplicating ties.
        or (_agent_ids(left) != _agent_ids(right) and _coverage_contains(right, left)
            and left.id < right.id)
    )


def _coverage_contains(
    left: TeamRecommendation,
    right: TeamRecommendation,
) -> bool:
    return (
        set(left.covered_required_capabilities)
        >= set(right.covered_required_capabilities)
        and set(left.covered_optional_capabilities)
        >= set(right.covered_optional_capabilities)
    )


def _agent_ids(team: TeamRecommendation) -> set[str]:
    return {item.agent_id for item in team.agents}


def _team_partial_score(ranked: list[RankedAgent], brief: GroupBrief) -> float:
    required_total = sum(item.weight for item in brief.required_capabilities) or 1
    covered = sum(
        item.weight
        for item in brief.required_capabilities
        if any(_capability_match_score(agent.agent, item.id) > 0 for agent in ranked)
    ) / required_total
    return covered * 100 + sum(item.base_score for item in ranked) / max(1, len(ranked)) - len(ranked) * 2


def _team_hint_fit(ranked: list[RankedAgent], brief: GroupBrief) -> float:
    selected = {item.agent.id for item in ranked}
    if not selected or not brief.suggested_team_compositions:
        return 0
    fits: list[float] = []
    for hint in brief.suggested_team_compositions:
        expected = set(hint.agent_ids)
        union = selected | expected
        if union:
            fits.append(len(selected & expected) / len(union))
    return max(fits, default=0)


def _within_budget(ranked: list[RankedAgent], brief: GroupBrief) -> bool:
    limit = brief.constraints.max_estimated_cost
    if limit is None:
        return True
    return sum(item.agent.pricing.estimated_cost_per_run for item in ranked) <= limit


def _cost_fit(cost: float, brief: GroupBrief) -> float:
    limit = brief.constraints.max_estimated_cost
    if limit is not None:
        return max(0, 1 - cost / max(limit, 0.01))
    return 1 / (1 + cost / 20)


def _redundancy(ranked: list[RankedAgent]) -> float:
    if len(ranked) < 2:
        return 0
    sets = [
        {_normalize(capability.id) for capability in item.agent.capabilities}
        for item in ranked
    ]
    scores = []
    for left, right in itertools.combinations(sets, 2):
        union = left | right
        scores.append(len(left & right) / len(union) if union else 0)
    return sum(scores) / len(scores)


def _capability_match_score(agent: DirectoryAgent, requirement: str) -> float:
    expected = _normalize(requirement)
    for capability in agent.capabilities:
        values = [capability.id, capability.name, *capability.tags]
        normalized_values = {_normalize(value) for value in values if value}
        if expected in normalized_values:
            return capability.level
        if expected == "general_execution" and _normalize(capability.id) == "general_execution":
            return capability.level
    return 0


def _agent_search_text(agent: DirectoryAgent) -> str:
    return " ".join([
        agent.display_name,
        agent.description,
        *agent.roles,
        *[
            " ".join([item.id, item.name, item.description, *item.tags])
            for item in agent.capabilities
        ],
    ])


def _semantic_similarity(left: str, right: str) -> float:
    left_tokens = _search_tokens(left)
    right_tokens = _search_tokens(right)
    if not left_tokens or not right_tokens:
        return 0
    intersection = left_tokens & right_tokens
    return min(1.0, len(intersection) / math.sqrt(len(left_tokens) * len(right_tokens)) * 2.5)


def _search_tokens(value: str) -> set[str]:
    normalized = _normalize(value)
    words = set(re.findall(r"[a-z0-9_]{2,}", normalized))
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", value))
    words.update(chinese[index:index + 2] for index in range(max(0, len(chinese) - 1)))
    return {item for item in words if item}


def _normalize(value: str) -> str:
    return re.sub(r"[-\s]+", "_", str(value or "").strip().casefold())
