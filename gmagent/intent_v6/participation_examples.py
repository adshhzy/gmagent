from __future__ import annotations

"""Retrieve compact participation contrasts from typed semantic facts.

The selector intentionally does not inspect natural-language keywords.  The
semantic model owns language understanding; this module only chooses a small
calibration example for the already typed MessageAct/TaskDelta category.
"""

from typing import Any

from .contracts import UnifiedMessageObservationV6


_EXAMPLES: dict[str, dict[str, str]] = {
    "realtime_query": {
        "case": "实时信息查询",
        "choose": "有精确查询 Agent 时 invoke_agent；否则说明能力边界或等待信息。",
        "avoid": "不得用模型记忆 direct_answer，也不得编造内部或实时事实。",
    },
    "context_control": {
        "case": "上下文切换",
        "choose": "仅记录引用并静默，等明确问题、输出要求或执行指令。",
        "avoid": "不要把“回到前文/继续用这些条件”误当成要求立即回答。",
    },
    "authorized_execution": {
        "case": "授权执行与许可",
        "choose": "proceed_now 且无人覆盖最终交付时派发；复杂工作可拆解。",
        "avoid": "permission_only 不可派发；但边界成熟、无人承接且 Agent 精确匹配时仍可首次建议。",
    },
    "blocker": {
        "case": "阻塞协作",
        "choose": "阻塞的负责角色无人回应时最小协调；已有该阻塞的明确 resolver 承诺解除时等待。",
        "avoid": "不要把整体任务 owner、监控者或报告阻塞的人误判为已承诺解决该阻塞。",
    },
    "answerable_question": {
        "case": "问题答复",
        "choose": "公开通用且可可靠回答的问题直接答；精确 Agent 请求交给 Agent。",
        "avoid": "需要具名人类输入、内部事实或当前状态时不要抢答。",
    },
    "mature_handoff": {
        "case": "成熟工作交接",
        "choose": "边界成熟、无人承接且能力精确匹配时首次建议，即使只是许可而非开工；明确开工才派发。",
        "avoid": "仍在补范围、口径或验收时不要因字段暂时齐全而抢跑。",
    },
}


def select_participation_examples(
    observation: UnifiedMessageObservationV6,
    *,
    limit: int = 2,
) -> list[dict[str, str]]:
    """Return at most ``limit`` stable contrasts for this semantic category."""

    kinds = {item.semantic_kind for item in observation.message_acts}
    act_types = {item.act_type for item in observation.message_acts}
    deltas = observation.task_deltas
    categories: list[str] = []

    if "realtime_query" in kinds:
        categories.append("realtime_query")
    if "one_shot_action" in kinds and "refine" in act_types:
        categories.append("context_control")
    if any(delta.execution_directive != "none" for delta in deltas):
        categories.append("authorized_execution")
    if any(
        delta.event_type == "block"
        or any(op.field in {"dependency", "risk"} for op in delta.field_ops)
        for delta in deltas
    ):
        categories.append("blocker")
    if "question" in act_types and "realtime_query" not in kinds:
        categories.append("answerable_question")
    if any(
        delta.formation_signal in {"task_proposed", "task_confirmed"}
        for delta in deltas
    ):
        categories.append("mature_handoff")

    return [_EXAMPLES[name] for name in dict.fromkeys(categories)][:limit]


__all__ = ["select_participation_examples"]
