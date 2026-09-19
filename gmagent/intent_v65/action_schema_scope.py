from __future__ import annotations

"""Scope provider action enums from immutable runtime capabilities."""

from copy import deepcopy
from typing import Any

from .contracts import ACTION_ENVELOPE_SCHEMA, SemanticObservation
from .execution_obligation import DURABLE_ACTIONS
from .active_execution_facts import has_active_agent_execution
from .action_active_update_scope import (
    constrain_covered_active_update,
    has_explicit_execution_stop,
    is_covered_active_update,
)
from .action_mixed_active_scope import constrain_mixed_active_updates
from .action_schema_execution import (
    execution_actions, execution_variants, set_execution_actions,
)
from .explicit_agent_service import (
    constrain_explicit_agent_service_schema,
    requires_explicit_agent_service,
)
from .action_lifecycle_schema import constrain_execution_followup
from .action_lifecycle_interaction_scope import constrain_authorized_lifecycle_interaction
from ..oneshot_entry.action_boundary import agent_interaction_reason
from ..lifecycle_contract.facts import lifecycle_action_scope
from .action_approval_schema import constrain_approval_schema
from ..lifecycle_contract import selected_version
from .context_answer_contract import constrain_context_answer_schema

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
    agent_interaction = agent_interaction_reason(observation, payload)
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
        # Asking for authority is not invoking an Agent or granting authority.
        observed_handoff = selected_version() == "i14" and any(
            d.execution_commitment == "agent_handoff" and "explicit_agent_handoff" in d.commitment_evidence
            for d in observation.task_deltas)
        if agent_interaction != "agent_execution_request" and not observed_handoff:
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
    active_refs = (
        payload.get("trusted_action_facts") or {}
    ).get("active_execution_work_refs") or []
    from ..execution_control import enabled as controls_enabled
    if not active_refs or not (
        has_explicit_execution_stop(observation)
        or observation.execution_followup in {"cancel", "destructive_change"}
        or (controls_enabled() and observation.execution_followup == 'reassign')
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
    if requires_explicit_agent_service(observation, payload):
        constrain_explicit_agent_service_schema(schema, explicit_agent_refs)
    interaction = schema["properties"]["interaction"]["anyOf"][0]
    interaction["properties"]["action"]["enum"] = sorted(allowed_interaction)
    constrain_execution_followup(schema, observation)
    constrain_authorized_lifecycle_interaction(schema, observation, payload)
    constrain_mixed_active_updates(schema, observation, payload)
    if (
        not agent_interaction
        and is_covered_active_update(observation, payload)
        and not lifecycle_action_scope(observation, payload)
    ):
        constrain_covered_active_update(schema)
    constrain_approval_schema(schema)
    constrain_context_answer_schema(schema, observation, payload)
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
