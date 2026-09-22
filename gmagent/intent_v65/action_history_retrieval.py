"""Bounded task-related history retrieval; it never chooses or suppresses actions."""
from copy import deepcopy

from ..lifecycle_contract import selected_version
from ..lifecycle_contract.facts import lifecycle_action_scope
from ..lifecycle_contract.history_refs import observation_work_refs
from .action_context import compact_recent_interventions


def attach_task_interaction_history(
    payload, observation, work_items, decisions,
):
    if selected_version() not in {"i13", "i14", "i16", "i17"} or not lifecycle_action_scope(
        observation, payload,
    ):
        return payload
    # Reuse the original consequential-action projection, without changing any
    # decision. Leave recent_interventions untouched for all existing validators.
    history = compact_recent_interventions(decisions, limit=len(decisions))
    refs = observation_work_refs(observation, work_items)
    # The newest four are already present in the original group-history window.
    related = [item for item in history[:-4]
               if refs.intersection(item.get("source_work_refs") or [])][-4:]
    result = deepcopy(payload)
    result["task_interaction_history"] = [
        {**deepcopy(item), "evidence_status": "accepted_decision_not_delivery"}
        for item in related
    ]
    return result
