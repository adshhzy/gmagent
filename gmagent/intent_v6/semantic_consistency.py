from __future__ import annotations

"""Reject contradictory semantic fields without rewriting model meaning."""

from typing import Any

from .contracts import UnifiedMessageObservationV6
from .handoff_consistency import validate_handoff_consistency


def validate_semantic_consistency(
    payload: dict[str, Any],
    observation: UnifiedMessageObservationV6,
) -> None:
    _validate_lifecycle(observation)
    validate_handoff_consistency(observation)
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
    new_work = [delta for delta in observation.task_deltas
                if delta.link_type == "new_intent"]
    if new_work and not any(
        act.semantic_kind in {"durable_work", "scheduled_action"}
        for act in durable_acts
    ):
        raise ValueError("new_intent_requires_new_work_act")
    if any(delta.work_relation == "same_work" for delta in new_work):
        raise ValueError("new_intent_cannot_be_same_work")
    for act in observation.message_acts:
        if (
            act.semantic_kind == "durable_work"
            and act.durability not in {"durable", "scheduled"}
        ):
            raise ValueError("durable_semantic_kind_requires_durable_lifecycle")
        if (
            act.semantic_kind == "one_shot_action"
            and act.durability not in {"immediate", "session"}
        ):
            raise ValueError("one_shot_action_cannot_be_durable")

__all__ = ["validate_semantic_consistency"]
