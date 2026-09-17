from __future__ import annotations

"""Typed proof that a human-only group update has no action affordance."""

from typing import Any

from ..lifecycle_contract import selected_version


_VISIBLE_EVENTS = {"block", "cancel", "approval_required"}


def is_human_only_state_update(observation: Any, payload: dict[str, Any]) -> bool:
    directory = payload.get("group_directory")
    facts = payload.get("trusted_action_facts") or {}
    context = payload.get("collaboration_context") or {}
    if not observation.task_deltas or not isinstance(directory, list):
        return False
    if any(item.get("actor_type") == "agent" for item in directory):
        return False
    if facts.get("gm_explicitly_addressed") or facts.get(
        "active_execution_work_refs"
    ):
        return False
    if payload.get("open_participation_obligations"):
        return False
    if any(delta.event_type in _VISIBLE_EVENTS for delta in observation.task_deltas):
        return False
    if any(
        act.requested_service not in {"none", "work_change"}
        or act.semantic_kind in {"coordination", "safety", "informational_query"}
        for act in observation.message_acts
    ):
        return False
    if context.get("current_exclusive_changes") and not facts.get(
        "actor_has_decision_authority"
    ):
        return False
    if selected_version() == "i14":
        # Typed visible events above already exclude blockers from silent-only.
        return True
    coverage = context.get("coverage_facts") or {}
    return not bool(
        coverage.get("current_message_only_reports_uncovered_block")
        and not coverage.get("current_block_has_committed_resolver")
    )


__all__ = ["is_human_only_state_update"]
