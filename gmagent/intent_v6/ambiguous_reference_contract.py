from __future__ import annotations

"""Finite action contract for an upstream-observed ambiguous work identity."""

from typing import Any

from .action_envelope import ActionDecisionEnvelope
from .contracts import UnifiedMessageObservationV6


def has_blocking_reference_ambiguity(
    observation: UnifiedMessageObservationV6,
) -> bool:
    """Use typed candidate links; never infer ambiguity from natural language."""

    candidates = {
        (item.link_type, item.link_id)
        for item in observation.context_links
        if item.relation == "asks_about" and item.link_id
    }
    return len(candidates) >= 2


def constrain_ambiguity_schema(schema: dict[str, Any]) -> None:
    """Require the model to author the smallest visible clarification."""

    interaction = schema["properties"]["interaction"]["anyOf"][0]
    interaction["properties"]["source_delta_indexes"]["maxItems"] = 0
    interaction["properties"]["target_agent_refs"]["maxItems"] = 0
    interaction["properties"]["message_draft"] = {
        "type": "string", "minLength": 1,
    }
    schema["properties"]["interaction"] = interaction
    schema["properties"]["execution"]["maxItems"] = 0
    participation = schema["properties"]["participation"]["properties"]
    participation["disposition"]["enum"] = ["act_now"]
    participation["basis"]["enum"] = ["blocking_ambiguity"]
    participation["human_coverage"]["enum"] = ["none"]


def validate_ambiguity_coverage(
    decision: ActionDecisionEnvelope,
    observation: UnifiedMessageObservationV6,
) -> None:
    """Reject incoherent omission defensively; never synthesize a reply."""

    if has_blocking_reference_ambiguity(observation) and (
        decision.proposals.interaction is None
        or decision.proposals.interaction.action != "ask_clarification"
    ):
        raise ValueError("ambiguous_work_identity_requires_clarification")


__all__ = [
    "constrain_ambiguity_schema",
    "has_blocking_reference_ambiguity",
    "validate_ambiguity_coverage",
]
