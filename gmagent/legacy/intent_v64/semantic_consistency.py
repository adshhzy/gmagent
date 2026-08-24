from __future__ import annotations

"""Retired V6.4 cross-field semantic validation.

V6.5 deliberately does not import this module. Semantic facts remain
independent and are interpreted once by the Action Arbiter.
"""

from typing import Any

from ...domain_contracts import SemanticObservation
from .handoff_consistency import validate_handoff_consistency


def validate_semantic_consistency(
    payload: dict[str, Any],
    observation: SemanticObservation,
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
    for delta in observation.task_deltas:
        assigns_author = any(
            op.field in {"owner", "execution_owner"}
            and op.operation in {"set", "supersede"}
            and str(op.value or "").strip().casefold() in author_refs
            for op in delta.field_ops
        )
        if assigns_author and delta.execution_commitment != "proposer_commitment":
            raise ValueError("self_owner_requires_proposer_commitment")


__all__ = ["validate_semantic_consistency"]
