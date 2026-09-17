from __future__ import annotations

"""Provider affordances for one bounded protocol revision."""

from copy import deepcopy
from typing import Any

from .action_revision_authorization import (
    constrain_authorization_request,
    requires_authorization_request,
)
from .action_revision_suggestion import (
    constrain_safe_suggestion,
    requires_safe_suggestion,
)
from .action_schema_scope import scoped_action_schema
from .action_schema_access import copy_interaction_variant
from .contracts import SemanticObservation
from ..lifecycle_contract import selected_version
from .action_schema_execution import execution_actions, set_execution_actions
from .action_revision_affordances import retain_revision_affordances
from .action_approval_schema import constrain_approval_schema


_IMMUTABLE_EXECUTION_REJECTIONS = {
    "AGENT_INVOCATION_REQUIRES_EXPLICIT_ADDRESSEE",
    "AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY",
    "DECOMPOSITION_REQUEST_NOT_OBSERVED",
    "DECOMPOSITION_REQUIRES_EXECUTION_AUTHORITY",
    "GRAPH_DISPATCH_REQUIRES_APPROVAL",
    "STOP_REQUIRES_AUTHORITY",
    "DUPLICATE_ACTIVE_EXECUTION",
}


def scoped_revision_schema(
    observation: SemanticObservation,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Exclude the exact execution effect already rejected by an invariant.

    This does not choose a replacement action.  The Action Arbiter still
    decides among silence, interaction and other legal effects.
    """

    schema = scoped_action_schema(observation, payload)
    _remove_execution_actions(schema, rejected_execution_actions(payload))
    if selected_version() == "i14":
        retain_revision_affordances(
            schema, graph_confirmation=_requires_graph_confirmation(observation, payload),
            authorization_request=requires_authorization_request(payload),
            safe_suggestion=requires_safe_suggestion(payload),
        )
        constrain_approval_schema(schema)
        return schema
    if _requires_graph_confirmation(observation, payload):
        _constrain_graph_confirmation(schema, payload)
    elif requires_authorization_request(payload):
        constrain_authorization_request(schema)
    elif requires_safe_suggestion(payload):
        constrain_safe_suggestion(schema, payload)
    return schema


def rejected_execution_actions(payload: dict[str, Any]) -> set[str]:
    rejected: set[str] = set()
    for verdict in payload.get("rejected_verdicts") or []:
        if not isinstance(verdict, dict) or verdict.get("proposal_kind") != "execution":
            continue
        codes = {
            str(item.get("code") or "")
            for item in verdict.get("violations") or []
            if isinstance(item, dict)
        }
        action = str(verdict.get("action") or "")
        if action and codes.intersection(_IMMUTABLE_EXECUTION_REJECTIONS):
            rejected.add(action)
    return rejected


def _remove_execution_actions(
    schema: dict[str, Any],
    rejected: set[str],
) -> None:
    if not rejected:
        return
    if selected_version() == "i14":
        allowed = execution_actions(schema) - rejected
        set_execution_actions(schema, allowed)
        if not allowed:
            schema["properties"]["execution"].pop("minItems", None)
        return
    items = schema["properties"]["execution"]["items"]
    variants = items.get("anyOf") or [items]
    kept: list[dict[str, Any]] = []
    for variant in variants:
        actions = set(variant["properties"]["action"]["enum"]) - rejected
        if actions:
            variant["properties"]["action"]["enum"] = sorted(actions)
            kept.append(variant)
    items["anyOf"] = kept


def _requires_graph_confirmation(
    observation: SemanticObservation,
    payload: dict[str, Any],
) -> bool:
    codes = {
        str(item.get("code") or "")
        for verdict in payload.get("rejected_verdicts") or []
        for item in verdict.get("violations") or []
        if isinstance(verdict, dict) and isinstance(item, dict)
    }
    return "GRAPH_DISPATCH_REQUIRES_APPROVAL" in codes and any(
        delta.user_execution_plan is not None
        for delta in observation.task_deltas
    )


def _constrain_graph_confirmation(
    schema: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    interaction = copy_interaction_variant(schema)
    if interaction is None:
        return
    propose = deepcopy(interaction)
    propose["properties"]["action"]["enum"] = ["propose_execution_plan"]
    propose["properties"]["purpose"]["enum"] = [
        "preview_execution_plan",
    ]
    propose["properties"]["source_delta_indexes"]["minItems"] = 1
    propose["properties"]["target_agent_refs"]["minItems"] = 1
    targets = list(
        (payload.get("trusted_action_facts") or {}).get("explicit_agent_refs")
        or ()
    )
    if targets:
        propose["properties"]["target_agent_refs"]["items"]["enum"] = targets
    propose["properties"]["message_draft"] = {"type": "string", "minLength": 1}

    authorize = deepcopy(interaction)
    authorize["properties"]["action"]["enum"] = ["request_authorization"]
    authorize["properties"]["purpose"]["enum"] = ["request_authority"]
    authorize["properties"]["source_delta_indexes"]["minItems"] = 1
    authorize["properties"]["target_agent_refs"]["maxItems"] = 0
    authorize["properties"]["message_draft"] = {"type": "string", "minLength": 1}

    schema["properties"]["interaction"] = {"anyOf": [propose, authorize]}
    schema["properties"]["execution"]["maxItems"] = 0
    participation = schema["properties"]["participation"]["properties"]
    participation["disposition"]["enum"] = ["act_now"]
    participation["basis"]["enum"] = ["handoff_ready"]
    participation["human_coverage"]["enum"] = ["none"]


__all__ = ["rejected_execution_actions", "scoped_revision_schema"]
