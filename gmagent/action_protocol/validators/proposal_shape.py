from __future__ import annotations

"""Semantic proposal-shape checks.

The wire contract deliberately accepts structurally valid combinations even
when their fields contradict the selected action.  Keeping these checks in the
protocol compiler turns a local LLM mistake into a bounded NEEDS_REVISION
verdict instead of failing parsing and discarding the complete proposal set.
"""

from ...domain_contracts import ExecutionProposal, InteractionProposal
from ..contracts import Violation


def validate_interaction_shape(
    proposal: InteractionProposal | None,
) -> tuple[Violation, ...]:
    if proposal is None:
        return ()
    violations: list[Violation] = []
    if proposal.target_scope == "agent_only":
        violations.append(_violation(
            "VISIBLE_INTERACTION_TARGET_REQUIRED",
            "proposals.interaction.target_scope",
            "可见交互只能发往群或私聊，不能以 agent_only 为收件范围。",
        ))
    if not str(proposal.message_draft or "").strip():
        violations.append(_violation(
            "INTERACTION_MESSAGE_REQUIRED",
            "proposals.interaction.message_draft",
            "可见交互必须包含待发送消息。",
        ))
    if proposal.action == "suggest_agent_task" and not proposal.target_agent_refs:
        violations.append(_violation(
            "AGENT_SUGGESTION_TARGET_REQUIRED",
            "proposals.interaction.target_agent_refs",
            "Agent 建议必须包含目录中的目标 Agent。",
        ))
    if proposal.action in {
        "suggest_agent_task", "propose_execution_plan",
        "request_authorization",
    } and not proposal.source_delta_indexes:
        violations.append(_violation(
            "INTERACTION_WORK_REQUIRED",
            "proposals.interaction.source_delta_indexes",
            "工作协作动作必须引用本消息中已观察到的持久工作。",
        ))
    if proposal.action not in {
        "suggest_agent_task", "propose_execution_plan",
    } and proposal.target_agent_refs:
        violations.append(_violation(
            "INTERACTION_AGENT_TARGET_NOT_ALLOWED",
            "proposals.interaction.target_agent_refs",
            "只有 Agent 建议可以携带目标 Agent。",
        ))
    return tuple(violations)


def validate_execution_shape(
    proposal: ExecutionProposal,
) -> tuple[Violation, ...]:
    violations: list[Violation] = []
    if proposal.action in {"invoke_agent", "dispatch_agent"} and not (
        proposal.target_agent_refs
    ):
        violations.append(_violation(
            "EXECUTION_TARGET_AGENT_REQUIRED",
            "target_agent_refs",
            "Agent 调用或派发必须包含目录中的目标 Agent。",
        ))
    if proposal.action == "invoke_agent":
        if proposal.source_delta_indexes:
            violations.append(_violation(
                "ONE_SHOT_SOURCE_DELTA_NOT_ALLOWED",
                "source_delta_indexes",
                "一次性只读 Agent 调用不能引用持久任务变化。",
            ))
        if proposal.effect_level != "read_only":
            violations.append(_violation(
                "ONE_SHOT_READ_ONLY_REQUIRED",
                "effect_level",
                "一次性 Agent 调用只能产生只读结果。",
            ))
        if not str(proposal.instruction or "").strip():
            violations.append(_violation(
                "ONE_SHOT_INSTRUCTION_REQUIRED",
                "instruction",
                "一次性 Agent 调用必须包含完整指令。",
            ))
    else:
        if not proposal.source_delta_indexes:
            violations.append(_violation(
                "EXECUTION_SOURCE_REQUIRED",
                "source_delta_indexes",
                "持久执行动作必须引用本消息中的任务变化。",
            ))
        if proposal.instruction is not None:
            violations.append(_violation(
                "DURABLE_EXECUTION_INSTRUCTION_NOT_ALLOWED",
                "instruction",
                "持久执行应从任务变化读取目标，不能携带一次性调用指令。",
            ))
    return tuple(violations)


def _violation(code: str, path: str, message: str) -> Violation:
    return Violation(code=code, path=path, message=message)


__all__ = ["validate_execution_shape", "validate_interaction_shape"]
