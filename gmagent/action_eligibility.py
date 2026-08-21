from __future__ import annotations

"""Pure projection from verified task evidence to an Agent action lane.

Natural-language understanding, directory lookup, and task-state projection
belong to their respective layers.  This module receives only typed booleans
and closed-vocabulary values, then explains whether an unassigned work item
should be recorded, suggested, dispatched, or clarified.  Keeping the
projection pure prevents individual policy branches from redefining "a human
is already executing" or "safe autonomous execution" in incompatible ways.
"""

from dataclasses import dataclass
from typing import Literal


ActionEligibilityOutcome = Literal[
    "record",
    "suggest",
    "dispatch",
    "clarify",
]


@dataclass(frozen=True, slots=True)
class ActionEligibilityEvidence:
    formation_policy: str
    executable_agent_available: bool
    actor_authorized: bool
    task_confirmed: bool
    task_runnable: bool
    risk_class: str
    natural_execution_commitment: bool
    explicit_agent_handoff: bool = False
    system_planning_requested: bool = False
    human_execution_committed: bool = False
    requires_human_review: bool = False
    has_unresolved_conflicts: bool = False
    active_effect_exists: bool = False
    guarded_high_risk_execution: bool = False
    parent_execution_authorized: bool = True


@dataclass(frozen=True, slots=True)
class ActionEligibilityProjection:
    outcome: ActionEligibilityOutcome
    reason_codes: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "outcome": self.outcome,
            "reasonCodes": list(self.reason_codes),
        }


def compile_action_eligibility(
    evidence: ActionEligibilityEvidence,
) -> ActionEligibilityProjection:
    if not evidence.executable_agent_available:
        return _projection("record", "no_executable_agent")
    if evidence.has_unresolved_conflicts or not evidence.task_runnable:
        return _projection(
            "clarify",
            "unresolved_task_conflicts"
            if evidence.has_unresolved_conflicts
            else "task_not_runnable",
        )
    if evidence.active_effect_exists:
        return _projection("record", "active_execution_effect_exists")
    if (
        not evidence.parent_execution_authorized
        and not evidence.explicit_agent_handoff
    ):
        return _projection(
            "record",
            "child_parent_execution_not_authorized",
        )
    if (
        evidence.human_execution_committed
        and not evidence.explicit_agent_handoff
        and not evidence.system_planning_requested
    ):
        return _projection("record", "human_execution_already_committed")
    if not evidence.task_confirmed:
        return _projection("suggest", "task_requires_confirmation")
    if evidence.requires_human_review:
        return _projection("suggest", "typed_human_review_required")
    if not evidence.actor_authorized:
        return _projection("suggest", "directory_authority_not_verified")
    if (
        evidence.risk_class == "high"
        and not evidence.explicit_agent_handoff
        and not evidence.guarded_high_risk_execution
    ):
        return _projection("suggest", "high_risk_requires_explicit_handoff")
    execution_requested = bool(
        evidence.natural_execution_commitment
        or evidence.explicit_agent_handoff
        or evidence.system_planning_requested
    )
    if (
        evidence.formation_policy == "auto_authorized"
        and execution_requested
        and (
            evidence.risk_class in {"low", "unknown"}
            or (
                evidence.risk_class == "high"
                and evidence.guarded_high_risk_execution
            )
        )
    ):
        return _projection(
            "dispatch",
            "authorized_guarded_high_risk_execution"
            if evidence.risk_class == "high"
            else "authorized_safe_execution",
        )
    if evidence.formation_policy == "manual":
        return _projection("record", "manual_policy")
    return _projection("suggest", "human_confirmation_required")


def _projection(
    outcome: ActionEligibilityOutcome,
    *reason_codes: str,
) -> ActionEligibilityProjection:
    return ActionEligibilityProjection(
        outcome=outcome,
        reason_codes=tuple(reason_codes),
    )


__all__ = [
    "ActionEligibilityEvidence",
    "ActionEligibilityProjection",
    "compile_action_eligibility",
]
