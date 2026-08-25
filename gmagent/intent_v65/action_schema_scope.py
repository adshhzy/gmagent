from __future__ import annotations

"""Scope provider action enums from immutable runtime capabilities."""

from copy import deepcopy
from typing import Any

from .action_collaboration_schema import constrain_uncovered_blocker
from .action_conflict_schema import constrain_protected_change_conflict
from .ambiguous_reference_contract import (
    constrain_ambiguity_schema, has_blocking_reference_ambiguity,
)
from .contracts import ACTION_ENVELOPE_SCHEMA, SemanticObservation
from .execution_obligation import DURABLE_ACTIONS
from .explicit_agent_service import (
    constrain_explicit_agent_service_schema,
    requires_explicit_agent_service,
)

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

    allowed_execution = _execution_actions(schema)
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
    if not any(delta.user_execution_plan for delta in observation.task_deltas):
        allowed_interaction.discard("propose_execution_plan")

    _set_execution_actions(schema, allowed_execution)
    if requires_explicit_agent_service(observation, payload):
        constrain_explicit_agent_service_schema(schema, explicit_agent_refs)
    interaction = schema["properties"]["interaction"]["anyOf"][0]
    interaction["properties"]["action"]["enum"] = sorted(allowed_interaction)
    constrain_uncovered_blocker(schema, payload)
    constrain_protected_change_conflict(schema, payload)
    if has_blocking_reference_ambiguity(observation):
        constrain_ambiguity_schema(schema)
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
        for variant in _execution_variants(schema)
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


def _execution_actions(schema: dict[str, Any]) -> set[str]:
    return {
        action
        for variant in _execution_variants(schema)
        for action in variant["properties"]["action"]["enum"]
    }


def _execution_variants(schema: dict[str, Any]) -> list[dict[str, Any]]:
    items = schema["properties"]["execution"]["items"]
    return list(items.get("anyOf") or [items])


def _set_execution_actions(schema: dict[str, Any], allowed: set[str]) -> None:
    items = schema["properties"]["execution"]["items"]
    kept: list[dict[str, Any]] = []
    for variant in _execution_variants(schema):
        actions = set(variant["properties"]["action"]["enum"])
        selected = sorted(actions.intersection(allowed))
        if not selected:
            continue
        variant["properties"]["action"]["enum"] = selected
        kept.append(variant)
    items["anyOf"] = kept


def _interaction_actions(schema: dict[str, Any]) -> set[str]:
    return set(
        schema["properties"]["interaction"]["anyOf"][0]["properties"][
            "action"
        ]["enum"]
    )


__all__ = ["scoped_action_schema"]
