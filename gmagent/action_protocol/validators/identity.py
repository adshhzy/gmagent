from __future__ import annotations

from ...group_member_policy import resolve_agent_reference
from ...domain_contracts import (
    ExecutionProposal,
    InteractionProposal,
    ObservedTaskDelta,
    StateProposal,
)
from ..contracts import ValidationContext, Violation
from ..helpers import resolve_delta_work_ref, work_index


def validate_state_identity(
    proposal: StateProposal,
    context: ValidationContext,
    deltas: list[ObservedTaskDelta],
    context_links: list[object],
) -> tuple[tuple[Violation, ...], str | None]:
    if proposal.action == "record_candidate":
        return (), None
    if proposal.action == "form_task":
        source = [
            deltas[index]
            for index in proposal.source_delta_indexes
            if 0 <= index < len(deltas)
        ]
        resolved = (
            resolve_delta_work_ref(source[0], context, context_links)
            if len(source) == 1
            else None
        )
        index = work_index(context.work_items)
        missing = [
            delta.link_id
            for source_index in proposal.source_delta_indexes
            if 0 <= source_index < len(deltas)
            for delta in (deltas[source_index],)
            if delta.link_type == "candidate"
            and f"candidate:{delta.link_id}" not in index
        ]
        if missing:
            return (Violation(
                code="CANDIDATE_REFERENCE_NOT_FOUND",
                path="source_delta_indexes",
                message="Candidate 提升必须引用上下文中的精确 Candidate。",
                details={"candidate_ids": missing},
            ),), None
        return (), resolved
    source = [
        deltas[index]
        for index in proposal.source_delta_indexes
        if 0 <= index < len(deltas)
    ]
    if len(source) != 1:
        return (Violation(
            code="STATE_DELTA_REQUIRED",
            path="source_delta_indexes",
            message="状态动作必须且只能由一个 TaskDelta 提供工作身份。",
        ),), None
    delta = source[0]
    requested = (
        f"{delta.link_type}:{delta.link_id}"
        if delta.link_type != "new_intent"
        else f"new_intent:{delta.intent_key}"
    )
    resolved = resolve_delta_work_ref(delta, context, context_links)
    if resolved:
        return (), resolved
    return (Violation(
        code="WORK_REFERENCE_NOT_FOUND",
        path="source_delta_indexes",
        message="状态动作必须引用上下文中的精确工作标识。",
        details={"requested": requested},
    ),), None


def validate_execution_identity(
    proposal: ExecutionProposal,
    context: ValidationContext,
    deltas: list[ObservedTaskDelta],
    context_links: list[object],
) -> tuple[tuple[Violation, ...], tuple[str, ...], str | None]:
    violations: list[Violation] = []
    resolved_agents: list[str] = []
    for index, reference in enumerate(proposal.target_agent_refs):
        resolved = resolve_agent_reference(context.group_members, reference)
        if resolved is None:
            violations.append(Violation(
                code="TARGET_AGENT_NOT_FOUND",
                path=f"target_agent_refs[{index}]",
                message="执行目标必须是当前群目录中的唯一 Agent。",
                details={"requested": reference},
            ))
        else:
            resolved_agents.append(resolved)
    resolved_refs: list[str] = []
    for source_index in proposal.source_delta_indexes:
        if not 0 <= source_index < len(deltas):
            violations.append(Violation(
                code="SOURCE_DELTA_INDEX_OUT_OF_RANGE",
                path=f"source_delta_indexes[{source_index}]",
                message="执行动作只能引用当前观察中存在的 TaskDelta。",
                details={"delta_count": len(deltas)},
            ))
            continue
        delta = deltas[source_index]
        resolved = resolve_delta_work_ref(delta, context, context_links)
        if resolved:
            resolved_refs.append(resolved)
            continue
        if delta.link_type == "new_intent":
            continue
        requested = f"{delta.link_type}:{delta.link_id}"
        violations.append(Violation(
            code="WORK_REFERENCE_NOT_FOUND",
            path=f"source_delta_indexes[{source_index}]",
            message="执行动作引用了不存在或不在上下文中的工作。",
            details={"requested": requested},
        ))
    resolved_work = resolved_refs[0] if len(resolved_refs) == 1 else None
    return tuple(violations), tuple(resolved_agents), resolved_work


def validate_interaction_identity(
    proposal: InteractionProposal | None,
    context: ValidationContext,
    delta_count: int,
) -> tuple[tuple[Violation, ...], tuple[str, ...]]:
    """Resolve typed Agent suggestions against the closed group directory."""

    if proposal is None:
        return (), ()
    violations: list[Violation] = []
    for source_index in proposal.source_delta_indexes:
        if not 0 <= source_index < delta_count:
            violations.append(Violation(
                code="SOURCE_DELTA_INDEX_OUT_OF_RANGE",
                path=(
                    "proposals.interaction.source_delta_indexes"
                    f"[{source_index}]"
                ),
                message="交互动作只能引用当前观察中存在的 TaskDelta。",
                details={"delta_count": delta_count},
            ))
    if proposal.action not in {"suggest_agent_task", "propose_execution_plan"}:
        return tuple(violations), ()
    resolved_agents: list[str] = []
    for index, reference in enumerate(proposal.target_agent_refs):
        resolved = resolve_agent_reference(context.group_members, reference)
        if resolved is None:
            violations.append(Violation(
                code="INTERACTION_AGENT_NOT_FOUND",
                path=f"target_agent_refs[{index}]",
                message="交互中引用的 Agent 必须来自当前群目录。",
                details={"requested": reference},
            ))
        else:
            resolved_agents.append(resolved)
    return tuple(violations), tuple(resolved_agents)


__all__ = [
    "validate_execution_identity",
    "validate_interaction_identity",
    "validate_state_identity",
]
