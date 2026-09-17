"""Opt-in fact and instruction contract; never chooses or rewrites an action."""
from ..lifecycle_contract import selected_version


# Exact, versioned instruction fragments, not natural-language message rules.
_FRAGMENTS = (
    (
        "人类正在执行并不自动消除跨角色 blocker：若当前消息明确报告一个尚无人接手、必须由另一角色解除的依赖，且它阻断既有工作，应\n"
        "notify_coordination/risk_reminder；报告 blocker 的执行者不是 resolver，某角色只是出现在群目录里也不是承接。只有具体解决者已经回复确认\n"
        "自己处理，或提报人已明确点名且对方承接，才继续静默。解除后不要重复提醒。",
        "人类正在执行并不自动消除跨角色 blocker，但阻塞存在也不等于 GM 此刻必须再次介入。区分产出执行、解除依赖和正在协调收口：\n"
        "人类已针对同一阻塞追问缺项、补交材料或安排解决步骤，可以是 human_closing/in_progress，不要求其同时承诺最终执行。\n"
        "结合当前消息与同工作历史判断新增价值：无人处理的具体阻塞、未被覆盖的新风险可协调/提醒；既有协调正在推进且无新问题时可以静默。\n"
        "整体 owner、目录中有某角色或曾提醒过，都不自动证明这次阻塞已经解决；解除后不要重复提醒。",
    ),
    (
        "- 当前消息报告阻断既有工作的跨角色依赖，且没有具体 resolver 承接；应做一次协调/风险提醒。群目录中“有这个角色”不等于已承接。\n"
        "  collaboration_context.coverage_facts.current_message_only_reports_uncovered_block=true 且\n"
        "  current_block_has_committed_resolver=false 是这一例外的结构化证据；“只是报告状态”不能把它降为 no_added_value。\n"
        "  一个已命名且正在阻断的依赖不是 insufficient：insufficient 只用于连目标或有用下一步都无法界定的情况。上述两个 typed flag 成立时，\n"
        "  该 Delta 应为 blocked+actionable，并由一次 notify_coordination/risk_reminder 覆盖。",
        "- 跨角色依赖阻断既有工作且当前无人处理，或出现尚未覆盖的新风险时，可以做一次协调/风险提醒。\n"
        "  collaboration_context.coverage_facts.block_delta_indexes 只定位 Observer 标为 block 的 Delta；不是无人承接或必须公开介入的证明。\n"
        "  work_milestones 保留原执行承诺；没有 proposer_commitment 不证明无人正在协调。结合具体人类对话、同工作近期动作判断覆盖和新增价值。\n"
        "  blocked 与 human_closing 可以并存；若你判断仍有未覆盖协作价值则用 actionable 和对应动作，否则可按真实理由静默或等待。",
    ),
    (
        "- action_uncovered_block_requires_actionable_collaboration：当前 block 没有 proposer_commitment/agent_handoff，报告者不是 resolver；保持\n"
        "  blocked，把 collaboration_state 改为 actionable，并用 notify_coordination+coordinate_blocker 或 risk_reminder+warn_risk 覆盖该 Delta；\n",
        "",
    ),
)


def _applies(observation) -> bool:
    return selected_version() == "i14" and any(
        delta.event_type == "block" for delta in observation.task_deltas
    )


def instructions(base: str, observation) -> str:
    if not _applies(observation):
        return base
    for old, new in _FRAGMENTS:
        base = base.replace(old, new)
    return base


def coverage_facts(observation, legacy_facts):
    """Index typed block events without inferring resolver absence or urgency."""
    if not _applies(observation):
        return legacy_facts
    return {
        "linked_execution_owner_present": legacy_facts["linked_execution_owner_present"],
        "block_delta_indexes": [
            index for index, delta in enumerate(observation.task_deltas)
            if delta.event_type == "block"
        ],
    }


__all__ = ["instructions", "coverage_facts"]
