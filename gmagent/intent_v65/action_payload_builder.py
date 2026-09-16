from __future__ import annotations

"""Build the full fact payload used by Action schema scopes and validators."""

from typing import Any

from .action_context import (
    compact_group_directory,
    compact_recent_interventions,
    compact_recent_messages,
    compact_work_items,
    semantic_observation_payload,
)
from .collaboration_context import build_collaboration_context
from .contracts import SemanticObservation
from .execution_envelope_scope import scoped_runtime_facts
from ..lifecycle_contract.facts import attach_lifecycle_facts


def build_action_arbiter_payload(
    message: Any,
    observation: SemanticObservation,
    recent_messages: list[dict[str, Any]],
    group_members: list[dict[str, Any]],
    work_items: list[dict[str, Any]],
    formation_policy: str,
    trusted_runtime_facts: dict[str, Any] | None = None,
    recent_interventions: list[dict[str, Any]] | None = None,
    open_obligations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    runtime_facts = scoped_runtime_facts(
        observation, trusted_runtime_facts or {},
    )
    directory = compact_group_directory(
        group_members,
        current_actor_refs=tuple(filter(None, (
            getattr(message, "author", None),
            getattr(message, "author_id", None),
        ))),
    )
    return attach_lifecycle_facts({
        "current_message": message.model_dump(by_alias=True),
        "recent_messages": compact_recent_messages(recent_messages),
        "recent_interventions": compact_recent_interventions(
            recent_interventions or []
        ),
        "open_participation_obligations": _open_obligations(
            open_obligations or []
        ),
        "group_directory": directory,
        "work_items": compact_work_items(work_items, observation),
        "policy_context": {"formation_policy": formation_policy},
        "trusted_action_facts": runtime_facts,
        "collaboration_context": build_collaboration_context(
            observation, work_items, runtime_facts, directory,
        ),
        "semantic_observation": semantic_observation_payload(observation),
    }, observation)


def _open_obligations(values: list[dict[str, Any]]) -> list[dict[str, Any]]:
    fields = (
        "id", "kind", "work_intent_id", "topic", "acceptable_actions",
        "evidence_message_ids",
    )
    return [
        {
            key: item.get(key)
            for key in fields
            if item.get(key) not in (None, "", [], {})
        }
        for item in values[-6:]
        if item.get("status") == "open"
    ]


__all__ = ["build_action_arbiter_payload"]
