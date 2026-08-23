# 特殊场景 API 与事件契约

本文档以 `gmagent/scenarios/api.py`、`contracts.py`、`execution.py` 和当前 Task Dispatcher 实现为准。
主干 IM 的集成方式、安全边界和上线顺序见
[特殊场景模块独立接入主干 IM 指南](special-scenario-standalone-im-integration.md)。
自然语言前置路由、LLM 调用预算和仲裁规则见
[SpecialScenarioGateway 统一前置路由设计](special-scenario-gateway-routing.md)。
从旧版执行适配升级到当前闭环版本时，按
[特殊场景执行闭环 v2 升级指南](special-scenario-execution-v2-upgrade.md) 操作。

## 1. 基本约定

### 1.1 服务地址

| 服务 | 开发 Base URL | OpenAPI |
| --- | --- | --- |
| Scenario Service | `http://127.0.0.1:3050` | `/docs` |
| Task Dispatcher | `http://127.0.0.1:3040` | `/docs` |
| GM 主 API/Outbox | `http://127.0.0.1:3030` | `/docs` |
| Execution Core | `http://127.0.0.1:8766` | 由 Execution Core 提供 |

Scenario Service 是独立 FastAPI 应用，没有注册到主 GM API。所有 JSON 业务字段使用 camelCase；时间
使用带时区的 ISO 8601，例如 `2026-08-21T09:00:00+08:00`。时区名使用 IANA 标识，例如
`Asia/Shanghai`。

### 1.2 认证

设置 `GM_SCENARIO_API_BEARER_TOKEN` 后，Scenario Service 会保护所有 `/api/v1/*` 接口，调用方必须
携带 `Authorization: Bearer <token>`；`/health` 和 OpenAPI 文档仍可用于内部探针。Task Dispatcher 和
`HTTPScenarioCommandClient` 会读取同一个变量。生产仍建议叠加内网 Gateway 或 mTLS。

下文 `requester`/`actor` 是业务授权数据，不是网络身份凭证。服务端应从已认证身份构造这些字段，不能
信任浏览器自行提交的角色或 `decisionAuthority`。

### 1.3 场景类型

```text
meeting.daily_standup
report.daily_project_status
report.weekly_project_status
```

### 1.4 生产主路径和兼容路径

主干新接入应使用：

```text
POST /api/v1/scenario-runs
  -> 主 Outbox: gm.scenario.execution.requested
  -> Task Dispatcher
  -> Execution Core
  -> Scenario API: execution-events（状态、节点结果和终态回写）
  -> 主 Outbox: gm.collaboration.requested
  -> IM Relay
```

`/api/v1/scenario-outbox`、`participant-results`、`synthesis-result` 和 `publish-result` 是早期阶段保留的
业务编排回调接口。启用持久化执行图后，不要再消费 `scenario_outbox` 的逐 Agent 执行命令。

## 2. API 总览

主 GM API `:3030` 另提供以下前置路由观测接口；它们不属于独立 Scenario Service：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/special-scenarios/modules` | 查看建群、晨会、日报、周报等已注册模块 |
| GET | `/api/v1/special-scenarios/gateway` | 查看规则 claim、紧凑 LLM 精判、命中、歧义和通用意图回退计数 |
| GET | `/api/v1/special-scenarios/instances/{id}?scenarioType=...` | 查询统一场景实例投影 |

普通 IM 消息通过 `POST /api/v1/im/events` 进入时，先经过 Gateway；未命中才调用当前主干的通用意图
识别。Gateway 命中固定 SOP 后，才使用下列 Scenario Service 接口。

### 2.1 主干 IM 必接接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康、隔离与执行桥接状态 |
| POST | `/api/v1/scenario-runs` | 人工启动一次场景，自动投递持久化执行图 |
| GET | `/api/v1/scenario-runs` | 按群/状态查询运行 |
| GET | `/api/v1/scenario-runs/{runId}` | 查询单次运行和冻结计划 |
| GET | `/api/v1/scenario-runs/{runId}/execution-events` | 查询持久化执行回写事件 |
| POST | `/api/v1/scenario-runs/{runId}/execution-events` | Dispatcher 幂等回写执行快照 |
| POST | `/api/v1/scenario-schedules` | 创建每日/每周计划 |
| GET | `/api/v1/scenario-schedules` | 查询计划 |
| GET | `/api/v1/scenario-schedules/{scheduleId}` | 查询单个计划 |
| POST | `/api/v1/scenario-schedules/{scheduleId}/control` | 暂停、恢复或取消计划 |

### 2.2 运维和 SOP 管理接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/v1/scenario-definitions` | 已安装定义、版本、SHA 和状态 |
| POST | `/api/v1/scenario-definitions/validate` | 只读验证 SOP 定义 |
| POST | `/api/v1/scenario-definitions/install` | 安装不可变定义版本 |
| POST | `/api/v1/scenario-deployments` | 激活或灰度版本 |
| POST | `/api/v1/scenario-deployments/rollback` | 回滚作用域绑定 |
| GET | `/api/v1/scenario-bindings` | 查询租户/群版本绑定 |
| POST | `/api/v1/scenario-runs/{runId}/dispatch` | 运维幂等补发当前运行执行图 |
| POST | `/api/v1/scenario-scheduler/tick` | 手工执行一次到期扫描 |

`dispatch` 是运维恢复接口。运行 revision 或图 SHA 变化时会产生新的执行身份，不应作为普通用户的
“重试”按钮。业务改期或修改策略应使用控制接口，它们会发布显式 revision 事件。

### 2.3 业务控制和兼容回调接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/scenario-runs/{runId}/participant-results` | 兼容：回写单 Agent 结构化汇报 |
| POST | `/api/v1/scenario-runs/{runId}/sweep` | 兼容：收敛超时参与者 |
| POST | `/api/v1/scenario-runs/{runId}/synthesis-result` | 兼容：回写汇总 |
| POST | `/api/v1/scenario-runs/{runId}/approval-decision` | 业务层批准/拒绝发布 |
| POST | `/api/v1/scenario-runs/{runId}/amend` | 修改可变业务策略并增加 revision |
| POST | `/api/v1/scenario-runs/{runId}/publish-result` | 兼容：回写 IM 发布结果 |
| POST | `/api/v1/scenario-runs/{runId}/extend-deadline` | 延长业务截止时间 |
| POST | `/api/v1/scenario-runs/{runId}/cancel` | 取消业务运行 |
| GET | `/api/v1/scenario-outbox` | 查询兼容业务 Outbox |
| POST | `/api/v1/scenario-outbox/{commandId}/ack` | 确认兼容命令 |

装配执行桥后，`amend` 和 `extend-deadline` 会取消旧 Execution 并提交当前 revision 的新图；`cancel`
会向 Dispatcher 发布取消事件，并调用 Execution Core 的取消接口。所有控制事件均使用稳定幂等键。

## 3. 健康接口

### GET `/health`

响应：

```json
{
  "ok": true,
  "service": "gm-scenario-sop-service",
  "phase": "scenario-execution-closed-loop-v2",
  "intentIntegration": false,
  "executionIntegration": true,
  "scheduler": {
    "enabled": true,
    "instanceId": "scenario-host-1234",
    "metrics": {"claimedCount": 0, "refreshedMemberRuns": 0}
  },
  "metrics": {"runsStarted": 0, "executionEventsApplied": 0}
}
```

接入验收要求：

- `intentIntegration=false`：该服务没有接入意图管线；
- `executionIntegration=true`：已装配主集成 Outbox 桥；
- `scheduler.enabled` 与部署规划一致。

`GET /` 返回服务名和常用入口。

## 4. 启动一次场景

### POST `/api/v1/scenario-runs`

成功状态码：`201 Created`。

### 4.1 完整请求示例

```json
{
  "schemaVersion": "1.0",
  "eventId": "im-interaction-20260821-001",
  "tenantId": "tenant-a",
  "groupKey": "tenant-a:feishu:group-001",
  "sourceMessageId": "msg-20260821-001",
  "requester": {
    "id": "user-pm-001",
    "displayName": "项目负责人",
    "actorType": "human",
    "roles": ["project_owner", "meeting_host"],
    "decisionAuthority": false
  },
  "scenarioType": "meeting.daily_standup",
  "action": "start",
  "parameters": {
    "project": {
      "id": "project-screen-v1",
      "name": "屏幕项目 V1",
      "raw": "屏幕项目"
    },
    "timeWindow": {
      "start": "2026-08-20T09:00:00+08:00",
      "end": "2026-08-21T09:00:00+08:00",
      "timezone": "Asia/Shanghai",
      "raw": "过去 24 小时"
    },
    "participantScope": "all_active_group_agents",
    "reportTimeoutSeconds": 300,
    "minimumSuccessRatio": 0.6,
    "presentationMode": "individual_then_summary",
    "reportMinChars": 60,
    "reportMaxChars": 300,
    "coordinatorAgentId": "agent-coordinator",
    "publishSummary": true,
    "approvalMode": "none"
  },
  "groupMembers": [
    {
      "id": "user-pm-001",
      "displayName": "项目负责人",
      "actorType": "human",
      "roles": ["project_owner"],
      "enabled": true,
      "metadata": {}
    },
    {
      "id": "agent-coordinator",
      "displayName": "CoordinatorAgent",
      "actorType": "agent",
      "roles": ["delivery_coordinator"],
      "enabled": true,
      "metadata": {
        "projectIds": ["project-screen-v1"],
        "execution": {
          "backend": "hermes",
          "agent_key": "coordinator",
          "agent_name": "CoordinatorAgent",
          "context_policy": "provided_context_only",
          "runtime_profile": "hermes_oneshot",
          "execution_mode": "hermes_oneshot",
          "artifact_transfer_mode": "inline",
          "timeout_seconds": 900
        }
      }
    },
    {
      "id": "agent-backend",
      "displayName": "BackendAgent",
      "actorType": "agent",
      "roles": ["developer"],
      "enabled": true,
      "metadata": {
        "projectIds": ["project-screen-v1"],
        "execution": {
          "backend": "hermes",
          "agent_key": "backend",
          "agent_name": "BackendAgent"
        }
      }
    }
  ],
  "idempotencyKey": "tenant-a:group-001:im-interaction-20260821-001:standup",
  "occurredAt": "2026-08-21T09:00:00+08:00",
  "triggerSource": "human"
}
```

### 4.2 顶层字段

| 字段 | 必填 | 约束/含义 |
| --- | --- | --- |
| `schemaVersion` | 否 | 固定 `1.0` |
| `eventId` | 是 | 调用事件稳定 ID |
| `tenantId` | 否 | 默认 `default`；生产必须由服务端填充 |
| `groupKey` | 是 | 主干 IM 群稳定键，也是出站路由键 |
| `sourceMessageId` | 是 | 原消息或交互 ID |
| `requester` | 是 | 有权人类，见下文 |
| `scenarioType` | 是 | 三种内置类型之一 |
| `action` | 否 | 固定 `start` |
| `parameters` | 是 | 项目、时间窗和展示策略 |
| `groupMembers` | 是 | 当次实时群成员快照 |
| `idempotencyKey` | 否 | 强烈建议显式传入并跨重试复用 |
| `occurredAt` | 否 | 默认当前时间，必须带时区 |
| `triggerSource` | 否 | 人工请求固定 `human` |
| `scheduleId`/`scheduledFor` | 否 | 只允许内部计划触发使用 |

人工调用不能携带 `scheduleId`/`scheduledFor`。计划触发必须同时携带这两个字段；通常由 Scenario
调度器生成，主干不应手工伪造。

### 4.3 `requester`/`actor`

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `id` | 是 | 稳定用户 ID |
| `displayName` | 是 | 显示名 |
| `actorType` | 否 | 启动场景必须为 `human` |
| `roles` | 否 | 可信业务角色数组 |
| `decisionAuthority` | 否 | 是否拥有跨角色决策权限，默认 `false` |

晨会允许角色：`decision_maker`、`project_owner`、`meeting_host`、`delivery_owner`。日报/周报允许
`decision_maker`、`project_owner`、`delivery_owner`。`decisionAuthority=true` 可通过业务授权校验，
但只能由可信后端填写。

### 4.4 `parameters`

| 字段 | 默认 | 约束/含义 |
| --- | --- | --- |
| `project` | 无 | `{id,name,raw?}`，`id/name` 非空 |
| `timeWindow` | 无 | `{start,end,timezone,raw?}`；`end > start`，时间带时区 |
| `participantScope` | `all_active_group_agents` | `all_active_group_agents`、`project_agents`、`selected_agents` 或 `role_filtered_agents` |
| `participantIds` | `[]` | `selected_agents` 必填；稳定 Agent ID 数组 |
| `participantRoles` | `[]` | `role_filtered_agents` 必填；命中任一角色即可 |
| `excludedParticipantIds` | `[]` | 在上述范围选择后显式排除；不能与 `participantIds` 重叠 |
| `reportDeadline` | `occurredAt + reportTimeoutSeconds` | 可选，必须晚于 `occurredAt` |
| `reportTimeoutSeconds` | `300` | `30..86400` |
| `minimumSuccessRatio` | `0.6` | `0..1` |
| `presentationMode` | `individual_then_summary` | 或 `summary_only` |
| `reportMinChars` | `60` | `1..2000` |
| `reportMaxChars` | `300` | `20..2000`，且不小于最小值 |
| `coordinatorAgentId` | 自动选择 | 必须是合资格 Agent |
| `publishSummary` | `true` | 是否发布最终汇总 |
| `approvalMode` | `none` | 或 `before_publish`；后者会缓存真实结果，批准后一次性幂等发布 |

`summary_only` 不发布逐 Agent 真实汇报，但仍会发布最终汇总；`publishSummary=false` 只关闭最终汇总，
不会自动关闭 `individual_then_summary` 下的逐 Agent 汇报。

### 4.5 `groupMembers`

成员字段：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `id` | 是 | 稳定成员 ID；数组内不能重复 |
| `displayName` | 是 | 显示名 |
| `actorType` | 否 | `human`、`agent` 或 `system` |
| `roles` | 否 | 角色数组 |
| `enabled` | 否 | 默认 `true` |
| `metadata` | 否 | Agent 执行、项目授权和报告开关 |

Agent 资格判断使用：

```text
metadata.execution.backend    必须非空
metadata.reporting.enabled    显式 false 时排除
metadata.enabled              显式 false 时排除
metadata.projectIds/project_ids 非空时必须包含 project.id
```

被排除成员出现在响应 `run.excludedMembers`，`reason` 可能为：

```text
agent_disabled
reporting_disabled
missing_execution_backend
project_access_not_granted
not_selected
role_not_selected
explicitly_excluded
project_membership_not_declared
```

`project_agents` 使用既有 `metadata.projectIds/project_ids` 授权过滤；`selected_agents` 中不存在于群成员
快照的 ID 会导致 HTTP 422，避免拼写错误被静默忽略。自然语言触发中明确 `@Agent` 时，Gateway 会把
提及对象转换为 `selected_agents + participantIds`。

没有任何合资格 Agent 时返回 HTTP 422 `scenario_binding_failed`。

### 4.6 响应

响应顶层：

```json
{
  "duplicate": false,
  "run": {
    "id": "scenario_run_...",
    "groupKey": "tenant-a:feishu:group-001",
    "scenarioType": "meeting.daily_standup",
    "status": "collecting",
    "revision": 1,
    "executionId": null,
    "executionStatus": null,
    "executionProgress": null,
    "supersededExecutionIds": [],
    "participants": [],
    "excludedMembers": [],
    "coordinatorAgentId": "agent-coordinator",
    "sopVersion": "1.0.0",
    "sopSha256": "...",
    "plan": {"id": "scenario_plan_...", "graphSha256": "..."}
  },
  "emittedCommandIds": ["..."],
  "executionDispatchOutboxId": "...",
  "executionPlan": {
    "id": "scenario_execution_plan_...",
    "graphSha256": "...",
    "graph": {
      "graph_type": "dag",
      "start": ["report_agent-backend_...", "report_agent-coordinator_..."],
      "nodes": []
    }
  }
}
```

关键语义：

- `emittedCommandIds` 属于兼容 `scenario_outbox`，生产主链路不要再次执行；
- `executionDispatchOutboxId` 非空表示预编译 DAG 已写入主 `task` Outbox；
- `executionPlan.graph.nodes` 数量应为合资格 Agent 数 `N + 1`；
- `executionPlan.graph.metadata.planning_strategy=sop_compiled`；
- `executionPlan.graph.metadata.topology_policy=locked`；
- `duplicate=true` 表示返回的是已有幂等运行。
- Dispatcher 首次回写后，Run 会记录 `executionId`、`executionStatus`、`executionProgress`、
  `executionDispatchId` 和最后事件时间；节点完成后同步更新 `participants`、`summaryMarkdown` 和终态。

## 5. 运行查询和补发

### GET `/api/v1/scenario-runs`

查询参数：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `groupKey` | 无 | 按群筛选 |
| `status` | 无 | 按业务运行状态筛选 |
| `limit` | `100` | `1..500` |

响应：`{"items": [ScenarioRun, ...]}`。

业务运行状态：

```text
collecting | synthesizing | awaiting_approval | publishing
completed | partial_completed | blocked | failed | cancelled | rejected
```

### GET `/api/v1/scenario-runs/{runId}`

返回完整 `ScenarioRun`，包含参与者快照、排除原因、业务控制计划、SOP SHA、revision 和业务状态。
执行闭环字段还包括 `executionId`、`supersededExecutionIds`、`executionStatus`、`executionProgress`、
`executionStartedAt`、`executionCompletedAt`、`lastExecutionEventId` 和 `publicationOutboxIds`。

### GET/POST `/api/v1/scenario-runs/{runId}/execution-events`

GET 返回按接收顺序保存的执行事件，`limit=1..2000`。POST 仅供受信任的 Task Dispatcher 使用：

```json
{
  "schemaVersion": "1.0",
  "eventId": "scenario-execution-snapshot-sha256",
  "group": {"groupKey": "tenant-a:feishu:group-001"},
  "scenarioRunId": "scenario_run_...",
  "executionId": "execution-id",
  "status": "running",
  "progress": 0.5,
  "result": null,
  "nodeResults": {
    "report_agent-backend_...": {
      "status": "reported",
      "content": "已完成接口联调，正在补充回归测试。",
      "evidenceRefs": ["task://123"]
    }
  },
  "error": null,
  "actor": "task-execution-dispatcher",
  "occurredAt": "2026-08-21T09:03:00+08:00",
  "metadata": {"dispatchId": "dispatch-id"}
}
```

状态允许 `queued | running | completed | failed | cancelled | blocked`。`eventId` 全局幂等；重复请求返回
`duplicate=true`。当前 Execution 被 revision 替换时，首个新事件的 `metadata.replacesExecutionId` 指向
旧 ID；旧 Execution 的迟到事件不会覆盖新运行快照。

### POST `/api/v1/scenario-runs/{runId}/dispatch`

无请求体。幂等发布该运行当前 revision 的执行图，响应：

```json
{
  "scenarioRunId": "scenario_run_...",
  "executionDispatchOutboxId": "outbox_...",
  "executionPlan": {}
}
```

仅供运维修复“运行已创建但执行事件未写入”场景。主干普通重试应重放原始 `POST /scenario-runs`，
不要直接调用此接口。

## 6. 定时计划

### POST `/api/v1/scenario-schedules`

成功状态码：`201 Created`。

```json
{
  "schemaVersion": "1.0",
  "eventId": "schedule-create-001",
  "tenantId": "tenant-a",
  "groupKey": "tenant-a:feishu:group-001",
  "requester": {
    "id": "user-pm-001",
    "displayName": "项目负责人",
    "actorType": "human",
    "roles": ["project_owner"],
    "decisionAuthority": false
  },
  "scenarioType": "report.daily_project_status",
  "parameters": {
    "project": {"id": "project-screen-v1", "name": "屏幕项目 V1"},
    "participantScope": "role_filtered_agents",
    "participantRoles": ["developer"],
    "excludedParticipantIds": ["agent-on-leave"],
    "reportTimeoutSeconds": 600,
    "minimumSuccessRatio": 0.6,
    "presentationMode": "summary_only",
    "reportMinChars": 60,
    "reportMaxChars": 300,
    "publishSummary": true,
    "approvalMode": "none"
  },
  "recurrence": {
    "cadence": "business_daily",
    "localTime": "18:00",
    "timezone": "Asia/Shanghai",
    "daysOfWeek": [],
    "windowPolicy": "previous_business_day"
  },
  "groupMembers": [],
  "idempotencyKey": "tenant-a:group-001:daily-status:v1",
  "startsAt": "2026-08-22T00:00:00+08:00",
  "endsAt": "2026-12-31T23:59:59+08:00",
  "occurredAt": "2026-08-21T10:00:00+08:00"
}
```

`groupMembers` 应传与人工启动相同的成员结构。示例为突出计划字段而省略内容，实际没有可执行 Agent 时，
计划触发会绑定失败。

递归约束：

| 场景 | `cadence` | `daysOfWeek` | `windowPolicy` |
| --- | --- | --- | --- |
| 晨会/日报 | `daily` | 必须为空 | `previous_calendar_day` |
| 工作日晨会/日报 | `business_daily` | 必须为空 | `previous_business_day` |
| 周报 | `weekly` | 至少一个 `0..6`，周一为 `0` | `previous_calendar_week` |

`localTime` 使用 `HH:mm`。服务停机跨过多个周期时采用 latest-only misfire，只补最近一次，不制造历史
运行风暴。独立服务装配主 IntegrationStore 后，每次触发会按 `tenantId + groupKey` 刷新主干实时成员；
查不到群时回退到计划快照。每个 `scheduleId + scheduledFor` 通过持久化 occurrence lease 抢占，避免
多个 runner 对同一业务库重复触发。`business_daily` 只处理周一至周五，尚不识别法定节假日。

### GET `/api/v1/scenario-schedules`

查询参数：`tenantId`、`groupKey`、`status`、`limit=1..500`。响应：
`{"items": [ScenarioSchedule, ...]}`。

计划状态：`active | paused | cancelled | expired`。

### GET `/api/v1/scenario-schedules/{scheduleId}`

返回单个计划，包括 `nextFireAt`、`lastFireAt`、`lastRunId` 和 `revision`。

### POST `/api/v1/scenario-schedules/{scheduleId}/control`

```json
{
  "eventId": "schedule-control-001",
  "actor": {
    "id": "user-pm-001",
    "displayName": "项目负责人",
    "actorType": "human",
    "roles": ["project_owner"]
  },
  "action": "pause",
  "expectedRevision": 1,
  "reason": "节假日暂停",
  "occurredAt": "2026-08-21T10:30:00+08:00"
}
```

`action` 为 `pause | resume | cancel`。`expectedRevision` 不匹配返回 409。

### POST `/api/v1/scenario-scheduler/tick`

```json
{
  "now": "2026-08-22T18:00:01+08:00",
  "limit": 100
}
```

供测试和运维扫描到期计划。正常部署由嵌入式 runner 自动调用。响应额外包含 `claimedCount` 和
`refreshedMemberRuns`，可用于判断租约竞争和成员刷新是否生效。

## 7. 主 Outbox 执行事件

Scenario Service 向共享主集成库写入：

```text
channel   = task
eventType = gm.scenario.execution.requested
```

概念性 payload：

```json
{
  "schemaVersion": "1.0",
  "group": {
    "tenantId": "tenant-a",
    "groupKey": "tenant-a:feishu:group-001",
    "members": []
  },
  "scenarioRun": {
    "id": "scenario_run_...",
    "revision": 1,
    "scenarioType": "meeting.daily_standup",
    "sopId": "meeting.daily_standup",
    "sopVersion": "1.0.0",
    "sopSha256": "...",
    "sourceMessageId": "msg-...",
    "project": {"id": "project-screen-v1", "name": "屏幕项目 V1"}
  },
  "scenarioPlan": {
    "id": "scenario_execution_plan_...",
    "graphSha256": "...",
    "graph": {}
  },
  "dispatchPolicy": {
    "autoSubmit": true,
    "planningMode": "precompiled_sop"
  }
}
```

Dispatcher 对此事件不会调用 `/task-decompositions`，而是验证图契约、图 SHA、SOP 快照、参与者映射和
锁定拓扑后直接调用 Execution Core `POST /api/tasks`。

Scenario Service 和 Dispatcher 必须共享 `GM_AGENT_DATABASE_URL` 或本机同一个
`GM_AGENT_DB_PATH`。

控制面还会在同一 `task` Outbox 发布：

```text
gm.scenario.execution.revision-requested  # amend / extend-deadline
gm.scenario.execution.cancel-requested    # cancel
```

revision 事件包含重新编译后的锁定 SOP 图、`replacesExecutionId` 和原因；Dispatcher 先取消旧执行，再
以新 graph SHA 提交新 Execution，并把旧 dispatch 标记为已替换。cancel 事件按目标 execution ID 调用
`POST /api/tasks/{executionId}/cancel`。重复控制事件不会产生第二次有效提交。

Dispatcher 对每次有意义的 queued/running/terminal 快照调用 Scenario Service 的
`POST /execution-events`。配置项：

```dotenv
GM_SCENARIO_API_BASE=http://scenario-service:3050
GM_SCENARIO_API_BEARER_TOKEN=<shared-secret>
GM_SCENARIO_EXECUTION_CALLBACK_ENABLED=true
```

## 8. Dispatcher 运维 API

### GET `/health`

返回 worker 存活、目标服务配置、累计指标；不健康时状态码 `503`。

### GET `/api/v1/dispatches`

查询参数：

| 参数 | 说明 |
| --- | --- |
| `status` | 派发状态筛选 |
| `groupKey` | 群筛选 |
| `limit` | `1..500`，默认 `100` |

### GET `/api/v1/dispatches/{dispatchId}`

返回接收事件、预编译计划、图 SHA、来源 revision、提交幂等键、Execution ID、租约、重试和错误。排障
时先通过 `groupKey` 找到 dispatch，再用 Execution ID 查询 Execution Core。

## 9. IM Relay Webhook 契约

主 Outbox IM 项：

```text
channel   = im
eventType = gm.collaboration.requested
```

Relay 请求头：

```text
Idempotency-Key: <outbox-id>
X-GM-Outbox-ID: <outbox-id>
X-GM-Event-Type: gm.collaboration.requested
X-GM-Group-Key: <groupKey>
X-GM-Delivery-Attempt: <attempt>
Authorization: Bearer <token>   # 配置后存在
```

请求体：

```json
{
  "schemaVersion": "1.0",
  "id": "outbox-id",
  "idempotencyKey": "outbox-id",
  "channel": "im",
  "eventType": "gm.collaboration.requested",
  "groupKey": "tenant-a:feishu:group-001",
  "payload": {},
  "delivery": {
    "attempt": 1,
    "createdAt": "...",
    "claimedAt": "...",
    "leaseUntil": "..."
  }
}
```

### 9.1 接收提示 payload

```json
{
  "schemaVersion": "1.0",
  "group": {},
  "mode": "group_message",
  "content": "BackendAgent：收到，正在汇总屏幕项目 V1 在指定时间段内的工作进展。",
  "actor": {
    "id": "agent-backend",
    "displayName": "BackendAgent",
    "actorType": "agent"
  },
  "synthetic": true,
  "source": "execution_status",
  "sourceExecutionId": "execution-id",
  "sourceScenarioRunId": "scenario-run-id",
  "sourceNodeId": "report-node-id",
  "executionStatus": "queued",
  "reasonCodes": ["scenario_started", "execution_status_projection"],
  "metadata": {
    "synthetic": true,
    "source": "execution_status",
    "dispatchId": "dispatch-id"
  }
}
```

### 9.2 Agent 真实汇报 payload

```json
{
  "schemaVersion": "1.0",
  "group": {},
  "mode": "group_message",
  "content": "BackendAgent：昨天完成登录异常修复，目前在补充并发测试，暂无阻塞。",
  "actor": {
    "id": "agent-backend",
    "displayName": "BackendAgent",
    "actorType": "agent"
  },
  "synthetic": false,
  "agentGenerated": true,
  "projected": true,
  "source": "execution_result",
  "sourceExecutionId": "execution-id",
  "sourceScenarioRunId": "scenario-run-id",
  "sourceNodeId": "report-node-id",
  "reportStatus": "reported",
  "evidenceRefs": ["task://login-fix-123"],
  "signals": {
    "blockers": [],
    "risks": [],
    "decisionsNeeded": []
  },
  "metadata": {
    "synthetic": false,
    "source": "execution_result",
    "dispatchId": "dispatch-id",
    "originalChars": 45,
    "publishedChars": 45,
    "contentTruncated": false,
    "lengthBelowMinimum": true,
    "qualityStatus": "warning",
    "qualityIssues": ["content_below_minimum"]
  }
}
```

投影器接受 `reported | no_activity | failed`。正文超过 `reportMaxChars` 会硬截断并设置
`contentTruncated=true`；短于最小值不会丢弃，只标记 `lengthBelowMinimum=true`。`failed` 由系统
身份发布失败说明，不伪装成 Agent 自主内容。质量检查不会强制 Agent 使用机械化正文结构；当前警告码为
`content_below_minimum`、`content_truncated` 和 `evidence_not_supplied`，同时持久化到参与者 report。

### 9.3 最终汇总 payload

```json
{
  "schemaVersion": "1.0",
  "group": {},
  "mode": "group_message",
  "content": "CoordinatorAgent：\n## 屏幕项目晨会汇总\n...",
  "actor": {
    "id": "agent-coordinator",
    "displayName": "CoordinatorAgent",
    "actorType": "agent"
  },
  "synthetic": false,
  "agentGenerated": true,
  "projected": true,
  "source": "execution_result",
  "sourceExecutionId": "execution-id",
  "sourceScenarioRunId": "scenario-run-id",
  "sourceNodeId": "synthesize",
  "reportStatus": "summary",
  "metadata": {
    "presentationMode": "individual_then_summary"
  }
}
```

Webhook 成功返回任意 `2xx`。`408/425/429/5xx` 会重试；其他 `4xx` 视为不可重试并在达到策略后进入
死信。下游必须按 Outbox ID 去重。

## 10. 兼容业务回调

只有接入旧 `scenario_outbox` 编排方式时才使用本节接口。

### Participant result

`POST /api/v1/scenario-runs/{runId}/participant-results`

```json
{
  "commandId": "command-id",
  "participantId": "agent-backend",
  "status": "reported",
  "report": {
    "schemaVersion": "1.0",
    "noActivity": false,
    "completed": ["完成登录异常修复"],
    "inProgress": ["补充并发测试"],
    "nextActions": ["合并测试分支"],
    "blockers": [],
    "risks": [],
    "decisionsNeeded": [],
    "metrics": [],
    "evidenceRefs": ["task://login-fix-123"]
  },
  "occurredAt": "2026-08-21T09:03:00+08:00"
}
```

`status=failed` 时必须传 `error` 且不能传 `report`；`no_activity` 要求
`report.noActivity=true`。

### Sweep

`POST /api/v1/scenario-runs/{runId}/sweep`

```json
{"now": "2026-08-21T09:06:00+08:00", "force": false}
```

### Synthesis result

`POST /api/v1/scenario-runs/{runId}/synthesis-result`

```json
{
  "commandId": "command-id",
  "summaryMarkdown": "## 晨会汇总\n...",
  "followupSuggestions": ["建议补充压力测试"],
  "occurredAt": "2026-08-21T09:07:00+08:00"
}
```

### Approval decision

`POST /api/v1/scenario-runs/{runId}/approval-decision`

```json
{
  "eventId": "approval-001",
  "commandId": "command-id",
  "actor": {
    "id": "user-pm-001",
    "displayName": "项目负责人",
    "actorType": "human",
    "roles": ["project_owner"]
  },
  "decision": "approve",
  "reason": "同意发布",
  "occurredAt": "2026-08-21T09:08:00+08:00"
}
```

执行闭环模式下，`before_publish` 会先把节点结果和汇总回写到 Run，但不会写 IM Outbox；批准后由同一
执行投影器一次性发布允许展示的逐人汇报与汇总，并把 Outbox ID 保存到 `publicationOutboxIds`。重复
批准不会重复发消息；拒绝则进入 `rejected`。

### Publish result

`POST /api/v1/scenario-runs/{runId}/publish-result`

```json
{
  "commandId": "command-id",
  "success": true,
  "externalMessageIds": ["im-message-id"],
  "occurredAt": "2026-08-21T09:09:00+08:00"
}
```

### Amend / extend / cancel

`POST /api/v1/scenario-runs/{runId}/amend` 可修改
`minimumSuccessRatio`、`presentationMode`、`publishSummary`、`approvalMode`，必须携带
`eventId`、`actor`、`expectedRevision`、`reason`、`occurredAt`，且至少修改一个可变字段。

`POST /api/v1/scenario-runs/{runId}/extend-deadline` 请求字段为 `eventId`、`actor`、
`reportDeadline`、`reason`、`occurredAt`；新截止时间必须晚于事件时间。

`POST /api/v1/scenario-runs/{runId}/cancel` 请求字段为 `eventId`、`actor`、`reason`、
`occurredAt`。

装配执行桥时，前两个接口都会提升 Run revision、重编译图并发布
`gm.scenario.execution.revision-requested`；旧 execution ID 进入 `supersededExecutionIds`。取消接口发布
`gm.scenario.execution.cancel-requested`。未装配执行桥的纯兼容部署仍只产生 Scenario 业务命令。

### Scenario Outbox

`GET /api/v1/scenario-outbox` 查询参数：`runId`、`status`、`eventType`、`limit=1..500`。
状态为 `pending | acknowledged`。

兼容事件包括：

```text
gm.scenario.agent-report.requested
gm.scenario.synthesis.requested
gm.scenario.publish.requested
gm.scenario.approval.requested
gm.scenario.run.amended
gm.scenario.deadline-extended
gm.scenario.run.cancel-requested
```

`POST /api/v1/scenario-outbox/{commandId}/ack` 无请求体，幂等确认命令。

## 11. SOP 定义管理

### Validate

`POST /api/v1/scenario-definitions/validate`

```json
{"definition": {"schemaVersion": "1.0", "id": "...", "version": "..."}}
```

`GET /api/v1/scenario-definitions?includeDisabled=false` 返回已安装定义；`includeDisabled=true` 同时返回
停用定义。每项包含定义正文、`sha256`、`deploymentStatus`、`installedBy` 和 `installedAt`。

### Install

`POST /api/v1/scenario-definitions/install`

```json
{
  "definition": {},
  "actor": {
    "id": "admin-001",
    "displayName": "运维管理员",
    "actorType": "human",
    "roles": ["scenario_admin"]
  },
  "occurredAt": "2026-08-21T10:00:00+08:00"
}
```

相同 `scenarioType + version` 不允许安装不同 SHA 的定义。

### Deploy

`POST /api/v1/scenario-deployments`

字段：`eventId`、`tenantId`、可选 `groupKey`、`scenarioType`、`version`、
`mode=active|canary`、`canaryPercent`、`actor`、`occurredAt`。`active` 要求百分比为 `0`；
`canary` 要求 `1..100`。

### Rollback

`POST /api/v1/scenario-deployments/rollback`

字段：`eventId`、`tenantId`、可选 `groupKey`、`scenarioType`、`targetVersion`、`actor`、
`reason`、`occurredAt`。

### Binding query

`GET /api/v1/scenario-bindings?tenantId=tenant-a`。版本选择优先级：

```text
群绑定 > 租户默认绑定 > 内置默认版本
```

## 12. 当前边界

- Scenario 业务库仍为 SQLite。occurrence lease 能避免共享同一 DB 文件的多 runner 重复执行，但多主机
  各自使用本地 SQLite 文件时不构成分布式一致性；生产建议单写实例或把业务库迁移到共享存储；
- `business_daily` 仅排除周末，尚未接入国家/企业节假日日历；
- 执行输入不自动包含任务清单、聊天历史、项目文档和代码事实；
- `evidenceRefs` 当前只做存在性提示，不校验证据对象是否真实存在、调用 Agent 是否有权限读取；
- 领域结果 `status=failed` 可参与收敛，但执行后端/进程级失败的 all-settled 行为依赖当前 Execution Core；
- 当前仓库没有专用 Scenario WebUI，主干需自行实现触发、进度、审批和控制界面；
- `scenario_outbox` 兼容链路和主 `task` Outbox 链路不能同时作为执行消费者。

## 13. 错误、幂等和重试

Scenario 业务错误：

```json
{
  "detail": {
    "code": "scenario_binding_failed",
    "message": "...",
    "issues": ["..."]
  }
}
```

| HTTP | `detail.code` | 含义 |
| ---: | --- | --- |
| `401` | `scenario_api_unauthorized` | 配置 Bearer 后缺少或提供了错误凭证 |
| `403` | `scenario_not_authorized` | 发起人不是人类或无权启动/控制 |
| `404` | `scenario_not_found` | Run、Schedule、Definition 或命令不存在 |
| `409` | `scenario_conflict` | 幂等键载荷冲突、版本冲突等 |
| `409` | `scenario_state_conflict` | 当前业务状态不允许操作 |
| `422` | `scenario_binding_failed` | 无合资格 Agent、协调者无效等 |
| `422` | FastAPI validation detail | 字段、范围、时区或额外字段不合法 |

请求模型多为 `extra=forbid`，不要传未定义字段。

推荐重试规则：

- 连接错误、超时、`429`、`5xx`：用相同幂等键指数退避重试；
- `409`：先比较原请求与当前 Run，不能通过换键掩盖冲突；
- `403/422`：修正身份/请求/Agent 注册数据后发起新的业务事件；
- Webhook 重试：以 Outbox ID 去重后返回 `2xx`。

## 14. 最小冒烟测试

1. 启动 Execution Core、Scenario Service、Dispatcher 和测试 Webhook Relay；
2. 确认 Scenario `/health` 的 `executionIntegration=true`；
3. 用两个有 `metadata.execution.backend` 的 Agent 调用 `POST /scenario-runs`；
4. 确认响应 `executionDispatchOutboxId` 非空，执行图有三个节点；
5. 在 Dispatcher `/api/v1/dispatches?groupKey=...` 找到 Scenario 派发；
6. 确认 IM Webhook 收到两条 `synthetic=true` 接收提示；
7. Execution Core 节点完成后，确认逐人结果和 `synthesize` 汇总各只投递一次，Run 的 participants、
   summary、executionStatus 和业务终态同步更新；
8. 原样重放启动请求，确认 `duplicate=true` 且没有新增执行和 IM 消息；
9. 分别验证 `before_publish`、改期重建执行和运行中取消，确认审批前无真实结果、旧执行被替换、取消状态
   能回写 Scenario Run。
