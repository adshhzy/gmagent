from __future__ import annotations

"""Pure policy for Agent execution effects.

An AgentTask/dispatcher effect is not an IM response.  The historical policy
gate treated ``dispatch_agent`` like ``group_message`` and could therefore
erase an otherwise authorized task simply because no new chat reply was
needed.  This module keeps execution authorization separate from interaction
obligations and consumes only typed, server-verified evidence.
"""

from dataclasses import dataclass
from typing import Literal


ExecutionEffectAction = Literal[
    "not_applicable",
    "allow_dispatch",
    "defer_execution",
    "require_confirmation",
    "suppress_duplicate",
    "reject",
]


@dataclass(frozen=True, slots=True)
class ExecutionEffectEvidence:
    requested_action: str
    formation_policy: str
    actor_authorized: bool
    task_confirmed: bool
    task_runnable: bool
    task_contract_complete: bool
    mutation_commit_authorized: bool
    system_planning_requested: bool
    explicit_execution_contract: bool
    autonomous_safe_execution: bool
    requires_human_confirmation: bool
    has_unresolved_conflicts: bool
    lifecycle_active: bool
    active_effect_exists: bool = False


@dataclass(frozen=True, slots=True)
class ExecutionEffectVerdict:
    action: ExecutionEffectAction
    effect_allowed: bool
    response_obligation: bool
    reason_codes: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "effectAllowed": self.effect_allowed,
            "responseObligation": self.response_obligation,
            "reasonCodes": list(self.reason_codes),
        }


def compile_execution_effect_policy(
    evidence: ExecutionEffectEvidence,
) -> ExecutionEffectVerdict:
    """Authorize a dispatch effect without inventing an IM reply obligation.

    ``autonomous_safe_execution`` is accepted only together with independently
    verified directory authority, group policy, readiness and lifecycle
    evidence.  A model-authored reason code can therefore never grant dispatch
    by itself.
    """

    if evidence.requested_action != "create_agent_task":
        return _verdict("not_applicable", False, "not_dispatch_effect")
    if evidence.active_effect_exists:
        return _verdict(
            "suppress_duplicate",
            False,
            "active_agent_task_already_exists",
        )
    if not evidence.actor_authorized:
        return _verdict(
            "require_confirmation",
            False,
            "directory_authority_not_verified",
        )
    if evidence.requires_human_confirmation:
        return _verdict(
            "require_confirmation",
            False,
            "typed_human_review_required",
        )
    if evidence.has_unresolved_conflicts:
        return _verdict(
            "reject",
            False,
            "unresolved_task_conflicts",
        )
    if not evidence.lifecycle_active:
        return _verdict(
            "reject",
            False,
            "task_lifecycle_not_active",
        )
    if not evidence.task_confirmed:
        return _verdict(
            "require_confirmation",
            False,
            "task_formation_not_confirmed",
        )
    if not evidence.task_runnable:
        return _verdict(
            "require_confirmation",
            False,
            "task_not_runnable",
        )
    if not (
        evidence.system_planning_requested
        or evidence.explicit_execution_contract
    ):
        return _verdict(
            "require_confirmation",
            False,
            "execution_effect_not_requested",
        )
    # Manual/assisted controls how GM may autonomously form and dispatch a
    # task.  It must not override a verified, explicit user-authored Agent
    # assignment or topology from an authorized actor.
    if evidence.explicit_execution_contract:
        return _verdict(
            "allow_dispatch",
            True,
            "authorized_explicit_execution_contract",
            "silent_dispatch_does_not_require_group_reply",
        )
    if not evidence.task_contract_complete:
        return _verdict(
            "defer_execution",
            False,
            "autonomous_execution_contract_incomplete",
        )
    # A confirmed task meaning is not the same thing as an authorized state
    # transition.  Autonomous execution may only leave the process after the
    # canonical mutation has reached ``commit_update``.  ``require_confirmation``
    # remains a Candidate observation and must not create an AgentTask.  An
    # explicit, directory-verified Agent assignment above is independently
    # authoritative and therefore deliberately bypasses this autonomous-only
    # condition.
    if not evidence.mutation_commit_authorized:
        return _verdict(
            "defer_execution",
            False,
            "task_mutation_not_commit_authorized",
        )
    if evidence.formation_policy != "auto_authorized":
        return _verdict(
            "require_confirmation",
            False,
            "group_policy_requires_confirmation",
        )
    if not (
        evidence.autonomous_safe_execution
    ):
        return _verdict(
            "require_confirmation",
            False,
            "autonomous_safety_not_verified",
        )
    return _verdict(
        "allow_dispatch",
        True,
        "authorized_execution_effect",
        "silent_dispatch_does_not_require_group_reply",
    )


def _verdict(
    action: ExecutionEffectAction,
    effect_allowed: bool,
    *reason_codes: str,
) -> ExecutionEffectVerdict:
    return ExecutionEffectVerdict(
        action=action,
        effect_allowed=effect_allowed,
        response_obligation=False,
        reason_codes=tuple(reason_codes),
    )


__all__ = [
    "ExecutionEffectEvidence",
    "ExecutionEffectVerdict",
    "compile_execution_effect_policy",
]
