from __future__ import annotations

"""Reject answers that require live data absent from the action context."""

from .action_envelope import ActionDecisionEnvelope
from .contracts import SemanticObservation

def validate_answer_grounding(
    decision: ActionDecisionEnvelope,
    observation: SemanticObservation,
    payload: dict | None = None,
) -> None:
    interaction = decision.proposals.interaction
    if interaction is None or interaction.action != "direct_answer":
        return
    if any(
        act.semantic_kind == "realtime_query"
        for act in observation.message_acts
    ):
        trusted = (payload or {}).get("trusted_action_facts") or {}
        envelopes = trusted.get("execution_envelopes") or []
        lifecycle_query = observation.execution_followup in {
            "status_query", "result_query", "failure_query",
        }
        if not (lifecycle_query and envelopes):
            raise ValueError("realtime_query_requires_live_tool_or_agent")
    trusted = (payload or {}).get("trusted_action_facts") or {}
    if (
        trusted.get("explicit_agent_refs")
        and not trusted.get("gm_explicitly_addressed")
    ):
        raise ValueError("direct_answer_cannot_replace_explicit_agent_invocation")


__all__ = ["validate_answer_grounding"]
