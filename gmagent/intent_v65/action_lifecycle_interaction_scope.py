from __future__ import annotations

"""Visible-interaction affordance for authorized lifecycle imperatives."""

from typing import Any
from ..lifecycle_contract.facts import lifecycle_action_scope


def constrain_authorized_lifecycle_interaction(
    schema: dict[str, Any], observation: Any, payload: dict[str, Any],
) -> None:
    if lifecycle_action_scope(observation, payload):
        return
    if (
        observation.execution_followup
        in {"retry", "reassign", "destructive_change"}
        and (payload.get("trusted_action_facts") or {}).get(
            "actor_has_decision_authority"
        )
    ):
        schema["properties"]["interaction"] = {"type": "null"}


__all__ = ["constrain_authorized_lifecycle_interaction"]
