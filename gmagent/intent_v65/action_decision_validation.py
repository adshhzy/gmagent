from __future__ import annotations

"""One invariant stack shared by initial and revised Action decisions."""

from typing import Any

from .action_active_execution_consistency import (
    validate_active_execution_suggestion,
)
from .action_blocker_consistency import validate_uncovered_blocker_state
from .action_grounding import validate_action_grounding
from .action_readiness_consistency import validate_readiness_evidence
from .action_repeat_consistency import validate_repeated_interaction
from .action_request_consistency import validate_explicit_service_coverage
from .action_start_consistency import validate_ready_start_coverage
from .action_timing_consistency import validate_collaboration_timing


def validate_action_decision(
    decision: Any,
    observation: Any,
    payload: dict[str, Any],
    *,
    allowed_evidence_message_ids: set[str],
) -> None:
    validate_action_grounding(
        decision,
        observation,
        allowed_evidence_message_ids=allowed_evidence_message_ids,
        recent_interventions=payload.get("recent_interventions") or [],
        action_payload=payload,
    )
    validate_explicit_service_coverage(decision, observation, payload)
    validate_readiness_evidence(decision, observation, payload)
    validate_active_execution_suggestion(decision, observation, payload)
    validate_repeated_interaction(decision, observation, payload)
    validate_uncovered_blocker_state(decision, observation)
    validate_collaboration_timing(decision, observation, payload)
    validate_ready_start_coverage(decision, observation, payload)


__all__ = ["validate_action_decision"]
