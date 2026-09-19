from __future__ import annotations

"""Trusted authority checks for Agent and execution effects."""

from ...domain_contracts import ExecutionProposal, ObservedTaskDelta
from ...domain_contracts.commitment_evidence import (
    has_explicit_agent_handoff,
    has_start_request,
)
from ...group_member_policy import resolve_agent_reference
from ..contracts import ValidationContext, Violation
from ..execution_permissions import (
    can_start_new_own_request,
    trusted_execution_policy,
)
from ..helpers import (
    actor_member,
    actor_owns_work,
    has_decision_authority,
    has_graph_execution_authority,
    resolve_delta_work_ref,
    work_index,
)


def validate_execution_authority(
    proposal: ExecutionProposal,
    context: ValidationContext,
    *,
    source_commitments: tuple[str, ...],
    source_deltas: tuple[ObservedTaskDelta, ...],
    resolved_work_ref: str | None,
    execution_followup: str = "none",
) -> tuple[Violation, ...]:
    member = actor_member(context.group_members, context.author)
    if proposal.action == "request_approval":
        return ()
    if trusted_execution_policy(member) == "denied":
        return (_approval("AGENT_EXECUTION_REQUIRES_AUTHORITY"),)
    authority = has_decision_authority(member)
    graph_authority = has_graph_execution_authority(member)
    source_work = work_index(context.work_items).get(
        str(resolved_work_ref or "")
    )
    actor_controls_source = bool(
        authority
        or actor_owns_work(member, source_work)
    )
    new_request_grant = bool(
        can_start_new_own_request(member)
        and resolved_work_ref is None
        and source_deltas
        and all(
            delta.link_type == "new_intent"
            and resolve_delta_work_ref(delta, context) is None
            for delta in source_deltas
        )
    )
    if proposal.action == "invoke_agent":
        resolved_targets = {
            resolved
            for reference in proposal.target_agent_refs
            if (resolved := resolve_agent_reference(
                context.group_members,
                reference,
            ))
        }
        explicitly_addressed = set(context.explicit_agent_refs)
        if resolved_targets and (
            resolved_targets.issubset(explicitly_addressed)
            or context.reply_eligibility.gm_explicitly_addressed
        ):
            return ()
        return (_approval("AGENT_INVOCATION_REQUIRES_EXPLICIT_ADDRESSEE"),)
    if proposal.action == "stop_execution":
        from ...execution_control import enabled as control_enabled
        lifecycle_stop = bool(
            (execution_followup == "destructive_change"
                or (control_enabled() and execution_followup == "reassign"))
            and _envelope_allows(
                context, resolved_work_ref, execution_followup,
            )
        )
        if authority and (
            "cancellation" in source_commitments or lifecycle_stop
        ):
            return ()
        return (_approval("STOP_REQUIRES_AUTHORITY"),)
    if proposal.action == "decompose_task":
        requested = bool(set(source_commitments).intersection({
            "request_only", "agent_handoff", "approver_confirmation",
        }))
        approved = bool(
            authority
            and requested
            and source_deltas
            and all(has_start_request(delta) for delta in source_deltas)
        )
        explicit_handoff = bool(
            actor_controls_source
            and "agent_handoff" in source_commitments
            and all(has_explicit_agent_handoff(delta) for delta in source_deltas)
        )
        autonomous = bool(
            requested
            and actor_controls_source
            and context.formation_policy == "auto_authorized"
            and source_deltas
            and all(has_start_request(delta) for delta in source_deltas)
        )
        if approved or explicit_handoff or autonomous:
            return ()
        if not requested:
            return (_revision("DECOMPOSITION_REQUEST_NOT_OBSERVED"),)
        return (_approval("DECOMPOSITION_REQUIRES_EXECUTION_AUTHORITY"),)
    if proposal.action == "dispatch_execution_graph":
        resolved_targets = {
            resolved
            for reference in proposal.target_agent_refs
            if (resolved := resolve_agent_reference(
                context.group_members, reference,
            ))
        }
        explicit_handoff = bool(
            "agent_handoff" in source_commitments
            and all(has_explicit_agent_handoff(delta) for delta in source_deltas)
            and actor_controls_source
            and (graph_authority or actor_owns_work(member, source_work))
            and resolved_targets
            and resolved_targets.issubset(set(context.explicit_agent_refs))
        )
        if explicit_handoff or (
            "approver_confirmation" in source_commitments and authority
            and source_deltas
            and all(has_start_request(delta) for delta in source_deltas)
        ):
            return ()
        return (_approval("GRAPH_DISPATCH_REQUIRES_APPROVAL"),)
    if proposal.action != "dispatch_agent":
        return ()
    explicitly_addressed = set(context.explicit_agent_refs)
    resolved_target_list = [
        resolved
        for reference in proposal.target_agent_refs
        if (resolved := resolve_agent_reference(
            context.group_members,
            reference,
        ))
    ]
    if len(resolved_target_list) != len(proposal.target_agent_refs):
        return ()
    resolved_targets = set(resolved_target_list)
    safe_self_directed = bool(
        (actor_controls_source or new_request_grant)
        and (
            proposal.effect_level == "internal_reversible"
            or (
                actor_controls_source
                and proposal.effect_level == "external_reversible"
                and source_deltas
                and all(
                    delta.task_kind == "calendar_change"
                    for delta in source_deltas
                )
            )
        )
    )
    explicit_handoff = bool(
        "agent_handoff" in source_commitments
        and all(has_explicit_agent_handoff(delta) for delta in source_deltas)
        and resolved_targets
        and resolved_targets.issubset(explicitly_addressed)
        and (actor_controls_source or (
            new_request_grant and proposal.effect_level == "internal_reversible"
        ))
    )
    approved = bool(
        "approver_confirmation" in source_commitments
        and authority
        and source_deltas
        and all(has_start_request(delta) for delta in source_deltas)
        and resolved_targets
        and resolved_targets.issubset(explicitly_addressed)
    )
    authorized_retry = bool(
        execution_followup == "retry"
        and authority
        and _envelope_allows(context, resolved_work_ref, "retry")
        and source_deltas
        and all(has_start_request(delta) for delta in source_deltas)
    )
    autonomous = bool(
        set(source_commitments).intersection({
            "request_only", "agent_handoff", "approver_confirmation",
        })
        and context.formation_policy == "auto_authorized"
        # A member may ask GM to perform a low-risk, reversible operation for
        # trusted work they own, or a new request explicitly covered by the
        # trusted own_requests grant. Model-classified new work alone grants
        # no ownership. Other effects retain their existing approval checks.
        and (authority or safe_self_directed)
        and source_deltas
        and all(has_start_request(delta) for delta in source_deltas)
    )
    if explicit_handoff or approved or autonomous or authorized_retry:
        return ()
    return (_approval("AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY"),)


def _envelope_allows(
    context: ValidationContext,
    work_ref: str | None,
    operation: str,
) -> bool:
    if not work_ref:
        return False
    return any(
        work_ref in set(envelope.get("source_work_refs") or ())
        and operation in set(envelope.get("available_operations") or ())
        for envelope in context.execution_envelopes
    )


def _approval(code: str) -> Violation:
    return Violation(
        code=code,
        path="source_delta_indexes.execution_commitment",
        message="该动作缺少可验证的执行权限。",
    )


def _revision(code: str) -> Violation:
    return Violation(
        code=code,
        path="source_delta_indexes.execution_commitment",
        message="动作提案与已观察到的用户承诺不一致，需要重新规划。",
    )


__all__ = ["validate_execution_authority"]
