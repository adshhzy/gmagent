from __future__ import annotations

"""Reject an omitted, explicitly addressed one-shot Agent service."""

from typing import Any

from .action_envelope import ActionDecisionEnvelope
from .contracts import UnifiedMessageObservationV6


_SERVICE_KINDS = {
    "one_shot_action", "business_lookup", "informational_query",
    "diagnostic_request", "transformation_request", "realtime_query",
}


def validate_explicit_service_coverage(
    decision: ActionDecisionEnvelope,
    observation: UnifiedMessageObservationV6,
    payload: dict[str, Any],
) -> None:
    """Require the LLM to honor trusted Agent addressing; never add an action."""

    facts = payload.get("trusted_action_facts") or {}
    if not facts.get("explicit_agent_refs"):
        return
    actionable = any(
        act.act_type in {"request", "question"}
        and act.durability in {"immediate", "session"}
        and act.semantic_kind in _SERVICE_KINDS
        for act in observation.message_acts
    )
    if not actionable or any(
        item.get("message_id") == observation.message_id
        and item.get("action") == "execute_agent"
        for item in payload.get("recent_interventions") or []
    ):
        return
    if not any(
        item.action == "invoke_agent" for item in decision.proposals.execution
    ):
        raise ValueError("explicit_agent_immediate_request_requires_invoke_agent")


__all__ = ["validate_explicit_service_coverage"]
