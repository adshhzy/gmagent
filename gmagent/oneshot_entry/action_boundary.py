"""N1 scheduling only: a delivery fact cannot decide an Agent interaction.

Consume typed observations and exact persisted lineage, never chat text. This
opens the existing Arbiter's decision space; it creates no proposal or effect.
"""
from typing import Any

from . import enabled
from ..intent_v65.active_execution_facts import has_active_agent_execution


def agent_interaction_reason(observation: Any, payload: dict[str, Any]) -> str | None:
    if not enabled():
        return None
    if any(
        delta.execution_commitment == "agent_handoff"
        or "explicit_agent_handoff" in delta.commitment_evidence
        for delta in observation.task_deltas
    ):
        return "agent_execution_request"
    if observation.execution_followup == "compatible_update" and any(
        has_active_agent_execution(index, observation, payload)
        for index in range(len(observation.task_deltas))
    ):
        return "active_agent_compatible_update"
    return None
