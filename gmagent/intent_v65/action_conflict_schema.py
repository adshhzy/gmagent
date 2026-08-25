from __future__ import annotations

"""Finite affordance for an unauthorized protected-field conflict."""

from copy import deepcopy
from typing import Any

from .action_intervention_history import already_intervened_on_current_work
from .protected_change_policy import is_protected_conflict


def constrain_protected_change_conflict(
    schema: dict[str, Any], payload: dict[str, Any],
) -> None:
    context = payload.get("collaboration_context") or {}
    authority = context.get("authority_facts") or {}
    owned = set(authority.get("actor_owned_work_refs") or [])
    conflicts = [
        item for item in context.get("current_exclusive_changes") or []
        if is_protected_conflict(item) and item.get("work_ref") not in owned
    ]
    if (
        not conflicts
        or authority.get("actor_has_decision_authority")
        or already_intervened_on_current_work(payload)
    ):
        return
    interaction = deepcopy(schema["properties"]["interaction"]["anyOf"][0])
    interaction["properties"]["action"]["enum"] = [
        "ask_clarification", "notify_coordination",
    ]
    interaction["properties"]["timing_basis"]["enum"] = [
        "blocking_clarification",
    ]
    indexes = sorted({int(item["delta_index"]) for item in conflicts})
    source = interaction["properties"]["source_delta_indexes"]
    source["minItems"] = 1
    source["items"]["enum"] = indexes
    interaction["properties"]["target_agent_refs"]["maxItems"] = 0
    interaction["properties"]["message_draft"] = {
        "type": "string", "minLength": 1,
    }
    schema["properties"]["interaction"] = {"anyOf": [interaction]}
    schema["properties"]["execution"]["maxItems"] = 0
    participation = schema["properties"]["participation"]["properties"]
    participation["disposition"]["enum"] = ["act_now"]
    participation["basis"]["enum"] = ["blocking_ambiguity"]
    participation["human_coverage"]["enum"] = ["none"]


__all__ = ["constrain_protected_change_conflict"]
