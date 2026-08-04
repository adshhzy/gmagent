# MessageAct、GoalTrack 与 ActionPlan 迁移说明

## 1. 目标

这次迁移把“群聊里出现了值得响应的请求”和“已经形成正式任务”拆成两层：

- `MessageAct`：描述单条消息中的语义动作和增量事实。
- `GoalTrack`：跨消息维护一个用户目标，可收集补充、纠正、确认、取消和执行回执。
- `ActionPlan`：当前消息引起的外部执行命令与交互命令。
- `Candidate / Task / AgentTask`：继续承载需要长期跟踪、多人协作、任务拆解或执行图的正式工作。
- `GoalAttempt / GoalDiagnosis / GoalInquiry`：分别记录每次规划尝试、机器可读的阻塞原因，以及用户对该目标提出的只读解释性追问。

因此，“今天星期几”“帮我翻译”“为什么 Agent 注册没有权限”不再为了进入后续流程而伪装成正式 Task；它们可以直接回答，或被路由给一个合适的 Agent。复杂交付任务仍沿用原任务形成、AgentTask 和 MAOS 执行图链路。

## 2. 分层数据流

```mermaid
flowchart LR
    IM["IM 消息事件"] --> PF["高召回预过滤"]
    PF --> RT["相关 Goal / Task 路由"]
    RT -->|"精确日期 / 时间"| DF["确定性快路径"]
    RT -->|"服务请求 / 目标跟进"| MA["MessageAct 结构化识别"]
    RT -->|"正式任务信号"| TI["现有任务意图识别"]
    RT -->|"混合消息"| MA
    RT -->|"混合消息"| TI
    DF --> GT
    MA --> GT["GoalTrack 合并"]
    TI --> TS["Candidate / Task 合并"]
    TS --> GT
    GT --> AP["ActionPlan"]
    AP -->|"直接答案 / 澄清 / 状态反馈"| IMO["IM Outbox"]
    AP -->|"单 Agent 调用 / 取消 / 调度"| EO["Execution Outbox"]
    TS -->|"复杂正式任务"| AT["AgentTask / 任务拆解 / MAOS 图"]
    EO --> GE["Task Execution Dispatcher / Goal 执行器"]
    GE -->|"POST /api/v1/goal-events"| GT
```

路由是选择性的：

- 精确且无混合子句的日期、星期和时间查询使用确定性快路径，不消耗 LLM token。
- 纯服务型请求只调用轻量 `MessageAct` skill。
- 纯复杂任务只调用原有任务意图 skill。
- 同一条消息同时包含服务请求与正式任务时，两条 skill 都可以调用，结果在状态层合并。
- 路由只参考与当前消息相关的活跃 Goal/Candidate/Task，不再因为群里存在任意历史任务而升级。
- 同群微批逐消息路由；完整 TaskIntent Schema 只发送给 task/hybrid 子集，其他消息仍可作为上下文。
- 同群微批仍按消息顺序投影状态；批末按最终 Goal revision 仲裁，撤回、纠正或取消之前产生的过时命令不会进入有效 outbox。
- “为什么失败、缺什么、谁能做、需要什么能力、下一步怎么办”等问题会关联到已有 Goal，读取最近一次诊断回答，不创建新 Goal、不修改原语义类型，也不重新调用 Agent。

## 3. MessageAct

关键字段：

| 字段 | 说明 |
| --- | --- |
| `act_type` | 请求、补充、纠正、确认、取消、社交等语言动作 |
| `semantic_kind` | 信息查询、实时查询、业务查询、诊断、转换、一次性动作、定时动作、权限动作、长期工作、任务更新等 |
| `operation` | `open/refine/correct/confirm/cancel/resolve/reference/none` |
| `goal_key` | 同一批次内稳定关联同一目标的语义键 |
| `link_type/link_id` | 新目标或既有 Goal 的精确关联 |
| `fact_updates` | 当前消息新增或纠正的事实 |
| `requested_effect` | `read_only/reversible/privileged/destructive/none` |
| `durability` | `immediate/session/durable/scheduled` |
| `required_capabilities` | 必须来自群内已注册 Agent 的 capability ID |
| `evidence_message_ids` | 因果证据；必须包含当前消息，不能引用未来消息 |

MessageAct 使用独立、较小的严格 JSON Schema 和现有 LLM Provider 适配层。这避免把大量服务请求字段塞进原有正式任务 prompt，也有利于保持静态前缀和 Provider prompt cache。

## 4. GoalTrack

`GoalTrack` 存在群运行时快照的 `goalTracks` 中，主要维护：

- 稳定 Goal ID、语义键、目标描述和语义类型；
- `collecting/ready/awaiting_confirmation/queued/executing/waiting/completed/failed/cancelled` 等状态；
- 最新事实、所需能力、证据消息、请求人、revision 和变更历史；
- 与正式 `Task/Candidate/AgentTask` 的引用；
- 最近一次执行命令及执行回执。

补充信息、纠正和取消会更新已有 Goal，而不是重复创建任务。状态摘要只把活跃或与当前文本相关的 Goal 提供给 LLM，防止群历史无限增长。

每次真正的规划或执行尝试都会追加 `GoalAttempt`。输入预检、权限确认、能力匹配和调度阶段的失败会形成结构化 `GoalDiagnosis`，其中包含：

- `stage/code/summary`：失败发生在哪个阶段及稳定原因码；
- `missing_inputs`：缺失的上下文、参数或授权；
- `required_capability_concepts`：完成目标需要的业务能力；
- `agent_matches`：群内 Agent 的可用状态、覆盖能力和缺口；
- `recommended_actions/retryable`：可解释且可执行的下一步。

`GoalInquiry` 只读取这些已记录事实。系统不会依据追问文字重新猜一次失败原因，也不会因为用户问“需要什么 Agent”而再做一次任务分配。

## 5. ActionPlan 与执行安全

每条被分析的消息可生成一个 `ActionPlan`：

- `execution_commands`：原始执行命令；
- `interaction_commands`：原始群聊交互命令；
- `effective_execution_commands` / `effective_interaction_commands`：批末仲裁后允许真正投递的命令；
- `suppressed_commands`：因 Goal 被后续消息纠正、取消或 revision 过期而抑制的命令；
- `batch_finalized`：是否完成批末仲裁。

当前策略：

- 可在本地可靠回答的日期/时间类问题直接产生 `direct_answer`。
- 只读或简单诊断请求，根据群成员 capability 选择一个 Agent，产生 `invoke_agent`。
- 权限、支付、外发、不可逆删除等高副作用请求先进入确认状态，不直接执行。
- 正式复杂任务仍产生 `AgentTask`，再进入已有任务拆解和执行图流程。

`direct_answer` 不是只存在于决策面板中的标签。有效的交互命令会与群状态在同一事务中写成
`im / gm.collaboration.requested` Outbox，关键字段包括 `interactionType=direct_answer`、`content`、
`sourceMessageId` 和 `replyToMessageId`。真实 IM 由 Relay 投递；独立群聊模拟器按当前 `groupKey`
只读查询同一条 Outbox 并把它插入原消息之后，因此两条链路观察的是同一份持久化事实。

### Goal revision 与执行修订

`refine/correct` 只修改 Goal，不再天然等同于重新调用 Agent。每次合并会产生
`last_mutation`，记录 `change_type`、`changed_fields`、`materiality`、
`previous_status` 和 `new_revision`。执行状态机按原执行状态处理：

| 原执行状态 | 实质性修订 |
| --- | --- |
| 尚未派发、阻塞或失败 | 基于完整 Goal 重新规划 |
| outbox 仍 pending | 旧命令原子标记为 `superseded`，产生 `revise_execution` |
| 已经 executing | 产生 `amend_execution`，目标为原 execution |
| 新要求造成输入或能力阻塞 | 产生 `suspend_execution`，旧版本不再继续派发 |
| completed | 创建新的执行世代 |
| 修订没有实际字段变化 | 记录 `requirements_already_recorded`，不产生命令 |

Goal 中的 `execution_binding` 保存当前 `generation/goal_revision/command_id/
root_command_id/execution_id/status`。一个 Goal 同一时刻只有一个有效 command
lineage。旧 command 的迟到回执会记录为 `stale_execution_status`，不会改变当前
Goal 状态，也不会在群里发送错误的完成消息。

Outbox 保持不可变审计：旧记录不会被删除或覆盖 payload，而是转为
`superseded` 并记录 `supersededByCommandId`。消费者只领取 `pending` 项。

能力解析同时参考完整 Goal、累积 facts 和 revision 新增要求。新增要求可以引入
`issue_resolution`、`realtime_information_lookup` 等能力概念；缺少必要输入时
先暂停旧执行并提出精准问题，不再让不完整版本继续运行。

## 6. 外部事件契约

有效执行命令通过 outbox 投递：

- `task / gm.goal-execution.requested`
- `task / gm.goal-execution.revision-requested`
- `task / gm.goal-execution.cancel-requested`
- `task / gm.goal-execution.suspend-requested`

内置 Task Execution Dispatcher 会领取上述事件。新建/修订命令按 command ID、Goal revision 和
execution generation 幂等编译/提交执行图；取消/暂停命令优先作用于现有 execution，不会创建第二个
并行执行。

消费者用以下接口回写可信执行事实，回执不再调用 LLM：

```http
POST /api/v1/goal-events
Content-Type: application/json
```

```json
{
  "schemaVersion": "1.0",
  "eventId": "goal_evt_301",
  "groupKey": "grp_15a2c4d5e6f7a8b9c0d1",
  "goalId": "goal_...",
  "commandId": "command_...",
  "executionId": "execution_20260729_22",
  "status": "completed",
  "result": {
    "answer": "该租户缺少 agent.register 权限，请管理员补充授权。"
  },
  "occurredAt": "2026-07-29T10:30:00+08:00"
}
```

状态支持 `accepted/queued/running/blocked/completed/failed/cancelled`。每次回执产生 `memory / gm.goal-execution.observed`；完成、阻塞和失败还会产生 `im / gm.collaboration.requested`，形成群内可见的友好闭环。幂等键按群隔离为 `goal:{groupKey}:{eventId}`。

## 7. 兼容性与回退

- 原 `IntentResult`、Candidate、Task、AgentTask、任务拆解接口和 MAOS 图格式保持兼容。
- 原任务意图 LLM Schema 未因迁移膨胀；MessageAct 通过独立 skill 复用现有 Provider。
- 原 TaskEvent 可适配为 `durable_work/task_update` MessageAct，使旧路径也有 Goal 投影。
- 微批结构化输出校验或逐消息投影失败时，异步 worker 仍回退严格串行处理。
- 预过滤的普通服务请求属于 soft-skip：批处理中保留 LLM 的逐消息结果；空消息、纯标点和简单确认仍为 hard-skip。

## 8. 观察与验证

在 WebUI 多群页面查看批次、Worker 和跨群指标；在 `/chat-simulator` 查看单群真实消息顺序以及
`direct_answer`、澄清、主动提醒等 GM Agent 回复。单群页面只读当前群的 IM Outbox，不执行 ack。

可以观察：

- 当前群的 `Goal` 数量和当前 Goal 状态；
- Goal 的事实、revision、所需能力和执行状态；
- 每次 LLM 返回中的 MessageAct 数量及详细字段；
- `ActionPlan` 中有效命令与被抑制命令；
- 实际 Provider 调用次数、批次共享调用和 token/cache 指标。

自动测试覆盖：

- 单句日期问题直接回答，不创建 Task；
- 单句权限诊断路由给群内唯一合适 Agent；
- 同批补充事实与取消时抑制过时执行命令；
- 同批任务请求和诊断追问关联同一个 Goal，只产生一次 Attempt，后一句回答会合并掉前一句过时的群回复；
- 排队中的 Goal 收到 refinement 时只保留最新 revision 的有效 outbox；
- 执行中的 Goal 收到 refinement 时产生 amendment，而不是第二个 Agent 调用；
- 旧 revision 的完成回执被记录为 stale，不能覆盖当前 Goal；
- refinement 引入缺失输入时暂停旧执行，补齐后再继续规划；
- 缺少群聊历史时先报告 `missing_context`，不能误报为 `capability_unavailable`；
- 空 `required_capabilities` 表示尚未映射或无需强制能力，不等于群里没有 Agent；
- execution outbox、Goal 回执、状态完成、群内回复和幂等重放的完整闭环。
