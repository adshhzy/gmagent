# I1.3 任务关联历史检索合同

状态：隔离候选；仅 `GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i13` 启用。离线测试验证检索与兼容性，不代表真实模型表现已改善。

## 修复内容

- 未完成义务先筛选 `status=open`，再取最近六条。旧实现先截六条再筛选，会被较新的已关闭记录遮挡仍开放的义务。`legacy/i12` 保留原行为作为明确版本对照。
- 仅当本轮类型化引用命中现有执行信封、满足生命周期范围时，增加 `task_interaction_history`。通过当前 `TaskDelta/ContextLink` 的精确 task/candidate ID 以及持久化 canonical work ID 检索，不匹配标题或分析自然语言。
- 原 `recent_interventions` 的全群最近四条保持原样。新字段补充这四条以外的最近四条同工作记录，保留时间顺序，不重复投递上下文。旧验证器、重复建议检查和 gate 不消费这个新字段；稀疏 provider view 只无损透传给现有 Action Arbiter。
- 对没有 TaskDelta 的追问决策，允许保存已存在于任务目录中的精确 ContextLink 工作关联。该关联表示上下文归属，不表示已回答链接中的全部问题，也不关闭义务。含 Delta 的记录仍只沿原获准操作索引取工作关联，避免把同句无关 context links 算成操作对象。

## 证据边界

补充记录标记 `evidence_status=accepted_decision_not_delivery`：它们是本地决策历史，不是 IM 送达/已读证据。没有根据这些记录构造 delivery ID、送达时间、用户确认或验收结果。

本轮没有加入“同任务只能回复一次”等规则，不改模型输出、不自动抑制回复、不增加 LLM 阶段。是否应重复回答或根据新事实再次介入，仍由现有 Action Arbiter 决定。

## 隔离与测试

`tests/test_i13_history_retrieval.py` 覆盖：

- `legacy/i12` 完整 Action payload 与冻结 `812172ec` 对照一致。
- I1.3 无精确生命周期范围时，历史投影保持原样。
- 长聊中的较早同任务记录、精确 canonical lineage、无标题近似匹配、原文与存储不变。
- 模型专用补充历史不会扩大现有重复建议拒绝范围。
- 未完成义务先过滤后截断，以及 no-Delta 工作关联的版本隔离。
- 稀疏 provider payload 保留证据标签。

`tests/i13_history_isolation_hooks.py` 登记精确可移除接入差异；测试继续核验原历史 blob，不刷新或接受新的旧版基线。

## 尚未实现

这只是检索和关联修复，不是完整交互 episode 或投递回执闭环。已问问题、待用户回答的具体信息、回答是否满足，以及 outbox 实际回执仍需专门设计，不能从本地获准决策直接推断。
