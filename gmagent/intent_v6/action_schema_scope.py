from __future__ import annotations

"""Scope provider action enums from immutable runtime capabilities."""

from copy import deepcopy
from typing import Any

from .ambiguous_reference_contract import (
    constrain_ambiguity_schema, has_blocking_reference_ambiguity,
)
from .contracts import ACTION_ENVELOPE_SCHEMA, UnifiedMessageObservationV6
from .execution_obligation import DURABLE_ACTIONS, has_open_durable_obligation
from .explicit_agent_service import (
    constrain_explicit_agent_service_schema,
    requires_explicit_agent_service,
)

def scoped_action_schema(
    observation: UnifiedMessageObservationV6,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Hide effects that finite contracts would necessarily reject.

    This changes provider affordances before inference.  It does not inspect
    natural-language text and does not choose or rewrite an action.
    """

    schema = deepcopy(ACTION_ENVELOPE_SCHEMA)
    has_runtime_context = payload is not None
    payload = payload or {}
    directory = payload.get("group_directory") or []
    has_directory_context = "group_directory" in payload
    has_agent = any(item.get("actor_type") == "agent" for item in directory)
    explicit_agent_refs = tuple(
        (payload.get("trusted_action_facts") or {}).get("explicit_agent_refs")
        or ()
    )

    allowed_execution = _execution_actions(schema)
    allowed_interaction = _interaction_actions(schema)
    if not any(
        delta.execution_directive == "proceed_now"
        for delta in observation.task_deltas
    ) and not has_open_durable_obligation(payload):
        allowed_execution.difference_update(DURABLE_ACTIONS)
    if has_runtime_context and not explicit_agent_refs:
        allowed_execution.discard("invoke_agent")
    if has_directory_context and not has_agent:
        allowed_execution.difference_update({"invoke_agent", *DURABLE_ACTIONS})
        allowed_interaction.discard("suggest_agent_task")
    if not observation.task_deltas:
        allowed_execution.difference_update(DURABLE_ACTIONS)
        allowed_interaction.discard("suggest_agent_task")

    schema["properties"]["execution"]["items"]["properties"]["action"][
        "enum"
    ] = sorted(allowed_execution)
    if "invoke_agent" not in allowed_execution:
        # Durable proposals read their objective from the referenced TaskDelta.
        # Encoding that invariant in the provider schema avoids a predictable
        # reject/revision cycle without changing the model's chosen action.
        schema["properties"]["execution"]["items"]["properties"][
            "instruction"
        ] = {"type": "null"}
    if requires_explicit_agent_service(observation, payload):
        constrain_explicit_agent_service_schema(schema, explicit_agent_refs)
    interaction = schema["properties"]["interaction"]["anyOf"][0]
    interaction["properties"]["action"]["enum"] = sorted(allowed_interaction)
    if has_blocking_reference_ambiguity(observation):
        constrain_ambiguity_schema(schema)
    return schema


def _execution_actions(schema: dict[str, Any]) -> set[str]:
    return set(
        schema["properties"]["execution"]["items"]["properties"]["action"][
            "enum"
        ]
    )


def _interaction_actions(schema: dict[str, Any]) -> set[str]:
    return set(
        schema["properties"]["interaction"]["anyOf"][0]["properties"][
            "action"
        ]["enum"]
    )


__all__ = ["scoped_action_schema"]
