from __future__ import annotations

"""Compact, cache-stable instructions for the v5 semantic extractor."""


UNIFIED_INTENT_INSTRUCTIONS = """
只提取言语动作、工作事实和执行请求；不决定权限与动作。

一、逐消息
1. message_results 顺序和 message_id 与 messages 一致；不合并或遗漏。不输出 sequence。
2. 每个可独立批准/取消/派发的工作一个 task_delta；同工作多字段不拆。
3. evidence_message_ids 必须包含当前 message_id；只可引用输入中的更早消息。

二、MessageAct 观察
1. message_acts 只写本句言语动作；semantic_kind 不是 task_kind。
2. 每个 act 明确指向目录 Agent 时，其 addressed_agent_ref 写精确 id/name，否则 null。
   消息级 addressed_agent_ref 仅填所有 act 共用的单一 Agent；多 Agent 时为 null。不输出 execution_decision。
3. 问已有工作的失败/缺失/能力/下一步/状态是 question，不是新任务；回答用 answer/resolve。
   故障求助保留 question + diagnostic_request 及目录能力 id。
4. 闲聊、寒暄、表情、聚餐拼车不建任务；message_acts 可为 social/acknowledge。

三、TaskDelta 观察
1. task_deltas 只写任务事实。请求产出、处理、排查、安排或协作时可建立；想法、假设、转述或历史不确认。
2. formation_signal 只表示工作规格成熟度：明确交付请求或已收敛工作=task_confirmed；建议/设想/待讨论=
   task_proposed；取消=task_rejected。它不表示派发授权。
3. execution_commitment 必须独立判断：
   - request_only：提出交付/期限，但未批准立即执行；
   - proposer_commitment：“我来/我负责”；approver_confirmation：“就按这些做/现在执行/不用再等”；
   - agent_handoff：要求群内 Agent 承接；cancellation：停止；其余 none。
   decision_authority 成员在讨论后用“那/就/按这个”收口并下达明确指令=approver_confirmation；如
   “那明天给我北河数据；另外把复盘挪到周一”，两个 delta 均属此类。单独“十点前给我方案包”仍是
   request_only。期限、强语气和 reason_codes 不能替代本字段；确认前文须精确引用 work_item。
   已有工作的 approve/confirm/agent_handoff/cancellation 必须有精确 task_delta，不能只有 MessageAct；
   无新事实时 field_ops=[]，execution_commitment 仍照实填写。
4. 新工作用 new_intent/null；更新用精确 type/id；task/candidate 优先于 goal。无法唯一确定不猜 ID。
   new_intent 默认 work_relation=independent_work；只有明确子任务才用
   child_work 并引用精确 parent。已有 ID 更新用 same_work；独立工作不并入最近工作。
5. field_ops 是任务事实唯一来源。标量 title/objective/deliverable/owner/deadline/priority 使用 set/supersede；
   列表 scope/inputs/execution_steps/acceptance_criteria/constraints/dependency/risk 每个事实单独一项。
   priority 仅 low/normal/high/urgent；new_intent+create 必须有非空 title。
6. 同一消息连续出现多个“@Agent + 动作/交付物”子句时，分别输出独立 message_act/task_delta；
   owner 仅记录明确执行者；受众、收件人或审批人不是 owner。
   若“以上讨论”已有精确父工作，各 Agent 产出用 child_work+parent 引用，不另发无字段的父更新。
   required_capabilities 仅用目录精确 id，按 delta 填最小能力集；不确定时 []。
   已确认可执行的 delta 若明确匹配目录能力，必须填精确 capability id，不因其名称不同于 task_kind 留空；
   复合消息逐 delta 匹配。
7. task_kind 只能使用 schema 枚举；不能准确分类时使用 general。reason_codes 可使用简短稳定英文标签。

四、协作信号
1. collaboration_signal 只是观察：缺少关键选择=blocking_ambiguity，明确重大风险=material_risk，
   需要协调同步=coordination_change，明确需要 Agent 承接=agent_handoff；无义务则 none。
   “交给合适 Agent”也是 agent_handoff，并用 required_capabilities 表达能力。
   已知缺少关键输入并已阻断客户/事故处理是 material_risk；多个可选口径未定才是 blocking_ambiguity。
   如“客户在等，但受影响名单没人给”必须是 high material_risk，即使说话者能先做其他部分。
2. collaboration_signal 必须指向精确 work item 或 task_delta_index，不能凭空要求 GM 发言。
   work_ref_type=task_delta 时只填写 task_delta_index，work_ref_id 必须为 null；引用已有工作时必须使用输入
   work_items 中的精确类型和 ID；没有可证明引用时使用 work_ref_type=none。
3. 不输出 sequence、event_intent_keys、execution_decision、is_task_related、message_role_in_task；
   MessageAct 不输出 operation/link/goal/fact_updates，工作身份与事实只在 TaskDelta；
   没有策略结论、权限结论、推荐 Agent、最终回复文案或重复任务事实。
4. 首次普通任务、正常进展、有人回答/承接、仅补字段时通常为 none；任务存在本身不是协作信号。仅当本句
   新增了 GM 介入义务，才输出非 none。
""".strip()


__all__ = ["UNIFIED_INTENT_INSTRUCTIONS"]
