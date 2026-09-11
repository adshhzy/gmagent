from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping

from .schema import DirectoryAgent, GroupBrief


def select_candidate_agents(
    agents: Iterable[DirectoryAgent],
    brief: GroupBrief,
    *,
    budget: int = 20,
    current_agent_ids: Iterable[str] = (),
    candidates_per_capability: int = 2,
    query_text: str = "",
    ranking_scores: Mapping[str, float] | None = None,
) -> list[DirectoryAgent]:
    """Select a bounded catalog from *already policy-filtered* Agents.

    Required members have priority. Reserve coverage for each required
    capability before filling remaining slots with current, semantic and
    lexical candidates. Rare capabilities are considered first, so popular
    capabilities cannot crowd them out of a global top-k. If the budget is
    smaller than the explicit members plus the minimum coverage set, the
    explicit members win; callers can detect remaining capability gaps.

    Capability names and tags are explicit aliases, not inferred permissions
    or capabilities. Semantic assessments can affect ordering, never coverage.
    """
    catalog = {agent.id: agent for agent in agents}
    limit = max(0, int(budget))
    if not catalog or not limit:
        return []
    if len(catalog) <= limit:
        return list(catalog.values())

    query = search_features(" ".join((query_text, brief.goal, *brief.deliverables)))
    semantic = {
        item.agent_id: item.relevance_score
        for item in brief.semantic_agent_assessments
    }
    preferred_roles = {normalize(value) for value in brief.preferred_roles}
    scores = ranking_scores or {}

    def rank(agent: DirectoryAgent) -> tuple[float, str]:
        required = sum(
            item.weight * capability_match_score(agent, item.id)
            for item in brief.required_capabilities
        )
        optional = sum(
            item.weight * capability_match_score(agent, item.id)
            for item in brief.optional_capabilities
        )
        features = search_features(agent_search_text(agent))
        lexical = (
            len(query & features) / math.sqrt(len(query) * len(features))
            if query and features else 0
        )
        role_fit = len(preferred_roles & {normalize(role) for role in agent.roles})
        quality = (agent.quality.success_rate_30d + agent.quality.reliability_score) / 2
        score = scores.get(agent.id, (
            40 * required + 12 * optional + 16 * semantic.get(agent.id, 0)
            + 12 * lexical + 8 * role_fit + 4 * quality
        ))
        return -score, agent.id

    ranked = sorted(catalog.values(), key=rank)
    by_capability = {
        requirement.id: [
            agent for agent in ranked
            if capability_match_score(agent, requirement.id) > 0
        ]
        for requirement in brief.required_capabilities
    }
    capability_order = sorted(
        (capability for capability, matches in by_capability.items() if matches),
        key=lambda capability: (len(by_capability[capability]), capability),
    )
    selected: dict[str, DirectoryAgent] = {}

    def add(agent_id: str) -> None:
        if len(selected) < limit and agent_id in catalog:
            selected.setdefault(agent_id, catalog[agent_id])

    for agent_id in brief.required_agent_ids:
        add(agent_id)
    # One representative of every capability before a second representative
    # of any capability. A multi-capability member can satisfy several slots.
    for target in range(1, max(1, min(2, candidates_per_capability)) + 1):
        for capability in capability_order:
            matches = by_capability[capability]
            present = sum(agent.id in selected for agent in matches)
            if present < target:
                candidate = next((agent for agent in matches if agent.id not in selected), None)
                if candidate is not None:
                    add(candidate.id)
    for agent_id in current_agent_ids:
        add(agent_id)
    # Merge the semantic and lexical/ranking channels, so advisory semantic
    # hints cannot consume every remaining slot ahead of lexical candidates.
    semantic_ranked = sorted(
        (agent for agent in ranked if semantic.get(agent.id, 0) >= 0.5),
        key=lambda agent: (-semantic[agent.id], *rank(agent)),
    )
    for index in range(max(len(semantic_ranked), len(ranked))):
        if index < len(semantic_ranked):
            add(semantic_ranked[index].id)
        if index < len(ranked):
            add(ranked[index].id)
        if len(selected) == limit:
            break
    return list(selected.values())


def capability_match_score(agent: DirectoryAgent, requirement: str) -> float:
    expected = normalize(requirement)
    return max((
        capability.level
        for capability in agent.capabilities
        if expected in {
            normalize(value)
            for value in (capability.id, capability.name, *capability.tags)
            if value
        }
    ), default=0)


def capability_retrieval_diagnostics(
    eligible_agents: Iterable[DirectoryAgent],
    candidates: Iterable[DirectoryAgent],
    brief: GroupBrief,
) -> list[dict[str, object]]:
    """Separate absent eligible capabilities from candidate truncation misses."""
    eligible = list(eligible_agents)
    selected = list(candidates)
    result: list[dict[str, object]] = []
    for requirement in brief.required_capabilities:
        available = [
            agent.id for agent in eligible if capability_match_score(agent, requirement.id) > 0
        ]
        retained = [
            agent.id for agent in selected if capability_match_score(agent, requirement.id) > 0
        ]
        result.append({
            "capabilityId": requirement.id,
            "eligibleAgentCount": len(available),
            "candidateAgentCount": len(retained),
            "status": "retained" if retained else "retrieval_miss" if available else "unavailable",
        })
    return result


def agent_search_text(agent: DirectoryAgent) -> str:
    return " ".join((
        agent.id, agent.display_name, agent.description, *agent.roles,
        *(value for capability in agent.capabilities for value in (
            capability.id, capability.name, capability.description, *capability.tags,
        )),
    ))


def search_features(value: str) -> set[str]:
    normalized = normalize(value)
    features = set(re.findall(r"[a-z0-9_.:]{2,}", normalized))
    for run in re.findall(r"[\u4e00-\u9fff]+", value):
        features.update(run[index:index + 2] for index in range(max(1, len(run) - 1)))
    return features


def normalize(value: str) -> str:
    return re.sub(r"[-\s]+", "_", str(value or "").strip().casefold())
