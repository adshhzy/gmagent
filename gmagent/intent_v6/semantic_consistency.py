from __future__ import annotations

"""Reject contradictory semantic fields without rewriting model meaning."""

from typing import Any

from .contracts import UnifiedMessageObservationV6
from .handoff_consistency import validate_handoff_consistency


def validate_semantic_consistency(
    payload: dict[str, Any],
    observation: UnifiedMessageObservationV6,
) -> None:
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

__all__ = ["validate_semantic_consistency"]
