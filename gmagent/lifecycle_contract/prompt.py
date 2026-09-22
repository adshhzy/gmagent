"""Narrow lifecycle action guidance; no answer or acknowledgement is synthesized."""
from .facts import lifecycle_action_scope


# These are versioned prompt-source fragments, not message/output rewrite rules.
# Outside the exact lifecycle scope the original prompt bytes are untouched.
_LEGACY_FRAGMENTS = (
    (
        "另一个 Delta 已覆盖。若某个 Delta 已有精确 active execution，只更新该执行信封，仍继续判断同句其余 Delta。",
        "另一个 Delta 已覆盖。若某个 Delta 已有精确 active execution，按 lifecycle_contract 判断原执行是否可更新，仍继续判断同句其余 Delta。",
    ),
    (
        "不要重复派发；当前只是补充范围、状态或交付边界时更新工作状态即可，现有 AgentTask 会接收更新。",
        "不要重复派发；当前只是补充范围、状态或交付边界时，GM工作状态更新不等于现有Agent已接收更新；以 lifecycle_contract 为准。",
    ),
    (
        "trusted_action_facts.active_execution_work_refs 是未完成 AgentTask 的精确 work lineage。当前 Delta 引用其中同一 work 时，状态、范围、\n"
        "交付物或格式 update 由状态投影器刷新既有执行信封：work_readiness=executing、participation=silent/no_added_value、interaction=null、\n"
        "execution=[]。这是“显式开始请求应执行”的优先例外；不得再次 suggest_agent_task、派发、停止执行或用群消息复述“将同步给现有 Agent”。",
        "trusted_action_facts.active_execution_work_refs 是未完成 AgentTask 的精确 work lineage。当前 Delta 引用其中同一 work 时，\n"
        "保持 work_readiness=executing，避免再次建议、派发或停止原执行；是否向用户回应以及更新能否送达执行器由 lifecycle_contract 约束。",
    ),
    (
        "- compatible_update：若 envelope 允许刷新，状态投影器会更新原执行；通常静默，不新建执行。",
        "- compatible_update：不新建重复执行；按 lifecycle_contract 的实际更新能力和用户当前需求决定是否回复。",
    ),
    (
        "若因 DUPLICATE_ACTIVE_EXECUTION 被拒绝，保留合法状态更新并删除重复执行；除非用户明确询问状态，否则保持静默。",
        "若因 DUPLICATE_ACTIVE_EXECUTION 被拒绝，保留合法状态更新并删除重复执行；按 lifecycle_contract 决定用户是否需要真实的接收说明。",
    ),
)


ACTION_INSTRUCTIONS = """
## I1.2 既有执行的交互与证据合同（仅限 lifecycle_contract.source_work_refs）

本段只适用于已精确关联的既有 Agent 执行，不扩大普通协作的介入范围。你仍是唯一动作决策者，
可以选择静默或已有 interaction；系统不会替你补回复。判断用户当前是否需要知道请求已被接住，
不要仅因 delivery_coverage=fully_covered、已有Agent承接、或任务已在队列，就机械静默。
对用户明确向助手补充/修改交付要求、请求重试，可用简短 direct_answer 说明接收情况和实际下一步；
不需要反复播报内部字段更新，也不要把真人之间的补充背景变成助手承诺。不要为回复再创建重复执行。

可信 lifecycle_contract 是调用前事实，不是本轮操作成功的收据：
- snapshot_refresh_after_validated_commit：原信封尚可在通过校验并提交后更新，不需重新派发。
  对用户所要求的修改，可确认要求将记入原任务；不能声称Agent已经生成修改后的结果。
- no_executor_update_acknowledgement / recorded_not_applied：GM记录修改不等于运行中的Agent已收到。
  当前无热更新通道，不得说“已同步给Agent”“执行信封会自动刷新”“Agent会照新要求继续”。
  可以如实说明要求已收到/将记录，但尚未应用到正在执行的任务；是否需要后续处理由你判断。
- retry：若决定并获准创建新的重试尝试，可以同时简短说明重新排队/待执行；旧失败事实保留，
  不得把发起重试说成重试已成功或问题已解决。缺权限时不冒充已派发。
- result_query：只能据同一 envelope 的 result_evidence/result 报告已有结论和产物链接。
  work_items.acceptance_criteria 是验收要求，绝不是“验收已通过/全部覆盖/已完成验证”的证据；
  status=completed 也仅代表执行完成。没有明确结果证据就说明未确认，不能把要求改述成事实。

此合同不强制每轮公开回复；
静默与回复都必须是你的完整决策。不得修改观察、猜测执行状态或捏造完成回执来使输出看似完整。
""".strip()


def lifecycle_instructions(base, observation, payload):
    from . import selected_version
    if selected_version() in {'i16', 'i17'}:
        from .narrow import instructions
        return instructions(base, observation, payload)
    if selected_version() == "i14":
        from ..intent_v65.collaboration_contract_i14 import instructions as collaboration_instructions
        from ..intent_v65.action_start_policy import instructions as start_instructions
        from ..intent_v65.context_answer_contract import instructions as answer_instructions
        from .prompt_v14 import instructions
        base = answer_instructions(base, observation, payload)
        from .receipt_contract import instructions as receipt_instructions
        result = instructions(collaboration_instructions(start_instructions(base), observation), observation, payload)
        from ..execution_control.prompt import instructions as control_instructions
        return control_instructions(receipt_instructions(result, observation, payload), observation)
    if selected_version() == "i13":
        from .prompt_v13 import instructions
        return instructions(base, observation, payload)
    if lifecycle_action_scope(observation, payload) is None:
        return base
    for old, new in _LEGACY_FRAGMENTS:
        base = base.replace(old, new)
    return base + "\n\n" + ACTION_INSTRUCTIONS


__all__ = ["ACTION_INSTRUCTIONS", "lifecycle_instructions"]
