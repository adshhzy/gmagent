from __future__ import annotations

"""Cross-field invariants between TaskDelta and its state proposal."""

from ...domain_contracts import (
    ObservedTaskDelta,
    StateProposal,
    UnifiedMessageObservation,
)
from ..contracts import ValidationContext, Violation
from ..helpers import effective_task_from_delta


def validate_state_consistency(
    proposal: StateProposal,
    observation: UnifiedMessageObservation,
    context: ValidationContext,
    *,
    resolved_work_ref: str | None = None,
) -> tuple[Violation, ...]:
    deltas = observation.task_deltas
    violations: list[Violation] = []
    for index in proposal.source_delta_indexes:
        if not 0 <= index < len(deltas):
            continue
        delta = deltas[index]
        if proposal.action == "record_candidate":
            if delta.link_type != "new_intent" or resolved_work_ref is not None:
                violations.append(_violation(
                    "CANDIDATE_REQUIRES_NEW_INTENT",
                    index,
                    "record_candidate 只能承接一个新的工作意图。",
                ))
        elif proposal.action == "form_task":
            if (
                resolved_work_ref is not None
                and not resolved_work_ref.startswith("candidate:")
            ):
                violations.append(_violation(
                    "TASK_FORMATION_REQUIRES_NEW_OR_CANDIDATE",
                    index,
                    "form_task 只能形成新任务或提升已有 Candidate。",
                ))
            if delta.formation_signal != "task_confirmed":
                violations.append(_violation(
                    "TASK_FORMATION_SIGNAL_NOT_CONFIRMED",
                    index,
                    "form_task 要求对应 TaskDelta 已明确达到 task_confirmed。",
                ))
            # Formal task registration and execution readiness are deliberately
            # separate gates.  A confirmed task may still need parameters or
            # an executor; those omissions must block execution proposals, not
            # make the durable task disappear from the work ledger.
            effective = effective_task_from_delta(delta, context)
            if not str(effective.get("title") or "").strip():
                violations.append(_violation(
                    "TASK_FORMATION_IDENTITY_REQUIRED",
                    index,
                    "正式任务至少需要一个可追踪的标题；执行参数由 readiness 独立校验。",
                ))
        if proposal.action == "cancel_task" and delta.event_type != "cancel":
            violations.append(_violation(
                "CANCEL_ACTION_REQUIRES_CANCEL_EVENT",
                index,
                "cancel_task 必须由明确的 cancel TaskDelta 支持。",
            ))
        if proposal.action == "block_task" and delta.event_type != "block":
            violations.append(_violation(
                "BLOCK_ACTION_REQUIRES_BLOCK_EVENT",
                index,
                "block_task 必须由明确的 block TaskDelta 支持。",
            ))
        if proposal.action == "resolve_blocker" and delta.event_type != "unblock":
            violations.append(_violation(
                "RESOLVE_BLOCKER_REQUIRES_UNBLOCK_EVENT",
                index,
                "resolve_blocker 必须由明确的 unblock TaskDelta 支持。",
            ))
        required_action = {
            "cancel": "cancel_task",
            "block": "block_task",
            "unblock": "resolve_blocker",
        }.get(delta.event_type)
        if required_action and proposal.action != required_action:
            violations.append(Violation(
                code="LIFECYCLE_EVENT_ACTION_MISMATCH",
                path="action",
                message="TaskDelta 生命周期事件必须使用对应的显式状态动作。",
                details={
                    "delta_index": index,
                    "event_type": delta.event_type,
                    "required_action": required_action,
                    "proposed_action": proposal.action,
                },
            ))
        if proposal.action == "complete_task" and not any(
            act.semantic_kind == "task_update"
            and act.act_type in {"inform", "confirm", "answer"}
            for act in observation.message_acts
        ):
            violations.append(_violation(
                "COMPLETE_ACTION_REQUIRES_COMPLETION_OBSERVATION",
                index,
                "complete_task 必须有明确的任务完成 MessageAct 支持。",
            ))
    return tuple(violations)


def _violation(code: str, delta_index: int, message: str) -> Violation:
    return Violation(
        code=code,
        path="source_delta_indexes",
        message=message,
        details={"delta_index": delta_index},
    )


__all__ = ["validate_state_consistency"]
