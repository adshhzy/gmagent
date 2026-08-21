from __future__ import annotations

"""Public composition of typed review selectors."""

from .contracts import UnifiedMessageObservationV6
from .intervention_review_gate import intervention_review_reasons
from .omission_review_gate import omission_review_reasons


participation_review_reasons = omission_review_reasons


def needs_participation_review(
    observation: UnifiedMessageObservationV6,
    trusted_action_facts: dict | None = None,
    open_obligations: list[dict] | None = None,
    *,
    decision_failed: bool = False,
) -> bool:
    return bool(
        intervention_review_reasons(observation)
        or omission_review_reasons(
            observation,
            trusted_action_facts,
            open_obligations,
            decision_failed=decision_failed,
        )
    )


__all__ = [
    "intervention_review_reasons",
    "needs_participation_review",
    "omission_review_reasons",
    "participation_review_reasons",
]
