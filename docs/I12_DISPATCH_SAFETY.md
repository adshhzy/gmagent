# I1.2 派发前结构一致性门禁

日期：2026-09-16。分支：`codex/v696-independent-entry-i12-20260916`。
本轮只校验可信状态、版本与提交前提，不改 LLM 的路由、任务内容或动作，不补语义决策。

## 1. 模块边界

- `gmagent/dispatch_safety.py`：小型纯校验模块，读取状态后返回原信封或抛结构拒绝；不修改输入。
- `IntegrationStore/PostgresIntegrationStore.read_dispatch_context`：用单条 SQL 同时读取持久群快照和本群 queued/processing 消息数量。
- Dispatcher：规划前、发布计划前、向执行器提交前调用同一门禁；规划请求传递已检查的确切 Task 快照。
- Core plan-events：读取真实持久状态，不以进程缓存为准；通过已有事务原子提交状态、Outbox、幂等响应。
- 没有新增外部端点、数据库表或 LLM 调用。旧普通 processing commit 默认不启用新的 `dispatch_guard` 参数。

适用常规 `gm.agent-task.planning-requested/dispatch-requested` 的 Task/Candidate 源信封。
Goal command、Scenario command 仍走原有专门路径，不声称本门禁已覆盖其完整生命周期。

## 2. 统一检查

1. 群持久状态、目标 AgentTask 必须存在；本群不能仍有 queued 或 processing 消息。
2. Outbox 冻结的 `source_revision` 必须等于当前 AgentTask 的内容指纹。
3. 信封引用的 Task/Candidate 必须存在；source revision 必须与父记录 revision 相同。
4. 父记录或信封 blocked/cancelled/failed/completed 等停止状态不能继续派发；`not_applied` 不能当成同步成功。
5. 提交执行前还检查 `dispatch_ready/is_runnable` 的显式否定，以及信封可派发状态。
6. 每次预检复核现有 dispatcher lease 所有者，不能在已丢租约后发起新的操作。

规划失败后的显式重规划兼容：`planning_blocked` 且 `planning_ready=true` 可重新规划；提交仍不允许。
旧无父信封只允许**明确** `execution_kind=ephemeral` 且 `formal_task_required=false`，且 persistence 不是 durable。
正规/持久任务缺父源、只有 ID 的未声明旧记录均不放行；不能把缺少来源视为授权。

原 `GM_TASK_DISPATCH_WAIT_FOR_GROUP_IDLE` 配置字段保留以兼容加载；常规 AgentTask 的 pending 消息安全检查现在是强制的，不能由该开关关闭。

## 3. 拒绝后的持久状态

| 情况 | Dispatcher ledger | 正式 Task / AgentTask |
|---|---|---|
| pending 消息、blocked/paused、source revision 暂未同步、未就绪 | 保留原 stage 和 graph，延后重试；attempts 不增加 | 不变 |
| AgentTask 内容指纹已变化 | 旧 dispatch 记 cancelled，保留 graph 和原因；新版本须由正规 Outbox 创建新 dispatch | 不变；不向执行器发 cancel |
| 可信 completed/cancelled/failed 等终态 | ledger 记 blocked 并完成，停止无限轮询 | 不变；不写入虚假的执行失败 |
| plan-events 事务 CAS 冲突 | 保留 plan_ready 与 graph，等待重新检查 | 本次计划提交原子回滚 |

等待期间进程重启可以从相同 ledger stage 和 graph 恢复；解除 blocked 后不会丢任务或重新推断任务。
终态的真正重试沿用既有新 attempt / 新版本 Outbox，不把旧 terminal dispatch 直接复活。
原图不能因为父源/信封更新而被自动用于新版本；本层不猜测如何修订图。
缺父记录等无法自动恢复的问题会保留 `last_error`，需运维修复状态或重新发起正规的授权请求。

## 4. 计划发布的本地原子边界

Core 从数据库加载原 snapshot 与 `updated_at` 版本令牌，按原 plan-event 合同应用计划。
`commit_processing_result(dispatch_guard=...)` 在同一写事务内执行：

- 比较数据库当前完整 snapshot 和 updated_at，二者都必须匹配读到的前提。
- 再检查父状态、source revision、AgentTask 指纹，以及 pending 消息。
- 通过后一起提交群状态、Outbox 与幂等响应；任何校验失败全部不写。
- 失败时 Core 清除进程内暂存的计划，恢复数据库最新快照，避免 UI 看到未提交计划。

SQLite 使用 `BEGIN IMMEDIATE`；检查与写入期间，其他连接不能插入新消息或覆盖群状态。
PostgreSQL 使用 group_state 行锁，并与 `submit_im_event` 共享 `gmagent-dispatch:<group>` 的事务 advisory lock，防止检查与提交间出现新的 pending 消息。
PostgreSQL SQL 已实现，但本轮无可用 PG 实例，**没有实际运行 PostgreSQL 并发测试**。

同一 plan event 已成功提交后的幂等重放仍返回原响应，不生成第二份 Outbox；真正提交执行仍须重新检查。

## 5. API 拒绝合同

沿用现有认证适配器和 `POST /api/v1/groups/{group}/agent-tasks/{agent}/plan-events`。
结构校验/CAS 拒绝返回 HTTP 409：

```json
{"detail":{"code":"dispatch_safety_rejected","reason":"dispatch_group_messages_pending","superseded":false,"terminal":false}}
```

其他代表 reason：`dispatch_snapshot_changed`、`dispatch_tasks_source_blocked`、`dispatch_tasks_source_revision_mismatch`、`dispatch_formal_source_missing`。
Dispatcher 将这些拒绝作为保留/退役条件，不按普通基础设施错误耗尽次数后伪报 Task failed。
Core、Dispatcher 应成套升级；与未实现该 CAS 的旧 API 混用不具备本合同保障。

## 6. 明确没有解决的边界

- 最终本地检查之后、远端 `/api/tasks` HTTP 已开始之后，仍可能收到新的撤回/取消/阻塞消息。
- 本地事务没有覆盖远端 Temporal；没有跨服务原子锁、执行许可令牌或远端 fencing 协议。
- 专项 MockTransport 竞态测试明确演示：在 POST 已开始后改变父状态，远端请求仍可能受理；这不是“已解决”。
- 不自动新增远端取消/补偿动作；提交重试继续使用原 idempotency key，依赖执行器现有幂等实现。
- 规划传递准确任务内容，但成员目录/能力/执行绑定变化尚无独立规划输入指纹；旧图与最新 Agent 名录的重新绑定不在本轮保证内。
- 常规同步写入路径的整体并发治理、其他事件写入的全局 CAS、所有 Goal/Scenario 出站流程不在本轮改造范围。
- 阻塞与缺失状态等待没有自动超时终止；可在现有 dispatches API 查看 stage/last_error，后续可加告警，不应静默丢弃任务。

## 7. 离线验证

```powershell
python -B -X utf8 -m pytest tests/test_dispatch_commit_cas.py tests/test_dispatch_safety.py tests/test_task_dispatcher.py tests/test_task_dispatch_store.py tests/test_microservice_core.py -q
python -B -X utf8 -m pytest tests/test_runtime_execution_consistency.py tests/test_async_processing.py tests/test_intent_v65_architecture.py tests/test_independent_entry_integration.py -q
python -B -X utf8 -m pytest tests/test_orchestration_no_side_effects.py tests/test_scenario_execution_integration.py tests/test_task_decomposition_api.py -q
```

实施时分别 72、126、18 项通过。测试使用临时 SQLite 和模拟 HTTP，包含真实持久化、重启恢复、并发读、计划阶段竞态、事务回滚及幂等。
没有真实 Agent/IM/执行器请求，没有付费模型调用，没有重启服务；这些结果不是外部系统端到端验收。
