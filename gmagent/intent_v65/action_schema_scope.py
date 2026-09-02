from __future__ import annotations

"""Scope provider action enums from immutable runtime capabilities."""

from copy import deepcopy
from typing import Any

from .contracts import ACTION_ENVELOPE_SCHEMA, SemanticObservation
from .execution_obligation import DURABLE_ACTIONS
from .active_execution_facts import has_active_agent_execution
from .action_active_update_scope import has_explicit_execution_stop
from .action_schema_execution import (
    execution_actions, execution_variants, set_execution_actions,
)
from .action_lifecycle_schema import constrain_execution_followup
from .action_suggestion_scope import constrain_agent_suggestion
from .explicit_agent_service import requires_explicit_agent_service

def scoped_action_schema(
    observation: SemanticObservation,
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
    gm_addressed = bool(
        (payload.get("trusted_action_facts") or {}).get("gm_explicitly_addressed")
    )

    allowed_execution = execution_actions(schema)
    allowed_interaction = _interaction_actions(schema)
    _constrain_delta_indexes(schema, len(observation.task_deltas))
    if has_runtime_context and not explicit_agent_refs:
        allowed_execution.discard("invoke_agent")
    if has_runtime_context and not (explicit_agent_refs or gm_addressed):
        allowed_interaction.discard("request_authorization")
        allowed_execution.discard("request_approval")
    if explicit_agent_refs:
        schema["properties"]["participation"]["properties"][
            "human_coverage"
        ]["enum"] = ["none", "in_progress", "not_applicable"]
    if has_directory_context and not has_agent:
        allowed_execution.difference_update({"invoke_agent", *DURABLE_ACTIONS})
        allowed_interaction.discard("suggest_agent_task")
    if not observation.task_deltas:
        allowed_execution.difference_update(DURABLE_ACTIONS)
        allowed_interaction.discard("suggest_agent_task")
    else:
        # invoke_agent is the structurally separate one-shot lane. Durable
        # deltas use durable effects or no action; they cannot be smuggled into
        # an ephemeral Agent invocation.
        allowed_execution.discard("invoke_agent")
    constrain_agent_suggestion(allowed_interaction, observation)
    if requires_explicit_agent_service(observation, payload):
        # This is a typed one-shot capability lane, not a semantic guess.  A
        # request_approval proposal cannot satisfy its existing coverage
        # contract and would only force a redundant revision call.
        allowed_execution.intersection_update({"invoke_agent"})
    active_refs = (
        payload.get("trusted_action_facts") or {}
    ).get("active_execution_work_refs") or []
    if not active_refs or not (
        has_explicit_execution_stop(observation)
        or observation.execution_followup in {"cancel", "destructive_change"}
    ):
        allowed_execution.discard("stop_execution")
    if (
        observation.execution_followup
        not in {"cancel", "reassign", "destructive_change"}
        and observation.task_deltas
        and all(
            has_active_agent_execution(index, observation, payload)
            for index in range(len(observation.task_deltas))
        )
    ):
        allowed_execution.difference_update(DURABLE_ACTIONS)
    if not any(delta.user_execution_plan for delta in observation.task_deltas):
        allowed_interaction.discard("propose_execution_plan")

    set_execution_actions(schema, allowed_execution)
    interaction = schema["properties"]["interaction"]["anyOf"][0]
    interaction["properties"]["action"]["enum"] = sorted(allowed_interaction)
    constrain_execution_followup(schema, observation)
    return schema


def _constrain_delta_indexes(schema: dict[str, Any], count: int) -> None:
    """Make impossible delta references unrepresentable to the provider."""

    readiness = schema["properties"]["work_readiness"]
    readiness["minItems"] = count
    readiness["maxItems"] = count
    interaction_indexes = schema["properties"]["interaction"]["anyOf"][0][
        "properties"
    ]["source_delta_indexes"]
    execution_indexes = [
        variant["properties"]["source_delta_indexes"]
        for variant in execution_variants(schema)
    ]
    if count == 0:
        readiness["maxItems"] = 0
        for indexes in (interaction_indexes, *execution_indexes):
            indexes["maxItems"] = 0
        return
    allowed = list(range(count))
    readiness["items"]["properties"]["source_delta_index"]["enum"] = allowed
    for indexes in (interaction_indexes, *execution_indexes):
        indexes["items"]["enum"] = allowed


def _interaction_actions(schema: dict[str, Any]) -> set[str]:
    return set(
        schema["properties"]["interaction"]["anyOf"][0]["properties"][
            "action"
        ]["enum"]
    )
__all__ = ["scoped_action_schema"]
