from __future__ import annotations

"""Finite gate for a veto-only review of uncertain, consequential actions."""

from .contracts import UnifiedMessageObservationV6


def action_arbiter_review_reasons(
    observation: UnifiedMessageObservationV6,
) -> tuple[str, ...]:
    proposals = observation.proposals
    if proposals.interaction is None and not proposals.execution:
        return ()

    confidences = [observation.participation.confidence]
    if proposals.interaction is not None:
        confidences.append(proposals.interaction.confidence)
    confidences.extend(item.confidence for item in proposals.execution)
    if min(confidences, default=1.0) >= 0.7:
        return ()

    if any(
        item.effect_level in {
            "external_reversible", "privileged", "destructive",
        }
        for item in proposals.execution
    ):
        return ("low_confidence_high_effect_action",)
    if (
        observation.participation.silence_risk == "high"
        and observation.participation.interruption_cost == "high"
    ):
        return ("low_confidence_high_cost_tradeoff",)
    return ()


__all__ = ["action_arbiter_review_reasons"]
