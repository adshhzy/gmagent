from __future__ import annotations

"""Select costly conversational actions for an independent LLM critic."""

from .contracts import UnifiedMessageObservationV6


def intervention_review_reasons(
    observation: UnifiedMessageObservationV6,
    trusted_action_facts: dict | None = None,
) -> tuple[str, ...]:
    interaction = observation.proposals.interaction
    facts = trusted_action_facts or {}
    if (
        any(item.action == "invoke_agent" for item in observation.proposals.execution)
        and not facts.get("explicit_agent_refs")
        and not facts.get("gm_explicitly_addressed")
    ):
        return ("unsolicited_agent_invocation_recheck",)
    if interaction is None:
        return ()
    if interaction.action == "suggest_agent_task":
        return ("proactive_suggestion_timing_recheck",)
    if interaction.action == "ask_clarification":
        return ("blocking_clarification_timing_recheck",)
    if interaction.action == "notify_coordination":
        return ("coordination_timing_recheck",)
    if interaction.action == "risk_reminder":
        return ("urgent_risk_timing_recheck",)
    return ()


__all__ = ["intervention_review_reasons"]
