from __future__ import annotations

"""Provider contract for a rejected explicit user-graph handoff."""

from typing import Any

from .action_envelope import ActionDecisionEnvelope
from .action_schema_scope import scoped_action_schema
from .contracts import SemanticObservation


def requires_graph_handoff_confirmation(
    observation: SemanticObservation,
    payload: dict[str, Any],
) -> bool:
    codes = {
        item.get("code")
        for verdict in payload.get("rejected_verdicts") or []
        for item in verdict.get("violations") or []
    }
    return "GRAPH_DISPATCH_REQUIRES_APPROVAL" in codes and any(
        delta.execution_commitment == "agent_handoff"
        and delta.user_execution_plan is not None
        and delta.user_execution_plan.mode == "user_defined"
        for delta in observation.task_deltas
    )


def constrain_graph_handoff_confirmation(
    schema: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    interaction = schema["properties"]["interaction"]["anyOf"][0]
    properties = interaction["properties"]
    properties["source_delta_indexes"]["minItems"] = 1
    properties["action"]["enum"] = [
        "propose_execution_plan", "request_authorization",
        "suggest_agent_task",
    ]
    explicit = (payload.get("trusted_action_facts") or {}).get(
        "explicit_agent_refs"
    ) or []
    if explicit:
        properties["target_agent_refs"]["items"]["enum"] = explicit
    properties["message_draft"] = {"type": "string", "minLength": 1}
    schema["properties"]["interaction"] = interaction
    schema["properties"]["execution"]["maxItems"] = 0
    participation = schema["properties"]["participation"]["properties"]
    participation["disposition"]["enum"] = ["act_now"]
    participation["basis"]["enum"] = ["handoff_ready"]
    participation["human_coverage"]["enum"] = ["none"]


def scoped_revision_schema(
    observation: SemanticObservation,
    payload: dict[str, Any],
) -> dict[str, Any]:
    schema = scoped_action_schema(observation, payload)
    if requires_graph_handoff_confirmation(observation, payload):
        constrain_graph_handoff_confirmation(schema, payload)
    return schema


def validate_graph_handoff_confirmation(
    decision: ActionDecisionEnvelope,
    observation: SemanticObservation,
    payload: dict[str, Any],
) -> None:
    if requires_graph_handoff_confirmation(observation, payload) and (
        decision.proposals.interaction is None
        or decision.proposals.interaction.action not in {
            "propose_execution_plan", "request_authorization",
            "suggest_agent_task",
        }
    ):
        raise ValueError("rejected_user_graph_requires_visible_confirmation")


__all__ = [
    "constrain_graph_handoff_confirmation",
    "requires_graph_handoff_confirmation",
    "scoped_revision_schema",
    "validate_graph_handoff_confirmation",
]
