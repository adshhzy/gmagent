from __future__ import annotations

"""Bounded protocol context for an Action Arbiter structured retry.

The context exposes legal schema affordances and typed observation indexes. It
does not inspect chat text, preserve rejected prose, or select a replacement
action for the model.
"""

import re
from typing import Any

from ..structured_retry import with_structured_retry_feedback
from .action_execution_coverage import has_execution_coverage
from .action_retry_schema import (
    legal_execution_actions,
    legal_interaction_actions,
    required_closed_shape,
)
from .contracts import SemanticObservation


_ACTION_ERROR_CODES = (
    "action_ready_authorized_start_requires_execution",
    "action_ready_explicit_start_without_owner_requires_effect",
    "action_execution_requires_actionable_collaboration_state",
    "action_actionable_state_requires_action",
    "action_executing_state_requires_typed_execution_coverage",
    "action_interaction_purpose_mismatch",
    "action_agent_suggestion_requires_actionable_collaboration_state",
    "action_mature_unowned_suggestion_has_human_executor",
    "action_uncovered_block_requires_actionable_collaboration",
    "needed participation without action must defer",
)


def with_action_retry_context(
    payload: dict[str, Any],
    error: BaseException,
    next_attempt: int,
    *,
    output_schema: dict[str, Any],
) -> dict[str, Any]:
    updated = with_structured_retry_feedback(
        payload, error, next_attempt=next_attempt,
    )
    observation = (
        payload.get("immutable_observation")
        or payload.get("semantic_observation")
        or {}
    )
    deltas = observation.get("task_deltas") or []
    typed_observation = SemanticObservation.model_validate(observation)
    legal_interactions = legal_interaction_actions(output_schema)
    legal_executions = legal_execution_actions(output_schema)
    updated["action_repair_context"] = {
        "error_code": _error_code(error),
        "delta_indexes": list(range(len(deltas))),
        "start_evidence_delta_indexes": [
            index
            for index, delta in enumerate(deltas)
            if _has_start_evidence(delta)
        ],
        "executing_allowed_delta_indexes": [
            index for index in range(len(deltas))
            if has_execution_coverage(index, typed_observation, payload)
        ],
        "legal_interaction_actions": legal_interactions,
        "legal_execution_actions": legal_executions,
        "required_closed_shape": required_closed_shape(
            output_schema, legal_interactions, legal_executions,
        ),
        "rejected_protocol_codes": sorted({
            str(item.get("code") or "")
            for verdict in payload.get("rejected_verdicts") or []
            if isinstance(verdict, dict)
            for item in verdict.get("violations") or []
            if isinstance(item, dict) and item.get("code")
        }),
        "instruction": (
            "Re-issue the same semantic decision using only these legal "
            "affordances. Every actionable delta needs one covering action; "
            "otherwise give it a truthful non-actionable collaboration_state. "
            "Use executing only for executing_allowed_delta_indexes. "
            "This protocol context is not conversation evidence and does not "
            "choose the replacement action."
        ),
    }
    return updated


def _error_code(error: BaseException) -> str:
    text = re.sub(r"\s+", " ", str(error or "")).strip()
    for code in _ACTION_ERROR_CODES:
        if code in text:
            return code.replace(" ", "_")
    return str(getattr(error, "category", "structured_output_error") or "")


def _has_start_evidence(delta: dict[str, Any]) -> bool:
    return bool({
        "explicit_agent_handoff",
        "explicit_start_request",
        "explicit_continue_request",
        "explicit_no_wait_request",
        "actual_reschedule_request",
    }.intersection(delta.get("commitment_evidence") or []))


__all__ = ["with_action_retry_context"]
