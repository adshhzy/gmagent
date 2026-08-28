from __future__ import annotations

"""Typed Observer proof that human delivery already covers the work."""

from typing import Any


def is_semantically_human_covered(
    observation: Any, payload: dict[str, Any],
) -> bool:
    deltas = observation.task_deltas
    if not deltas or not all(
        delta.delivery_coverage == "fully_covered" for delta in deltas
    ):
        return False
    facts = payload.get("trusted_action_facts") or {}
    if facts.get("gm_explicitly_addressed") or facts.get("explicit_agent_refs"):
        return False
    if observation.execution_followup not in {"none", "compatible_update"}:
        return False
    if any(
        delta.event_type in {"block", "cancel", "approval_required"}
        for delta in deltas
    ):
        return False
    if (payload.get("collaboration_context") or {}).get(
        "current_exclusive_changes"
    ):
        return False
    return {
        act.requested_service for act in observation.message_acts
    }.issubset({"none", "work_change", "work_execution"})


__all__ = ["is_semantically_human_covered"]
