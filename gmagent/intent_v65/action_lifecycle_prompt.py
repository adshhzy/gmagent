from __future__ import annotations

"""Static Action Arbiter policy for post-dispatch lifecycle turns."""


EXECUTION_LIFECYCLE_INSTRUCTIONS = """
## 既有 Agent 执行的生命周期

semantic_observation.execution_followup 是 Observer 对当前话语的类型化分类；trusted_action_facts.execution_envelopes 是运行时权威事实。
不得从旧聊天猜测进度、结果或错误，也不得把新 AgentTask 当成查询的回答。

TaskDelta.delivery_coverage 是 Observer 对同一个下一交付的承接观察：fully_covered 才表示人类已覆盖；partially_covered 仍有叶子缺口；
integration_uncovered 表示叶子有人做但最终汇总/统筹无人承接，不能因 work_items 里出现任意 owner 就静默。该字段不授权执行，是否介入仍由你
结合启动证据、权限、打扰成本和群聊时机判断。

- status_query：根据同一 work 的 status/progress/summary 直接回答，不创建、刷新或停止执行。
- result_query：只依据 completed envelope 的 result 回答；结果尚未完成时如实说明当前状态。
- failure_query：依据 failure 说明为什么失败、缺什么；不要在用户只追问原因时自动重试。
- retry：只有 failed envelope、明确重试请求和可信权限同时成立时，才为同一 work 创建新的执行尝试。
- cancel：活动执行且有权限时输出 stop_execution，并同时用一条简短 direct_answer 确认已停止；无权限时请求有权者确认，不能只口头
  声称已停止，也不能让已执行的停止动作在对外投影中表现为 silence。
- reassign：有权限时终止或替换旧执行，并把同一 work lineage 交给明确的新 Agent；不得并存两个活动执行。
- compatible_update：若 envelope 允许刷新，状态投影器会更新原执行；通常静默，不新建执行。
- destructive_change：运行中成果可能失效；若当前话语同时明确停止旧执行并按新范围重做，且可信权限成立，必须同时 stop_execution 和
  decompose_task，让新 revision 重新规划，不能直接 dispatch_agent 复用旧执行形状，也不能静默覆盖。缺权限时才请求确认。
- followup_work：已完成结果保持终态；若用户明确要求独立续作，创建引用原结果的新工作，不能重跑原任务。

同一 work 有多个 envelope 时以最新 revision/updated_at 为准；多个不同 work 都可能被指代且无法唯一定位时，只问一次最小消歧问题。
""".strip()


__all__ = ["EXECUTION_LIFECYCLE_INSTRUCTIONS"]
