# I1.2 既有执行的交互与证据合同

状态：隔离候选，默认关闭。本文说明工程合同，不把离线单测当成真实模型准确率。

## 目标与边界

I1.1 的逐轮记录暴露了四类问题：待派发任务的补充因 `covered_active_update` 被机械跳过；运行中补充被误称已送到执行器；获准重试没有可见确认；结果查询把验收要求当作已通过的验收事实。

I1.2 不新增动作模型，也不让后端补写回复。已有 Action Arbiter 仍完整决定回复、静默和执行动作；协议层只提供真实能力、约束重复执行和校验原子依赖。

环境变量：

```text
GM_AGENT_LIFECYCLE_CONTRACT_VERSION=legacy  # 默认；保持旧合同
GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i12     # 实验候选
```

非法值明确报错。这个开关独立于 Independent Intake/N1 开关。不要仅设置入口版本而误以为生命周期合同已经启用。

## Action 侧适用范围

必须同时存在本轮类型化的 `TaskDelta` 或 `ContextLink` 与可信执行信封中**完全一致**的 `task:<id>` / `candidate:<id>` 引用，并满足以下之一：

- Observer 明确输出非 `none` 的 `execution_followup`。
- Observer 输出当前请求/细化的 `agent_execution`、`work_change` 或 `work_execution`，并有同一既有工作的非空 `update.field_ops`。此项覆盖补充被识别为原任务更新、但未输出 follow-up 枚举的情况。

群里有任务、标题相似、自然语言含某个词，都不是启用条件。没有匹配引用时，Action 输入、Schema 和 Prompt 保持原样。

注意：I1.2 的 **Observer** 字段操作合同由 `lifecycle_contract/observation.py` 单独管理；其范围是已有正式 Task 的输入，可能包含普通协作消息。不能因此宣称整个 I1.2 在所有普通协作场景的输入都字节相同。Action 侧的更窄隔离与 Observer 侧的变化分别测量。

## 可信事实与动作选择

`trusted_action_facts.lifecycle_contract` 是调用前的事实投影，`phase=before_plan_commit`，不是当前提案已提交成功的回执。

| 事实 | 含义 | 不能推断的事情 |
|---|---|---|
| `snapshot_refresh_after_validated_commit` | 待派发信封可在校验通过、提交后刷新 | Agent 已经生成修改后的结果 |
| `no_executor_update_acknowledgement` | 没有执行器接收本次修改的确认 | 修改会自动送到正在运行的 Agent |
| `recorded_not_applied` | 运行时已记录该源版本修改尚未应用 | 旧执行已经按新要求运行 |
| `executor_hot_update_available=false` | 当前实现没有运行中热更新通道 | 支持实时修订正在执行的工作 |
| `result_evidence` | 精确复制同一执行信封已有的结果 | `acceptance_criteria` 已全部验证通过 |

验收条件仍留在工作上下文中作为需求；不会复制成结果。`completed` 只证明执行状态结束，不额外证明所有验收条件通过。

Prompt 采用推理前的版本化组合：只在上述范围中替换旧模板里五处已明确审查的“自动刷新/强制静默”固定段落，再加入局部合同。没有读取模型输出、清洗用户原文或用正则推断语义。旧 Prompt 常量、历史报告和黄金标签不改；测试要求被替换片段的存在性和唯一性。

## 可见确认不等于额外派发

- 待派发补充：进入已有 Arbiter；允许其选择 `direct_answer` 或静默。重复派发限制保留。
- 运行中补充：模型可说明要求已收到、尚未应用；不得声称不存在的热更新成功。
- 重试：模型可在执行提案旁输出简短确认，也可不回复；不能把“重新排队”说成“重试成功”。
- 同句更新旧任务并创建独立新任务：只限制旧工作的重复执行，不清空独立新工作的执行能力。

旧 coherence 校验把同一 Delta 上的所有回复与派发视为冲突。I1.2 只通过**可信验证上下文**，允许精确既有任务的 `retry/reassign/destructive_change` 使用 `direct_answer + 对应执行`。索引不清空，模型动作/文案不变。普通任务、错误引用、`suggest_agent_task/propose_execution_plan + 同工作执行` 仍拒绝。相同上下文贯穿普通、稀疏传输与 Action Revision 的解析。

## 回复与依赖操作的原子性

ACK 可以引用一个状态更新，也可以引用一次重试执行。任何关联 `state` / `execution` 提案未获准时，都不能先发“已修改/已重新排队”，然后不执行。

`lifecycle_contract/atomicity.py` 只比较类型化 Delta 索引与校验 verdict：

1. 精确生命周期 `direct_answer` 关联的状态或执行操作有一个非 `ACCEPT`，整案拒绝；空 interaction 索引不会绕过该依赖检查。
2. 每条 verdict 保留原始违规原因，并追加 `LIFECYCLE_ACK_DEPENDENCY_REJECTED`、原局部 verdict、失败依赖 proposal id 和 `i12-atomic-1` 合同版本。
3. 原模型 decision 保留在审计中；整案获准操作集合为空。不改回复、不删掉模型某条语义后冒充剩余提案执行成功。
4. 允许现有一次有界 LLM 完整重决策。失败或网络异常时保留原子 `REJECT`，实际回复、状态变更与 AgentTask 均为零。`STALE` 不进入这项重试。

I1.2 ActionPlan 的政策版本及摘要使用 `v6.5-single-action-authority-1.2-i11-lifecycle-i12`；legacy 版本字符串不变。这个校验不理解“已完成”等自然语言，也不会事后改模型文案。合法通过的回复是否仍存在语义夸大，必须靠真实模型评测继续验证。

## 模块职责与测试

新增模块均为窄职责：`__init__.py` 管开关；`facts.py` 做精确引用与能力投影；`prompt.py` 编译局部 Prompt；`atomicity.py` 处理 ACK 的类型化原子依赖。原 Action gate、Schema、payload builder 和解析器只是接入点，没有新增自然语言规则引擎。原状态/执行权限校验继续独立负责授权。

离线测试覆盖：

- legacy 及不适用场景，对冻结 `19e2cdcc` 的 Action payload/gate/Schema、原 Prompt 做一致性比较。
- 待派发补充从 0 次 Action 跳过变为已有阶段的 1 次调用；模型选择回复和静默都原样保留。
- 运行中 `not_applied`、验收要求与结果证据分离、混合旧/新工作不误限执行。
- 重试 ACK 经真实生产 parser、coherence 和 `compile_action_plan` 通过；错误引用和非法动作组合拒绝。
- Action Revision 的同一精确验证上下文；依赖拒绝、重决策异常后的零实际效果。
- `tests/i12_action_isolation_hooks.py` 只登记可移除的精确接入差异，剥离后仍核对原冻结 blob，未更新旧基线。

不新增固定 LLM 阶段，但以前被跳过的必要后续请求现在会消耗一次已有 Arbiter 调用；原子拒绝可能触发现有一次修订。上述离线实施验证不调用付费模型。随后已完成冻结源码的真实模型配对测评，出现过度确认与状态误述，行为候选不晋级，详见[完整报告](../reports/INDEPENDENT_ENTRY_I12_COMPLETION_20260916.md)。本轮没有启动真实 IM 或 Dispatcher。
