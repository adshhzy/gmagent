# 特殊场景执行闭环 v2 升级指南

本文面向已经接入第一阶段固定 SOP/持久化执行图的主干 IM 团队，说明如何升级到
`scenario-execution-closed-loop-v2`。首次接入请先阅读
[独立接入主干 IM 指南](special-scenario-standalone-im-integration.md)；完整字段以
[API 与事件契约](special-scenario-api-reference.md)为准。

本次升级不要求替换或升级主干通用意图识别模块，也不让通用任务拆解器重新规划固定 SOP 图。

## 1. 升级结果

| 范围 | v1 行为 | v2 行为 |
| --- | --- | --- |
| 执行状态 | 主要从 Dispatcher/Execution Core 查询 | Dispatcher 回写 Run 的执行 ID、状态、进度和时间 |
| Agent 结果 | 投影到 IM，但业务 Run 不完整 | 节点结果同时归并到 `participants`，保留自然语言正文和质量提示 |
| 最终汇总 | 只作为 IM 结果 | 回写 `summaryMarkdown`、建议和业务终态 |
| 审批 | `before_publish` 仅阻止提前投影 | 审批前持久化结果，批准后幂等释放到 IM Outbox |
| 修改/改期 | 只修改业务计划 | 提升 revision，取消旧 Execution，提交新锁定 DAG |
| 取消 | 只取消业务 Run | 发布 execution cancel 并调用 Execution Core |
| 参与者 | 群内全部合资格 Agent | 支持项目、明确 ID、角色和排除名单 |
| 定时计划 | 创建时成员快照、单 runner 假设 | 触发前刷新成员并用持久化 occurrence lease 去重 |
| 安全与观测 | 依赖外围网络隔离 | 可选 Bearer、执行/调度计数器和执行事件查询 |

## 2. 新增契约

### 2.1 Dispatcher 回写

```http
POST /api/v1/scenario-runs/{runId}/execution-events
GET  /api/v1/scenario-runs/{runId}/execution-events
```

POST 由受信任 Dispatcher 调用，携带稳定 `eventId`、`executionId`、状态、进度、`nodeResults` 和
`metadata.dispatchId`。重复事件返回 `duplicate=true`。Run 新增的主要投影字段：

```text
executionId / supersededExecutionIds
executionStatus / executionProgress / executionDispatchId
executionStartedAt / executionCompletedAt
lastExecutionEventId / lastExecutionEventAt
publicationOutboxIds
```

### 2.2 执行控制事件

主 `task` Outbox 新增：

```text
gm.scenario.execution.revision-requested
gm.scenario.execution.cancel-requested
```

原有 `gm.scenario.execution.requested` 保持兼容。revision 事件必须包含新图和
`control.replacesExecutionId`；cancel 事件包含 `control.targetExecutionId`。Dispatcher 不对这些事件调用
通用 `/task-decompositions`。

### 2.3 参与者参数

```json
{
  "participantScope": "selected_agents",
  "participantIds": ["agent-backend", "agent-qa"],
  "participantRoles": [],
  "excludedParticipantIds": ["agent-on-leave"]
}
```

`selected_agents` 要求非空 `participantIds`，`role_filtered_agents` 要求非空 `participantRoles`。
`project_agents` 只选择显式声明当前项目成员关系的 Agent。未知选中 ID 返回 422，不会静默回退全员。

## 3. 配置变化

Scenario Service 与 Dispatcher 必须使用一致的地址和令牌：

```dotenv
GM_SCENARIO_API_BASE=http://scenario-service:3050
GM_SCENARIO_API_BEARER_TOKEN=<shared-secret>
GM_SCENARIO_API_TIMEOUT_SECONDS=15
GM_SCENARIO_EXECUTION_CALLBACK_ENABLED=true
GM_SCENARIO_SCHEDULE_LEASE_SECONDS=60
```

- 配置 Bearer 后，Scenario `/api/v1/*` 必须带 `Authorization: Bearer ...`；`/health` 不受影响。
- `GM_SCENARIO_EXECUTION_CALLBACK_ENABLED` 在 Dispatcher 的 `from_env()` 中默认开启。旧服务尚未部署
  execution-events 接口时必须先显式设为 `false`。
- lease 最低有效值为 10 秒，应大于一次正常调度触发事务的耗时。

## 4. 数据库变化

Scenario SQLite 启动时自动创建：

```text
scenario_execution_events
scenario_schedule_occurrences
```

无需手工执行 DDL。已有表不会删除或重命名；Run JSON 增加可选执行字段。升级前仍必须备份
`GM_SCENARIO_DB_PATH`，并确认 Scenario Service 没有并发写入后再复制 SQLite 文件。

主集成 PostgreSQL/SQLite 没有新增业务表；Dispatcher 继续使用现有 `task_dispatches`，旧执行被替换时会
进入 `cancelled` 终态并保留审计记录。

注意：v2 保存的 Run JSON 含旧模型未知字段。直接把 Scenario Service 二进制回退到 v1，旧版
`extra=forbid` 模型可能无法读取这些 Run。生产回滚应恢复升级前 Scenario DB 快照，或优先采用关闭入口、
保留 v2 服务并向前修复的方式。

## 5. 推荐发布顺序

1. 暂停 Scenario 人工入口和调度器，等待在途写入结束后备份 Scenario SQLite；普通 IM/意图链路可继续运行。
2. 部署 v2 Scenario Service，暂时保持 Dispatcher 的 execution callback 关闭。
3. 验证 `/health.phase=scenario-execution-closed-loop-v2`，并用 Bearer 调用定义和 Run 查询接口。
4. 部署 v2 Task Dispatcher，配置相同 `GM_SCENARIO_API_BASE` 和 Bearer。
5. 打开 `GM_SCENARIO_EXECUTION_CALLBACK_ENABLED=true`，在测试群启动一个两 Agent 晨会。
6. 验证 Run 回写、IM 顺序、审批、revision 替换和取消后，再恢复调度器。
7. 最后开放 `business_daily`、自然语言 Gateway 和更大群范围。

服务发布顺序不能倒置：如果 Dispatcher 先开启回写，而旧 Scenario Service 没有 execution-events 接口，
回调会失败并导致 Scenario 派发重试。

## 6. 验收步骤

### 6.1 健康和鉴权

```powershell
$headers = @{ Authorization = "Bearer $env:GM_SCENARIO_API_BEARER_TOKEN" }
Invoke-RestMethod http://127.0.0.1:3050/health
Invoke-RestMethod http://127.0.0.1:3050/api/v1/scenario-definitions -Headers $headers
Invoke-RestMethod http://127.0.0.1:3040/health
```

Scenario 健康响应应显示：

```json
{
  "phase": "scenario-execution-closed-loop-v2",
  "intentIntegration": false,
  "executionIntegration": true
}
```

### 6.2 一次运行

1. 用 `POST /api/v1/scenario-runs` 启动包含两个合资格 Agent 的晨会。
2. 确认响应的执行图为两个汇报节点加一个汇总节点。
3. 确认群内先出现两条 `synthetic=true` 的“收到，正在汇总”。
4. 节点完成后查询 Run，确认 `executionStatus=completed`、参与者 report 和 summary 已保存。
5. 查询 `/execution-events`，确认 queued、running、completed 使用不同稳定事件 ID。
6. 原样重放启动请求，确认 `duplicate=true`，没有新增 Execution 或 IM 消息。

### 6.3 控制与审批

- `approvalMode=before_publish`：审批前不应出现 Agent 真实结果；approve 后逐人结果和汇总各发布一次。
- `extend-deadline`/`amend`：应产生新 execution ID，旧 ID 出现在 `supersededExecutionIds`。
- `cancel`：Execution Core 收到取消，Run 和 Dispatcher 最终都显示 `cancelled`。
- 定时任务：两个 runner 同时 tick 同一 occurrence，只能有一个 `firedCount=1`。

### 6.4 自动回归

```powershell
python -m pytest -q `
  tests/test_scenario_api.py `
  tests/test_scenario_service.py `
  tests/test_scenario_phase_two.py `
  tests/test_scenario_execution_integration.py `
  tests/test_special_scenario_gateway.py `
  tests/test_task_dispatcher.py `
  tests/test_outbox_relay.py
```

## 7. 观测与告警

- Scenario `/health.metrics`：关注 `executionEventsApplied`、`executionEventDuplicates`、
  `terminalExecutions`、`approvedPublications`。
- Scenario `/health.scheduler`：关注 `lastError`、`claimedCount`、`refreshedMemberRuns`。
- Dispatcher `/health.metrics`：关注 `scenarioCallbacks`、`failures` 和 `retries`。
- 告警条件建议包括：Execution 已终态但 Run 长时间非终态、callback 连续失败、同 occurrence 出现多个
  Run、审批后 `publicationOutboxIds` 为空。

## 8. 兼容与剩余边界

- `scenario_outbox` 的 participant/synthesis/publish 回调继续保留，但只能作为旧链路兼容消费者。
- v2 主路径必须只消费共享主 `task` Outbox，不能同时执行兼容逐 Agent 命令。
- Scenario 业务库仍是 SQLite；多主机各自本地文件不具备分布式一致性。
- `business_daily` 只排除周末，未接法定/企业节假日日历。
- `evidenceRefs` 当前只提示是否提供，不验证对象真实性或访问权限。
- Execution Core 的进程级节点失败是否能 all-settled，仍取决于现有引擎语义。
- 当前没有专用 Scenario WebUI，主干需提供触发、进度、审批和控制界面。
