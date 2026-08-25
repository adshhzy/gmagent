from __future__ import annotations

"""Ground collaboration-state claims in typed execution evidence."""

from typing import Any

from .action_execution_coverage import has_execution_coverage


def validate_readiness_evidence(
    decision: Any, observation: Any, payload: dict[str, Any],
) -> None:
    for item in decision.work_readiness:
        if (
            item.collaboration_state == "executing"
            and not has_execution_coverage(
                item.source_delta_index, observation, payload,
            )
        ):
            raise ValueError(
                "action_executing_state_requires_typed_execution_coverage"
            )


__all__ = ["validate_readiness_evidence"]
