# I1.1 执行状态一致性合同

日期：2026-09-16。分支：`codex/v696-independent-entry-i11-20260916`。
本合同是 I1.1 的共享工程修复，适用于入口关闭和开启两臂；不代表候选已通过真实模型测评。

## 职责与边界

- LLM 继续决定是否重试、修改或回复；没有修改 Observer/Arbiter Prompt，也没有新增自然语言规则。
- 运行层只投影已经接受的执行提案、维护既有任务身份，并记录执行器尚未接收的版本差异。
- 不增加 Executor 更新协议、不自动生成群内 ACK、不启动模型或外部 Agent。
- `ready_to_dispatch` 表示本地请求入队，不是外部执行已开始或完成。

## 1. 已接受重试的状态投影

入口条件：已接受的 `dispatch_agent`，观察结果为 `execution_followup=retry`，父 Task 为 `failed`。
同时必须存在同一 `source_task_id` 的失败尝试，状态为 `failed/planning_blocked/dispatch_failed`。
若验证后该尝试消失，抛出 `validated_retry_requires_failed_source_attempt`，由原有事务整体回滚。

| 对象 | 入队提交后的状态 |
|---|---|
| 原 Task | ID 不变，`status=active`，`is_runnable/suggestion_ready/dispatch_ready=true` |
| 原失败 AgentTask | 状态、revision、execution_id、错误信息保持不变 |
| 新 AgentTask | 关联原 Task 当前 revision，`status=ready_to_dispatch`；不伪造 execution_id/execution_status |

父任务可执行性的依据是已验证的原执行合同重试，不再由旧 `failed` 状态否决已提交的排队事实。
仍重新计算 `readiness_score/missing_fields` 作为诊断，并显式写入 readiness_basis；不推断新的工作要求。
Task revision 沿用本次已接受状态提案产生的 revision，重试投影不额外增加一次版本。
同一 ActionPlan 沿用原幂等键，不能重复新建尝试或重复追加历史记录。

新增字段：

| 位置 | 字段 | 含义 |
|---|---|---|
| Task | `readiness_basis=validated_retry_execution_contract` | 就绪来自已验证的重试合同 |
| Task | `retry_agent_task_id` | 本次新排队信封 ID |
| Task | `retry_requested_message_id` | 触发该已接受重试的消息 ID |
| Task.history | `event_type=retry_queued` | 执行效果审计，含消息、信封、源任务版本和时间 |
| AgentTask | `retry_of_agent_task_ids` | 同源历史失败尝试 ID；不修改其历史内容 |

实现：`gmagent/runtime/retry_projection.py`；由 `agent_task_projector.py` 在实际入队后调用。

## 2. 运行中源任务修订

尚未派发的 `ready_to_plan/ready_to_dispatch/pending_approval/waiting_dependency` 信封继续按原机制刷新。
代码已列举的 completed/failed/cancelled 等终态不改。进入 `dispatching/dispatched/running`、具有相应 execution_status 或已有 execution_id 的信封：

- 保留实际执行快照、`source_task_revision/source_track_revision`、自身 revision、status 和 execution_status。
- 不再仅因 Task revision 变化就本地伪造 `suspended`，也不写入执行器从未收到的新内容。
- 只新增或更新以下诊断；多次源修订保留最新待同步版本，不代表已发出更新命令。

| AgentTask 字段 | 含义 |
|---|---|
| `source_update_sync=not_applied` | 源任务修改尚未应用到执行快照 |
| `pending_source_revision` | 最新源 Task/Candidate revision |
| `pending_source_message_id` | 引起待同步差异的消息 |
| `pending_source_updated_at` | 本地观察到这次源修改的时间 |

`application/execution_envelope.py` 的可信查询事实同时暴露 `source_update_sync`、实际 `source_revision`、
`pending_source_revision`、`pending_source_message_id`；例如“执行版本 3，源任务版本 4，修改未应用”。
这只是事实输入，不增加回复规则，也不保证模型一定主动告知用户。

## 3. Outbox 元数据变化抑制

`core_service._task_change_outbox` 在完整 old/new 信封比较后，只抑制“未应用诊断元数据变化”的信封事件。
函数 `is_unapplied_source_metadata_only_change` 要求 old/new 均为对象、new 标记为 `not_applied`，
然后从两者仅移除以下完整白名单，再比较所有剩余字段是否完全相等：

```text
source_update_sync
pending_source_revision
pending_source_message_id
pending_source_updated_at
```

不忽略 status、revision、source revision、execution_id、dispatch_ready、updated_at、业务内容或未知新增字段。
新建信封、真实派发/重试及任意其他字段变化均不会被该函数吞掉。Task 的 `gm.task.upserted` 仍保留。
这避免把 `dispatched` 信封的诊断变化重新发成 dispatch-requested，或把 running 信封误发成待审批 proposed。
真实重试继续使用 `gm.task.upserted` + `gm.agent-task.dispatch-requested`；没有新增外部事件类型。

## 4. API、存储与未解决事项

新增数据沿用现有 Task/AgentTask JSON、状态查询 API 和快照持久化，没有新增端点或数据库表迁移。
外部消费者应保留未知字段，不把 `not_applied` 当作执行器确认；本轮也没有清除此标记的外部 ACK 协议。
未解决：运行中修改真正送达执行器、用户追问的显式确认回复、失败重试的外部执行闭环。
未修复：LLM 将追加约束误输出为 set 的语义错误；本模块不得自行恢复或改写该决定。
本轮没有泛化重构所有取消、完成及未知状态的生命周期规则，也没有修复所有既有 Outbox 事件映射。

## 5. 离线验证

在项目虚拟环境执行：

```powershell
python -B -X utf8 -m pytest tests/test_runtime_execution_consistency.py tests/test_v6_work_lineage.py tests/test_v695_collaboration_lifecycle.py tests/test_independent_entry_integration.py tests/test_oneshot_entry_runtime.py tests/test_oneshot_entry_core.py -q
python -B -X utf8 -m pytest tests/test_intent_v65_architecture.py tests/test_v6_agent_invocation.py -q
python -B -X utf8 -m pytest tests/test_microservice_core.py -k 'ready_agent_task_uses_dispatch_event_type or planning_ready_agent_task_requests_planning_without_confirmation' -q
```

实施时分别为 77、80、2 项通过。覆盖原子回滚、幂等、快照恢复、历史尝试不变、未应用版本事实、
严格元数据白名单及任意业务字段变化不被吞掉。离线通过不是 LLM 准确率或真实执行器联调验收。
