from __future__ import annotations

"""Finite gate for a veto-only review of uncertain, consequential actions."""

from .action_envelope import ActionDecisionEnvelope


def action_arbiter_review_reasons(
    decision: ActionDecisionEnvelope,
) -> tuple[str, ...]:
    proposals = decision.proposals
    if proposals.interaction is None and not proposals.execution:
        return ()

    confidences = [decision.participation.confidence]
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
        decision.participation.silence_risk == "high"
        and decision.participation.interruption_cost == "high"
    ):
        return ("low_confidence_high_cost_tradeoff",)
    return ()


__all__ = ["action_arbiter_review_reasons"]
