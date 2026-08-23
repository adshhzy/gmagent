from __future__ import annotations

"""Typed gate for the optional execution-directive LLM review."""

from .contracts import UnifiedMessageObservationV6


def directive_review_indexes(
    observation: UnifiedMessageObservationV6,
) -> tuple[int, ...]:
    boundary_fields = {"deliverable", "deadline"}
    specification_fields = {"scope", "constraints", "acceptance_criteria"}
    selected: list[int] = []
    for index, delta in enumerate(observation.task_deltas):
        fields = {item.field for item in delta.field_ops}
        eligible_commitment = (
            delta.formation_signal == "task_confirmed"
            and delta.link_type != "new_intent"
            and delta.execution_commitment in {
                "approver_confirmation", "request_only",
            }
        )
        conservative_boundary = (
            delta.execution_directive == "permission_only"
            and bool(boundary_fields.intersection(fields))
        )
        aggressive_boundary = (
            delta.execution_directive == "proceed_now"
            and bool(fields)
            and fields.issubset(specification_fields)
        )
        if eligible_commitment and (conservative_boundary or aggressive_boundary):
            selected.append(index)
    return tuple(selected)


__all__ = ["directive_review_indexes"]
