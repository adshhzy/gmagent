from __future__ import annotations

"""Finite contract for explicitly addressed, one-shot Agent services."""

from typing import Any

from .action_envelope import ActionDecisionEnvelope
from .ambiguous_reference_contract import has_blocking_reference_ambiguity
from .contracts import SemanticObservation
from ..lifecycle_contract.answer_scope import permits_lifecycle_answer


_SERVICE_KINDS = {
    "one_shot_action", "business_lookup", "informational_query",
    "diagnostic_request", "transformation_request", "realtime_query",
}


def requires_explicit_agent_service(
    observation: SemanticObservation,
    payload: dict[str, Any],
) -> bool:
    """Return a trusted, typed obligation without interpreting message text."""

    if permits_lifecycle_answer(observation, payload, explicit_target=True):
        return False
    if has_blocking_reference_ambiguity(observation) or not (
        payload.get("trusted_action_facts") or {}
    ).get(
        "explicit_agent_refs"
    ):
        return False
    already_executed = any(
        item.get("message_id") == observation.message_id
        and item.get("action") == "execute_agent"
        for item in payload.get("recent_interventions") or []
    )
    return not already_executed and any(
        act.act_type in {"request", "question"}
        and act.durability in {"immediate", "session"}
        and act.semantic_kind in _SERVICE_KINDS
        for act in observation.message_acts
    )


def constrain_explicit_agent_service_schema(
    schema: dict[str, Any],
    explicit_agent_refs: tuple[str, ...],
) -> None:
    """Make every provider-valid execution satisfy the one-shot contract."""

    execution = schema["properties"]["execution"]
    execution["minItems"] = 1
    variants = execution["items"].get("anyOf") or [execution["items"]]
    invoke = next(
        item for item in variants
        if "invoke_agent" in item["properties"]["action"]["enum"]
    )
    execution["items"] = invoke
    properties = invoke["properties"]
    properties["action"]["enum"] = ["invoke_agent"]
    properties["source_delta_indexes"] = {
        "type": "array", "maxItems": 0,
        "items": {"type": "integer", "minimum": 0},
    }
    properties["target_agent_refs"] = {
        "type": "array", "minItems": 1, "maxItems": 12,
        "items": {"type": "string", "enum": list(explicit_agent_refs)},
    }
    properties["effect_level"]["enum"] = ["read_only"]
    properties["instruction"] = {"type": "string", "minLength": 1}


def validate_explicit_service_coverage(
    decision: ActionDecisionEnvelope,
    observation: SemanticObservation,
    payload: dict[str, Any],
) -> None:
    """Reject omission defensively; never invent or rewrite an action."""

    if requires_explicit_agent_service(observation, payload) and not any(
        item.action == "invoke_agent" for item in decision.proposals.execution
    ):
        raise ValueError("explicit_agent_immediate_request_requires_invoke_agent")


__all__ = [
    "constrain_explicit_agent_service_schema",
    "requires_explicit_agent_service",
    "validate_explicit_service_coverage",
]
