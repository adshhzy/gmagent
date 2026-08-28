from __future__ import annotations

from ...domain_contracts import ExecutionProposal, ObservedTaskDelta
from ...domain_contracts.commitment_evidence import (
    commitment_evidence,
    has_no_wait_request,
    has_start_request,
)
from ...task_readiness import score_task_readiness
from ..contracts import ValidationContext, Violation
from ..helpers import effective_task_from_delta


def validate_readiness(
    proposal: ExecutionProposal,
    deltas: list[ObservedTaskDelta],
    context: ValidationContext,
    *,
    execution_followup: str = "none",
    resolved_work_ref: str | None = None,
) -> tuple[Violation, ...]:
    if proposal.action in {"invoke_agent", "request_approval", "stop_execution"}:
        return ()
    if (
        proposal.action == "dispatch_agent"
        and execution_followup == "retry"
        and _envelope_allows(context, resolved_work_ref, "retry")
    ):
        # A retry resumes an exact, previously accepted execution contract.
        # Its immutable failed envelope is stronger readiness evidence than
        # re-scoring the old task as if it were a brand-new request.  Identity,
        # authority, capability and risk remain independently validated.
        return ()
    source = [
        deltas[index]
        for index in proposal.source_delta_indexes
        if 0 <= index < len(deltas)
    ]
    if not source:
        return (Violation(
            code="EXECUTION_SOURCE_REQUIRED",
            path="source_delta_indexes",
            message="执行提案必须引用本消息中的任务变化或一个已有工作。",
        ),)
    failures: list[dict[str, object]] = []
    for index in proposal.source_delta_indexes:
        if not 0 <= index < len(deltas):
            # Identity validation owns referential integrity and emits the
            # auditable SOURCE_DELTA_INDEX_OUT_OF_RANGE verdict.  Readiness
            # must remain total for a proposal that mixes valid and invalid
            # references instead of turning a model error into a pipeline
            # exception.
            continue
        delta = deltas[index]
        calendar_execution = bool(
            proposal.action == "dispatch_agent"
            and delta.task_kind == "calendar_change"
            and "actual_reschedule_request" in commitment_evidence(delta)
            and proposal.target_agent_refs
        )
        task = effective_task_from_delta(delta, context)
        if calendar_execution:
            # Calendar execution and durable task formation are independent:
            # a typed reversible reschedule may execute while its work record
            # remains a Candidate.
            pass
        elif (
            has_no_wait_request(delta)
            and str(task.get("status") or "").casefold() == "blocked"
        ):
            # The trusted semantic observation says the authorized actor
            # explicitly chose to proceed without this wait.  Keep the
            # dependency recorded in state; only evaluate whether the
            # remaining work description is executable now.
            task["status"] = "active"
        elif (
            proposal.action == "dispatch_agent"
            and has_start_request(delta)
            and str(task.get("status") or "").casefold() == "blocked"
            and task.get("dependencies")
        ):
            # A durable Agent envelope may be created before a typed
            # dependency is satisfied.  The runtime projects it into
            # waiting_dependency and the dispatcher cannot consume it until
            # an unblock revision makes it ready.  This does not waive or
            # reinterpret the dependency.
            task["status"] = "active"
        if proposal.target_agent_refs and not task.get("owner"):
            task["execution_owner"] = proposal.target_agent_refs[0]
        if calendar_execution:
            ready = bool(str(task.get("title") or "").strip())
            missing = [] if ready else ["title"]
        elif proposal.action == "decompose_task":
            # Decomposition needs a bounded objective, not every leaf-level
            # execution parameter. The decomposer supplies the detailed graph.
            ready = bool(
                str(task.get("title") or "").strip()
                and (
                    str(task.get("objective") or "").strip()
                    or str(task.get("deliverable") or "").strip()
                    or task.get("scope")
                )
            )
            missing = [] if ready else ["objective_or_deliverable"]
        elif (
            proposal.action == "dispatch_execution_graph"
            and delta.execution_commitment == "agent_handoff"
        ):
            # The user already supplied and authorized the executable graph.
            # Graph shape is validated independently; a missing management
            # deadline must not invalidate explicit Agent assignments.
            ready = bool(
                str(task.get("title") or "").strip()
                and delta.user_execution_plan is not None
            )
            missing = [] if ready else ["title", "user_execution_plan"]
        elif (
            proposal.action == "dispatch_agent"
            and delta.execution_commitment == "agent_handoff"
        ):
            ready = bool(
                str(task.get("title") or "").strip()
                and proposal.target_agent_refs
            )
            missing = [] if ready else ["title", "target_agent"]
        else:
            # Readiness answers only whether the accepted work description is
            # executable.  It must not reinterpret request/confirmation timing;
            # the action model chooses the effect and the authority validator
            # independently checks whether the actor may cause it.
            scored = score_task_readiness(task, list(context.group_members))
            ready = bool(scored.get("is_runnable"))
            missing = list(scored.get("missing_fields") or [])
        boundary_missing = _autonomous_boundary_missing(
            proposal, delta, task, context,
        )
        if boundary_missing:
            ready = False
            missing = list(dict.fromkeys([*missing, *boundary_missing]))
        if not ready:
            failures.append({"delta_index": index, "missing_fields": missing})
    if not failures:
        return ()
    boundary_fields = {"execution_boundary", "explicit_execution_boundary"}
    return (Violation(
        code="AUTONOMOUS_EXECUTION_BOUNDARY_INCOMPLETE"
        if all(
            bool(item.get("missing_fields"))
            and set(item.get("missing_fields") or []).issubset(boundary_fields)
            for item in failures
        ) else "EXECUTION_NOT_READY",
        path="source_delta_indexes",
        message="动作提案引用的任务尚不满足对应执行合同。",
        details={"items": failures},
    ),)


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


def _autonomous_boundary_missing(
    proposal: ExecutionProposal,
    delta: ObservedTaskDelta,
    task: dict,
    context: ValidationContext,
) -> list[str]:
    """Return typed boundary gaps for unsolicited autonomous dispatch.

    This contract never interprets message text.  It prevents an action model
    from starting durable work at the first partial scope update, while
    preserving explicit Agent handoffs and low-risk calendar operations.
    """

    if (
        proposal.action != "dispatch_agent"
        or context.formation_policy != "auto_authorized"
        or delta.execution_commitment == "agent_handoff"
        or context.explicit_agent_refs
        or delta.task_kind == "calendar_change"
    ):
        return []
    missing: list[str] = []
    if delta.task_kind == "access_operation" and not (
        task.get("constraints") or task.get("risks")
    ):
        missing.append("execution_boundary")
    elif delta.task_kind == "incident_response" and not (
        task.get("scope") or task.get("constraints")
        or task.get("acceptance_criteria")
    ):
        missing.append("execution_boundary")
    return missing


__all__ = ["validate_readiness"]
