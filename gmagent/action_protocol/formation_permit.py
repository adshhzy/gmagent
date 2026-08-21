from __future__ import annotations

"""Map the LLM's semantic formation decision onto the lifecycle boundary.

The language model owns the meaning of ``formation_signal``.  This module is
deliberately mechanical: it does not second-guess that decision with actor,
readiness, timing, or Agent-availability heuristics.  Authority remains an
independent hard invariant in ``validators.state_authority``.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from ..domain_contracts import ObservedTaskDelta
FormationAction = Literal[
    "record_candidate", "form_task", "update_existing",
]


class FormationPermit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: FormationAction
    reason_code: str
    resolved_work_ref: str | None = None


def evaluate_formation_permit(
    delta: ObservedTaskDelta,
    resolved_work_ref: str | None,
) -> FormationPermit:
    """Translate semantic maturity to one lifecycle command."""

    if resolved_work_ref:
        if (
            resolved_work_ref.startswith("candidate:")
            and delta.formation_signal == "task_confirmed"
        ):
            return FormationPermit(
                action="form_task",
                reason_code="llm_confirmed_candidate",
                resolved_work_ref=resolved_work_ref,
            )
        return FormationPermit(
            action="update_existing",
            reason_code="resolved_work_update",
            resolved_work_ref=resolved_work_ref,
        )
    # Exact runtime identity is authoritative.  A create event without a
    # resolvable ID is new work even if the model redundantly labels its
    # link_type as candidate/task.
    if delta.event_type == "create":
        if delta.formation_signal == "task_confirmed":
            return FormationPermit(
                action="form_task",
                reason_code="llm_confirmed_new_work",
            )
        return FormationPermit(
            action="record_candidate",
            reason_code="llm_proposed_new_work",
        )
    return FormationPermit(
        action="update_existing",
        reason_code="unresolved_existing_work",
    )


__all__ = ["FormationPermit", "evaluate_formation_permit"]
