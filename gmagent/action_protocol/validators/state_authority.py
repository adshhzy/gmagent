from __future__ import annotations

"""Trusted authority checks for durable lifecycle mutations."""

from ...domain_contracts import ObservedTaskDelta, StateProposal
from ..contracts import ValidationContext, Violation
from ..helpers import actor_member, actor_owns_work, has_decision_authority, work_index


def validate_state_authority(
    proposal: StateProposal,
    context: ValidationContext,
    resolved_work_ref: str | None,
    source_delta: ObservedTaskDelta | None,
) -> tuple[Violation, ...]:
    member = actor_member(context.group_members, context.author)
    authority = has_decision_authority(member)
    if proposal.action == "record_candidate":
        return ()
    if proposal.action == "form_task":
        if context.formation_policy == "manual":
            return (_approval("TASK_FORMATION_REQUIRES_APPROVAL"),)
        work = work_index(context.work_items).get(str(resolved_work_ref or ""))
        trusted_explicit_handoff = bool(
            source_delta is not None
            and source_delta.execution_commitment == "agent_handoff"
            and context.explicit_agent_refs
        )
        if (
            resolved_work_ref is None
            or authority
            or actor_owns_work(member, work)
            or trusted_explicit_handoff
        ):
            return ()
        return (_approval("TASK_FORMATION_REQUIRES_AUTHORITY"),)
    work = work_index(context.work_items).get(str(resolved_work_ref or ""))
    if (
        proposal.action == "update_task"
        and str(resolved_work_ref or "").startswith("candidate:")
    ):
        return ()
    if (
        proposal.action == "update_task"
        and source_delta is not None
        and _is_collaborative_content_update(source_delta)
    ):
        return ()
    if (
        proposal.action in {"block_task", "resolve_blocker"}
        and source_delta is not None
        and source_delta.event_type in {"block", "unblock"}
        and _is_collaborative_content_update(source_delta)
    ):
        # Typed blocker and resolution reports are reversible collaborative
        # state, not protected owner/deadline/cancellation decisions. Keep the
        # dependency evidence instead of discarding it merely because the
        # reporter is not the task owner. Execution remains independently
        # authority-checked, so an unblock report cannot dispatch work.
        return ()
    if authority or actor_owns_work(member, work):
        return ()
    return (_approval("WORK_MUTATION_REQUIRES_AUTHORITY"),)


def _is_collaborative_content_update(delta: ObservedTaskDelta) -> bool:
    protected_fields = {"title", "owner", "deadline", "priority"}
    return bool(delta.field_ops) and all(
        operation.field not in protected_fields
        for operation in delta.field_ops
    )


def _approval(code: str) -> Violation:
    return Violation(
        code=code,
        path="source_delta_indexes.execution_commitment",
        message="该动作缺少可验证的共享状态修改权限。",
    )


__all__ = ["validate_state_authority"]
