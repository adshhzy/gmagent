from __future__ import annotations

"""Typed provider affordances for Agent-task suggestions."""

from typing import Any

from .contracts import SemanticObservation


def constrain_agent_suggestion(
    actions: set[str], observation: SemanticObservation,
) -> None:
    """Hide autonomous suggestions during an active human delivery window."""

    if _uses_native_v7_contract(observation) and not (
        _has_explicit_recommendation_request(observation)
        or _has_uncovered_delivery(observation)
    ):
        actions.discard("suggest_agent_task")


def supports_interaction_action(
    schema: dict[str, Any], action: str,
) -> bool:
    """Report whether an already-scoped provider schema exposes an action."""

    interaction = schema.get("properties", {}).get("interaction", {})
    variants = interaction.get("anyOf") or [interaction]
    return any(
        action in variant.get("properties", {}).get("action", {}).get(
            "enum", []
        )
        for variant in variants
        if isinstance(variant, dict)
    )


def _uses_native_v7_contract(observation: SemanticObservation) -> bool:
    return bool(observation.native_task_contracts) or any(
        delta.task_fact_authority == "native_v7"
        for delta in observation.task_deltas
    )


def _has_explicit_recommendation_request(
    observation: SemanticObservation,
) -> bool:
    return any(
        act.requested_service == "agent_recommendation"
        for act in observation.message_acts
    )


def _has_uncovered_delivery(observation: SemanticObservation) -> bool:
    return any(
        delta.delivery_coverage == "uncovered"
        for delta in observation.task_deltas
    )


__all__ = ["constrain_agent_suggestion", "supports_interaction_action"]
