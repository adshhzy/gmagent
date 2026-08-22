from __future__ import annotations

"""Cross-field consistency checks for semantic observations.

These checks reject contradictory model fields; they never infer or rewrite
natural-language meaning.
"""

from typing import Any

from .contracts import UnifiedMessageObservationV6


def validate_semantic_consistency(
    payload: dict[str, Any],
    observation: UnifiedMessageObservationV6,
) -> None:
    _validate_lifecycle(observation)
    current = next(
        (
            item.get("current_message") or {}
            for item in payload.get("messages") or []
            if str(item.get("message_id") or "") == observation.message_id
        ),
        {},
    )
    author_refs = {
        str(current.get(key) or "").strip().casefold()
        for key in ("author", "author_id")
        if str(current.get(key) or "").strip()
    }
    if not author_refs:
        return
    for delta in observation.task_deltas:
        assigns_author = any(
            op.field == "owner"
            and op.operation in {"set", "supersede"}
            and str(op.value or "").strip().casefold() in author_refs
            for op in delta.field_ops
        )
        if assigns_author and delta.execution_commitment != "proposer_commitment":
            raise ValueError("self_owner_requires_proposer_commitment")


def _validate_lifecycle(observation: UnifiedMessageObservationV6) -> None:
    """Reject lifecycle contradictions without changing model semantics."""

    durable_acts = [
        act for act in observation.message_acts
        if act.durability in {"durable", "scheduled"}
    ]
    if observation.task_deltas and not durable_acts:
        raise ValueError("task_delta_requires_durable_message_act")
    for act in observation.message_acts:
        if (
            act.semantic_kind in {"durable_work", "task_update"}
            and act.durability not in {"durable", "scheduled"}
        ):
            raise ValueError("durable_semantic_kind_requires_durable_lifecycle")
        if (
            act.semantic_kind == "one_shot_action"
            and act.durability not in {"immediate", "session"}
        ):
            raise ValueError("one_shot_action_cannot_be_durable")


__all__ = ["validate_semantic_consistency"]
