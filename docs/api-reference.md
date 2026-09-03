# GM Agent API 接口参考

本文档以当前 FastAPI 实现为准，覆盖外部微服务 API、事件结构、状态枚举、错误码和 WebUI 兼容 API。

特殊场景 SOP 是默认运行在 `3050` 的独立服务，不注册到本页所述的主 `3030` API，也不依赖意图
识别模块。主干 IM 的独立接入方式见
[特殊场景模块独立接入主干 IM 指南](special-scenario-standalone-im-integration.md)，完整 Scenario HTTP、
调度、执行事件和 IM 投影契约见
[特殊场景 API 与事件契约](special-scenario-api-reference.md)。

## 1. 基本约定

### 1.1 地址、编码和时间

本地 Base URL：

```text
http://127.0.0.1:3030
```

生产接口前缀为 `/api/v1`。请求和响应使用 `application/json; charset=utf-8`。时间字段使用 ISO 8601，
建议包含时区，例如 `2026-07-15T10:20:31+08:00`。

外部 v1 API 使用 camelCase。Pydantic 兼容部分 snake_case 输入，但 connector 应固定使用本文档字段。

### 1.2 认证和安全

当前代码只对 Provisioning/Orchestration 副作用接口提供
`GM_AGENT_ORCHESTRATION_TOKEN` Bearer Token；它是服务间保护，不替代用户、租户和资源级授权。
其余接口仍需要由 API Gateway、反向代理或服务网格提供：

- 服务身份认证或 mTLS
- tenant 访问控制
- 请求大小和频率限制
- `forceMock` 字段剥离（服务在 `GM_AGENT_ENVIRONMENT=production` 时也会返回
  `403 production_mock_disabled`，形成纵深保护）
- 任务回执调用方白名单

### 1.3 错误格式

业务错误通常为：

```json
{"detail": "group_not_found"}
```

请求模型校验失败返回 HTTP 422，`detail` 为 FastAPI 字段错误列表。

## 2. API 总览

### 2.1 外部微服务 API

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/healthz` | 进程健康检查 |
| GET | `/api/v1/service/info` | 服务能力和版本 |
| POST | `/api/v1/groups` | 注册或确保群运行时存在 |
| GET | `/api/v1/groups` | 列出群运行时 |
| GET | `/api/v1/groups/{group_key}/state` | 获取单群完整状态 |
| GET | `/api/v1/groups/{group_key}/processing-overview` | 获取单群异步 job 状态计数 |
| POST | `/api/v1/groups/{group_key}/reset` | 重置单群运行时 |
| DELETE | `/api/v1/groups/{group_key}` | 删除非默认群及其持久化状态 |
| PUT | `/api/v1/groups/{group_key}/context` | 推送 ContextBundle |
| PUT | `/api/v1/groups/{group_key}/members` | 更新群成员和权限 |
| POST | `/api/v1/groups/{group_key}/candidates/{candidate_id}/confirm` | 确认意图轨迹 |
| POST | `/api/v1/groups/{group_key}/candidates/{candidate_id}/reject` | 拒绝意图轨迹 |
| POST | `/api/v1/groups/{group_key}/agent-tasks/{agent_task_id}/confirm` | 人工授权 AgentTask |
| GET | `/api/v1/special-scenarios/modules` | 发现自然语言建群等独立特殊场景模块 |
| GET | `/api/v1/special-scenarios/gateway` | 查询前置规则与紧凑 LLM 精判运行计数 |
| GET | `/api/v1/special-scenarios/instances/{instance_id}` | 查询特殊场景统一实例投影 |
| POST | `/api/v1/group-formations/recommendations` | 一次性只读 Agent 团队推荐 |
| POST | `/api/v1/group-formations` | 创建可多轮调整的建群推荐会话 |
| GET | `/api/v1/group-formations/{session_id}` | 查询会话和可选历史 |
| POST | `/api/v1/group-formations/{session_id}/feedback` | 应用自然语言调整 |
| POST | `/api/v1/group-formations/{session_id}/selection` | 选择当前推荐方案 |
| POST | `/api/v1/group-formations/{session_id}/cancel` | 取消建群推荐会话 |
| POST | `/api/v1/group-formations/{session_id}/restore` | 恢复取消或过期会话 |
| POST | `/api/v1/group-formations/{session_id}/provisioning-plans` | 从已选方案创建受控建群计划 |
| GET | `/api/v1/group-provisioning-plans/{plan_id}` | 查询计划、审批和执行步骤 |
| POST | `/api/v1/group-provisioning-plans/{plan_id}/approve` | 审批计划并可立即执行 |
| POST | `/api/v1/group-provisioning-plans/{plan_id}/execute` | 执行或重试计划 |
| POST | `/api/v1/group-provisioning-plans/{plan_id}/cancel` | 取消未激活计划 |
| GET | `/api/v1/agent-directory` | 查询调用者可见的 Agent 目录摘要 |
| POST | `/api/v1/im/events` | 写入原始 IM 消息事件 |
| GET | `/api/v1/im/events/{receipt_id}` | 查询异步处理 receipt |
| GET | `/api/v1/outbox` | 观察 outbox |
| POST | `/api/v1/outbox/claims` | 原子领取可投递事件 |
| POST | `/api/v1/outbox/{item_id}/lease/renew` | 续期投递租约 |
| POST | `/api/v1/outbox/{item_id}/ack` | 确认投递成功 |
| POST | `/api/v1/outbox/{item_id}/fail` | 记录投递失败 |
| POST | `/api/v1/outbox/{item_id}/replay` | 重放死信事件 |
| GET | `/api/v1/integration/overview` | 获取集成通道统计 |
| POST | `/api/v1/task-events` | 回写任务执行状态 |
| POST | `/api/v1/goal-events` | 回写轻量 Goal 执行状态 |
| POST | `/api/v1/groups/{group_key}/task-decompositions` | 将 AgentTask 或详细任务编译为 MAOS 执行图 |
| POST | `/api/v1/groups/{group_key}/agent-tasks/{agent_task_id}/plan-events` | 幂等回写规划结果并按授权产生 dispatch outbox |

Dispatcher 运维 API 是独立进程，默认 Base URL 为
`http://127.0.0.1:3040`，提供 `/health`、`/api/v1/dispatches` 和
`/api/v1/dispatches/{dispatch_id}`。完整契约见
[Task Execution Dispatcher](task-execution-dispatcher.md)。

Scenario SOP API 是另一个独立进程，默认 Base URL 为 `http://127.0.0.1:3050`。主入口为
`POST /api/v1/scenario-runs`；它直接生成锁定 SOP 执行图并写入共享主 Outbox，不经过旧版意图识别
或通用任务拆解。接口总览与字段见
[特殊场景 API 与事件契约](special-scenario-api-reference.md)。

### 2.2 WebUI 和测评兼容 API

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/state` | 当前群状态 |
| GET | `/api/presets` | 普通预设或黄金样本列表 |
| GET | `/api/preset-messages` | 预设消息和测评契约 |
| GET | `/api/simulator/group-profiles` | 群聊模拟器群设定列表 |
| POST | `/api/simulator/group-profiles/{profile_id}/activate` | 载入模拟群并切换运行时 |
| GET/POST | `/api/models` | 查询或切换模型 |
| POST | `/api/messages` | WebUI 发送单条消息 |
| POST | `/api/scenario-context` | 设置预设成员角色 |
| POST | `/api/candidates/{candidate_id}/confirm` | WebUI 确认轨迹 |
| POST | `/api/candidates/{candidate_id}/reject` | WebUI 拒绝轨迹 |
| POST | `/api/agent-tasks/{agent_task_id}/confirm` | WebUI 授权 AgentTask |
| GET | `/api/task-dispatches?groupKey=...` | WebUI BFF 读取指定群在 Dispatcher 中的持久派发记录；Dispatcher 不可用时返回 `available=false` |
| POST | `/api/demo` | 整段运行一个预设 |
| POST | `/api/reset` | 重置当前群 |
| GET | `/api/evaluation` | 当前单样本评分 |
| GET/POST | `/api/evaluation/batch` | 查询或启动批量测评 |
| GET | `/api/evaluation/batch/{job_id}` | 批量任务详情 |
| POST | `/api/evaluation/batch/{job_id}/cancel` | 取消批量任务 |
| POST | `/api/evaluation/human-action` | 应用黄金集人工动作 |
| GET | `/api/evaluation/task-graph/suite` | 校验并列出任务图黄金集 |
| GET/POST | `/api/evaluation/task-graph/batch` | 查询或启动任务图批量测评 |
| GET | `/api/evaluation/task-graph/batch/{job_id}` | 任务图测评详情 |
| POST | `/api/evaluation/task-graph/batch/{job_id}/cancel` | 取消任务图测评 |

外部系统应使用 `/api/v1`。兼容 API 的行为可能随 WebUI 演进。

### 2.3 页面与静态资源

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/` | 主控制台 |
| GET | `/chat-simulator` | 独立 IM 风格单群模拟器 |
| GET | `/agent-tasks?groupKey=...` | Agent 任务中心；汇总 Candidate、AgentTask、Goal 派发指令和 Dispatcher 实际记录 |
| GET | `/multi-group` | 多群异步并发模拟器 |
| GET | `/{file_name}` | `web/` 下的静态资源兼容路由；API 路由优先匹配 |

## 3. 公共数据结构

### 3.1 群身份和 groupKey

服务使用 `tenantId + platform + groupId` 唯一确定群，并生成确定性的 opaque `groupKey`：

```json
{
  "tenantId": "company-a",
  "platform": "teams",
  "groupId": "group-product-release"
}
```

```text
grp_8db645dd0e1f99cae1af
```

外部系统应保存服务返回值，不解析或自行生成 groupKey。

### 3.2 ActorRef

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | string | 是 | - | 稳定的人类、Agent 或系统 ID |
| `displayName` | string | 是 | - | 当前显示名 |
| `actorType` | enum | 否 | `human` | `human`、`agent`、`system` |
| `roles` | string[] | 否 | `[]` | 角色列表，首项作为主要角色 |
| `metadata` | object | 否 | `{}` | Provider 扩展字段 |

权限示例：

```json
{
  "id": "user_1007",
  "displayName": "Alice",
  "actorType": "human",
  "roles": ["product_owner"],
  "metadata": {"decision_authority": true}
}
```

### 3.3 ConversationRef

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | string | 是 | - | 平台内群 ID |
| `name` | string/null | 否 | `null` | 群显示名 |
| `conversationType` | enum | 否 | `group` | `group` 或 `thread` |
| `threadId` | string/null | 否 | `null` | 子线程 ID |
| `metadata` | object | 否 | `{}` | 会话扩展信息 |

### 3.4 IMMessageContent

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `contentType` | enum | 否 | `text` | `text` 或 `markdown` |
| `text` | string | 是 | - | 正文，不允许空白 |
| `mentions` | string[] | 否 | `[]` | 被 @ 的稳定 Actor ID |
| `replyToMessageId` | string/null | 否 | `null` | 回复消息 ID |
| `attachments` | object[] | 否 | `[]` | 附件描述，Core 不下载附件 |
| `metadata` | object | 否 | `{}` | 富文本和平台字段 |

### 3.5 ContextBundle

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `schemaVersion` | string | 否 | `1.0` | 契约版本 |
| `contextVersion` | string | 否 | `0` | 上下文版本 |
| `recentMessages` | object[] | 否 | `[]` | 外部短期消息 |
| `conversationSummary` | string/null | 否 | `null` | 群聊摘要 |
| `longTermMemories` | object[] | 否 | `[]` | 相关长期记忆 |
| `memberProfiles` | object[] | 否 | `[]` | 成员画像 |
| `activeTaskReferences` | object[] | 否 | `[]` | 外部任务引用 |
| `generatedAt` | string | 否 | 当前时间 | 生成时间 |
| `metadata` | object | 否 | `{}` | source 和检索参数 |

`recentMessages` 推荐结构：

```json
{
  "id": "msg_8920",
  "groupId": "group-product-release",
  "author": "Bob",
  "authorId": "user_1020",
  "authorType": "human",
  "text": "报告要覆盖退款和优惠券。",
  "timestamp": "2026-07-15T10:10:00+08:00",
  "mentions": [],
  "replyToMessageId": null,
  "threadId": "thread-release-0715"
}
```

## 4. 健康和服务能力

### GET `/healthz`

```json
{"status": "ok", "service": "gm-agent-core"}
```

只代表进程可用，不探测模型、上下文服务或数据库写入。

### GET `/api/v1/service/info`

```json
{
  "service": "gm-agent-core",
  "apiVersion": "v1",
  "schemaVersion": "1.0",
  "capabilities": [
    "multi-group-isolation",
    "im-event-idempotency",
    "leased-outbox-relay",
    "durable-task-execution-dispatcher",
    "durable-async-im-processing",
    "same-group-intent-micro-batching",
    "message-act-goal-orchestration",
    "deterministic-simple-query-fast-path",
    "strict-serial-validation-fallback",
    "postgresql-cloud-storage"
  ],
  "asyncProcessing": true,
  "localWorkerCount": 4,
  "debounceMs": 1000,
  "intentBatching": {
    "enabled": true,
    "maxMessages": 8,
    "quietWindowMs": 1000,
    "maxWaitMs": 3000,
    "fallbackMode": "strict_serial"
  },
  "outboxDelivery": {
    "claimLeaseEnabled": true,
    "defaultLeaseSeconds": 30,
    "maxAttempts": 5,
    "deadLetterReplayEnabled": true
  },
  "runtimePolicy": {
    "environment": "production",
    "production": true,
    "mockExecutionAllowed": false,
    "providerFailureMockFallbackEnabled": false
  },
  "defaultGroupKey": "grp_8db645dd0e1f99cae1af"
}
```

`capabilities` 是可扩展列表，客户端应按包含关系判断，不应要求与示例完全相等。`localWorkerCount=0`
表示 API 使用独立 Intent Worker；不代表异步处理不可用。

### 4.1 直接请求与群组自治的授权边界

V7 把任务事实、话语观察与动作分开：`semantic_observation` 含 MessageAct、工作身份/边界、ContextLink 和模型直出的 `native_task_contracts`；MessageAct 的 `requested_service`
可为 `none|information|agent_recommendation|agent_execution|work_execution|work_change|coordination`，它只记录用户请求的服务对象，
不授权也不直接生成动作。`action_decision` 是参与必要性、
readiness、交互和执行提案的唯一语义权威，但不能覆盖原生任务合同；生命周期状态由 TaskDelta 与 readiness 一次投影到 `validated_plan`，后者是有限硬约束编译后的唯一执行授权。
语义观察器输出的 `formation_signal` 只是用户工作声明，不直接决定 Candidate/Task 生命周期，也不授权 Agent 执行。未 @ Agent 的工作请求
可以由 Compiler 投影出 `form_task`，同时保持 `proposals.execution=[]`；一次性 @Agent 只读请求可有 `invoke_agent`，同时
`task_deltas=[]`。最终行为由 `GM_AGENT_TASK_FORMATION_POLICY`、可信成员权限、工作所有权、精确 Agent 身份、
任务可运行性、风险和能力覆盖共同决定：

ContextLink 的 `link_type` 可为 `goal|candidate|task|session_execution`。其中 `session_execution` 的 `link_id`
是近期一次性 Agent 服务的源消息 ID，仅用于恢复会话上下文；它不是持久工作身份，不能被 State Compiler 创建、更新或取消。

- `manual`：只记录任务/候选状态；
- `assisted`：生成 Agent 建议并等待确认；
- `auto_authorized`：只允许动作 LLM 已明确提出，且有权、低风险、无冲突、可运行的执行 Proposal 建立 AgentTask；
- `privileged`/`destructive`、信息不足或存在冲突时由 Validator 驳回，最多交给动作 LLM 复议一次；后端不固定改写为建议或澄清。

审计使用 `semantic_observation`、`action_decision`、`validated_plan` 和 `effective_outcome` 四层视图。
旧字段 `model_execution_decision`、`autonomy_policy`、`decision_override` 仅为旧客户端兼容数据，不参与 V6 决策。
生产 Provider 失败不会回退 Mock。

## 5. 群运行时 API

### 5.1 POST `/api/v1/groups`

注册或确保群运行时存在。

```json
{
  "tenantId": "company-a",
  "platform": "teams",
  "groupId": "group-product-release",
  "displayName": "产品发布协作群",
  "members": [
    {
      "id": "user_1007",
      "displayName": "Alice",
      "actorType": "human",
      "roles": ["product_owner"],
      "metadata": {"decision_authority": true}
    }
  ],
  "metadata": {"organizationId": "org_01"}
}
```

响应：

```json
{
  "group": {
    "groupKey": "grp_15a2c4d5e6f7a8b9c0d1",
    "tenantId": "company-a",
    "platform": "teams",
    "groupId": "group-product-release",
    "displayName": "产品发布协作群",
    "memberCount": 1,
    "model": "gpt-5.4-mini",
    "createdAt": "2026-07-15T02:00:00+00:00",
    "updatedAt": "2026-07-15T02:00:00+00:00"
  }
}
```

重复注册返回既有运行时，不覆盖已有成员和上下文。更新时使用专用接口。

### 5.2 GET `/api/v1/groups`

```json
{
  "defaultGroupKey": "grp_8db645dd0e1f99cae1af",
  "groups": [
    {
      "groupKey": "grp_15a2c4d5e6f7a8b9c0d1",
      "tenantId": "company-a",
      "platform": "teams",
      "groupId": "group-product-release",
      "displayName": "产品发布协作群",
      "memberCount": 8,
      "model": "gpt-5.4-mini",
      "metrics": {"totalMessages": 42},
      "createdAt": "...",
      "updatedAt": "..."
    }
  ]
}
```

### 5.3 GET `/api/v1/groups/{group_key}/state`

顶层响应：

```json
{
  "metrics": {},
  "groupMembers": [],
  "group_members": [],
  "messages": [],
  "tasks": [],
  "candidates": [],
  "decisions": [],
  "llmCalls": [],
  "llm_calls": [],
  "agentTasks": [],
  "agent_tasks": [],
  "goalTracks": [],
  "goal_tracks": [],
  "actionPlans": [],
  "action_plans": [],
  "nativeTaskContracts": {},
  "native_task_contracts": {},
  "nativeTaskContractAliases": {},
  "native_task_contract_aliases": {},
  "goalAttempts": [],
  "goal_attempts": [],
  "goalDiagnoses": [],
  "goal_diagnoses": [],
  "goalInquiries": [],
  "goal_inquiries": [],
  "processingBatches": [],
  "modelConfig": {},
  "model_config": {},
  "group": {},
  "integration": {}
}
```

camelCase 与 snake_case 双份字段是 WebUI 兼容输出，新客户端优先读取 camelCase。

主要 metrics：

| 字段 | 说明 |
| --- | --- |
| `totalMessages` | 已接收消息数 |
| `analyzedMessages` | 调用 Intent Skill 的消息数 |
| `skippedMessages` | prefilter 跳过数 |
| `committedEvents` | 合入任务的事件数 |
| `candidateEvents` | 写入 Candidate 的事件数 |
| `ignoredEvents` | 忽略事件数 |
| `autoPromotedTasks` | 自动成任务数 |
| `manualPromotedTasks` | 人工成任务数 |
| `readyCandidates` | 当前可正式化轨迹数 |

不存在的 groupKey 返回 404 `group_not_found`。

### 5.4 GET `/api/v1/groups/{group_key}/processing-overview`

返回该群持久化异步 job 的计数，用于模拟器、Dispatcher 空闲门禁和运维观测：

```json
{
  "groupKey": "grp_15a2c4d5e6f7a8b9c0d1",
  "counts": {
    "queued": 0,
    "processing": 1,
    "completed": 23,
    "failed": 0,
    "superseded": 2
  },
  "pendingTotal": 1
}
```

不存在的群返回 404 `group_not_found`。

### 5.5 POST `/api/v1/groups/{group_key}/reset`

请求体为空。清除消息、任务、Candidate、决策、LLM 调用、Agent Task、Context、sequence、幂等记录和
outbox；保留群身份、成员和模型。响应为重置后的完整 state。

### 5.6 DELETE `/api/v1/groups/{group_key}`

删除非默认群的状态、Inbox/job、幂等记录和 Outbox，并从当前进程运行时注册表移除：

```json
{
  "schemaVersion": "1.0",
  "groupKey": "grp_15a2c4d5e6f7a8b9c0d1",
  "deleted": true,
  "deletedAt": "2026-08-04T10:30:00+00:00"
}
```

默认群不可删除，返回 HTTP 409 `default_group_cannot_be_deleted`；需要清空默认群时调用 reset。

### 5.7 PUT `/api/v1/groups/{group_key}/members`

```json
{
  "members": [
    {
      "id": "agent_research_01",
      "displayName": "ResearchAgent",
      "actorType": "agent",
      "roles": ["research_agent"],
      "metadata": {}
    },
    {
      "id": "user_1007",
      "displayName": "Alice",
      "actorType": "human",
      "roles": ["product_owner"],
      "metadata": {"decision_authority": true}
    }
  ]
}
```

执行全量替换，不是增量 patch。响应为完整 group state。

### 5.8 PUT `/api/v1/groups/{group_key}/context`

请求体为 ContextBundle。响应：

```json
{
  "group": {},
  "context": {
    "schemaVersion": "1.0",
    "contextVersion": "ctx-91",
    "recentMessages": [],
    "conversationSummary": "发布报告口径正在收敛",
    "longTermMemories": [],
    "memberProfiles": [],
    "activeTaskReferences": [],
    "generatedAt": "...",
    "metadata": {}
  }
}
```

## 6. IM 入站事件

### POST `/api/v1/im/events`

请求字段：

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `schemaVersion` | string | 否 | `1.0` | 事件版本 |
| `eventId` | string | 是 | - | 该群内唯一事件 ID |
| `eventType` | enum | 否 | `message.created` | `message.created`、`message.edited`、`message.recalled` |
| `tenantId` | string | 否 | `default` | 租户 ID |
| `platform` | string | 否 | `generic` | IM 平台标识 |
| `conversation` | ConversationRef | 是 | - | 群和 thread |
| `messageId` | string | 是 | - | 原始消息 ID |
| `messageVersion` | integer | 否 | `1` | 同一 messageId 的递增版本 |
| `previousMessageVersion` | integer/null | 否 | `null` | 编辑前版本，必须小于 messageVersion |
| `sender` | ActorRef | 是 | - | 发送者 |
| `content` | IMMessageContent | 是 | - | 正文与引用 |
| `timestamp` | string | 否 | 当前时间 | 原始消息时间 |
| `members` | ActorRef[] | 否 | `[]` | 可选完整成员快照 |
| `traceId` | string/null | 否 | `null` | 跨服务 trace |
| `sequence` | integer/null | 否 | `null` | 每群连续序号 |
| `metadata` | object | 否 | `{}` | 扩展字段 |
| `forceMock` | boolean | 否 | `false` | 调试字段 |

完整请求：

```json
{
  "schemaVersion": "1.0",
  "eventId": "evt_20260715_000031",
  "eventType": "message.created",
  "tenantId": "company-a",
  "platform": "teams",
  "conversation": {
    "id": "group-product-release",
    "name": "产品发布协作群",
    "conversationType": "thread",
    "threadId": "thread-release-0715",
    "metadata": {"channelType": "project"}
  },
  "messageId": "msg_8931",
  "sender": {
    "id": "user_1007",
    "displayName": "Alice",
    "actorType": "human",
    "roles": ["product_owner"],
    "metadata": {"decision_authority": true}
  },
  "content": {
    "contentType": "text",
    "text": "口径就按刚才确认的版本，本周五出报告。",
    "mentions": ["user_1020"],
    "replyToMessageId": "msg_8927",
    "attachments": [],
    "metadata": {}
  },
  "timestamp": "2026-07-15T10:20:31+08:00",
  "members": [],
  "traceId": "trace_aa72",
  "sequence": 31,
  "metadata": {}
}
```

默认异步成功响应为 HTTP 202：

```json
{
  "schemaVersion": "1.0",
  "receiptId": "rcpt_e11fa0...",
  "eventId": "evt_20260715_000031",
  "groupKey": "grp_15a2c4d5e6f7a8b9c0d1",
  "messageId": "msg_8931",
  "messageVersion": 1,
  "eventType": "message.created",
  "status": "queued",
  "duplicate": false,
  "result": null,
  "error": null,
  "attempts": 0,
  "jobId": "job_...",
  "workerId": null,
  "availableAt": "...",
  "startedAt": null,
  "completedAt": null,
  "leaseUntil": null,
  "batchId": null,
  "analysisMode": null,
  "batchSize": null,
  "batchIndex": null,
  "fallbackReason": null,
  "acceptedAt": "...",
  "updatedAt": "..."
}
```

响应头 `Location` 指向 receipt 查询地址；queued/processing 响应还会提供 `Retry-After`。

### GET `/api/v1/im/events/{receipt_id}`

查询持久化处理结果。状态为 `completed` 时，`result` 包含原同步接口的 group、analysis、context、
emittedOutboxIds 和 processedAt。`queued/processing` 应按照 `Retry-After` 继续轮询；终态为
`completed/failed/superseded`。异步服务未启用时返回 503 `async_processing_not_configured`。

调试时可使用 `POST /api/v1/im/events?wait=true` 同步等待；编辑事件必须走异步模式。

同群连续新消息进入意图微批后，这些字段会分别显示共享批次、逐条位置和处理模式。
`analysisMode=micro_batch` 表示共享一次 LLM 调用并逐条投影；
`strict_serial_fallback` 表示批量输出校验失败后已回滚并安全地逐条重跑，
`fallbackReason` 给出可诊断原因。编辑和撤回固定走 `strict_serial`。

#### 幂等

入口使用 `(groupKey, eventId)` 唯一约束。相同事件重投返回原 receiptId 并标记 `duplicate=true`，
不会创建第二个 job 或再次调用 LLM。处理结果仍使用 `im:{groupKey}:{eventId}` 保证状态提交幂等。

#### 顺序

sequence 必须是每群连续序号。首次可从任意值开始，之后只接受 `lastSequence + 1`。乱序响应：

```json
{
  "detail": {
    "code": "out_of_order_event",
    "expectedSequence": 31,
    "actualSequence": 33
  }
}
```

HTTP 状态为 409。异步 worker 会对顺序缺口退避重试，让较早的 queued 消息先处理。无法提供每群
连续序号的平台应省略 sequence，服务按持久化到达顺序处理。

`context.source` 可能为 `remote`、`cached` 或 `cached-fallback`。

## 6A. 自然语言 Agent 建群特殊场景 API

自然语言建群是 `collaboration.group_formation` 独立特殊场景模块。它的专用 LLM、会话状态和推荐服务
不依赖通用意图识别版本。主干 IM 的推荐接法是在旧意图链路之前调用特殊场景网关：模块命中后短路，
未命中返回 `None` 并把原消息交回旧意图链路。完整移植说明见
[主干 IM 独立集成指南](group-formation-standalone-im-integration.md)。

### 6A.1 模块发现

```http
GET /api/v1/special-scenarios/modules
GET /api/v1/special-scenarios/gateway
GET /api/v1/special-scenarios/instances/{instanceId}?scenarioType=collaboration.group_formation
```

Gateway 现在统一注册自然语言建群、晨会、日报和周报。它先做无副作用规则 claim，只在没有强 claim 时
对排名最高的弱候选执行最多一次紧凑语义精判；未命中才进入通用意图。完整合同见
[统一前置路由设计](special-scenario-gateway-routing.md)。

目录响应中的建群模块具有：

```json
{
  "scenarioType": "collaboration.group_formation",
  "version": "1.0.0",
  "moduleKind": "interactive",
  "triggerMode": "pre_intent",
  "stateModel": "dedicated",
  "uiRenderer": "group_formation"
}
```

实例接口只返回跨模块统一投影；完整推荐读取 Formation Session，完整执行步骤读取 Provisioning Plan。

### 6A.2 一次性推荐和会话创建

只读推荐：

```http
POST /api/v1/group-formations/recommendations
Content-Type: application/json; charset=utf-8
```

创建有状态会话：

```http
POST /api/v1/group-formations
Content-Type: application/json; charset=utf-8
```

两者使用相同基础字段；会话接口额外支持 `expiresInHours`：

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `tenantId` | string | 否 | `default` | 租户 |
| `platform` | string | 否 | `generic` | IM 平台 |
| `purpose` | string | 是 | - | 2 到 4000 字符的自然语言目标 |
| `requesterId` | string | 否 | `anonymous` | 可信请求者 ID |
| `requesterPermissions` | string[] | 否 | `[]` | 可信权限声明 |
| `constraintOverrides` | object/null | 否 | `null` | 人数、预算、数据、联网等硬约束覆盖 |
| `excludedAgentIds` | string[] | 否 | `[]` | 明确排除 Agent |
| `requiredCapabilityIds` | string[] | 否 | `[]` | 必需能力 ID |
| `optionalCapabilityIds` | string[] | 否 | `[]` | 可选能力 ID |
| `maxRecommendations` | integer | 否 | `3` | 1 到 5 |
| `sourceMessageId` | string/null | 否 | `null` | 消息级幂等键 |
| `originGroupKey` | string/null | 否 | `null` | 来源群，用于多轮关联 |
| `expiresInHours` | integer | 否 | `24` | 仅会话接口；1 到 720 小时 |

```json
{
  "tenantId": "company-a",
  "platform": "teams",
  "purpose": "帮我建一个 Agent 群分析退款上涨原因并写报告",
  "requesterId": "user-1007",
  "requesterPermissions": [],
  "maxRecommendations": 3,
  "expiresInHours": 24,
  "originGroupKey": "grp_control_room",
  "sourceMessageId": "msg-101"
}
```

会话成功返回 HTTP 201、`schemaVersion=2.0` 和以下关键字段：

- `id`、`status`、`revision`、`recommendationRevision`；
- `brief` 和 `brief.interpretationTrace`；
- `currentRecommendation.recommendations`；
- `selectedRecommendationId`、`selectedAgentIds`；
- `expiresAt`；
- `readOnly=true`、`provisioningSupported=true`。

### 6A.3 反馈、选择和生命周期

```http
GET  /api/v1/group-formations/{sessionId}?includeHistory=true
POST /api/v1/group-formations/{sessionId}/feedback
POST /api/v1/group-formations/{sessionId}/selection
POST /api/v1/group-formations/{sessionId}/cancel
POST /api/v1/group-formations/{sessionId}/restore
```

反馈：

```json
{
  "expectedRevision": 1,
  "text": "再给我五套，最多三个 Agent，不要联网",
  "actorId": "user-1007",
  "sourceMessageId": "msg-102"
}
```

选择：

```json
{
  "expectedRevision": 2,
  "recommendationId": "gfr_abc123",
  "selectedAgentIds": ["agent-data", "agent-review"],
  "actorId": "user-1007",
  "sourceMessageId": "msg-103"
}
```

取消和恢复使用：

```json
{
  "expectedRevision": 3,
  "actorId": "user-1007",
  "reason": "暂时不需要",
  "sourceMessageId": "msg-104"
}
```

所有写操作使用 CAS revision。收到 `409 group_formation_revision_conflict` 后先 GET 最新会话，再根据
最新卡片重试；不能自动覆盖。相同 `sourceMessageId` 的重放返回已有结果。

### 6A.4 受控建群

```http
POST /api/v1/group-formations/{sessionId}/provisioning-plans
GET  /api/v1/group-formations/{sessionId}/provisioning-plan
GET  /api/v1/group-provisioning-plans/{planId}?includeHistory=true
POST /api/v1/group-provisioning-plans/{planId}/approve
POST /api/v1/group-provisioning-plans/{planId}/execute
POST /api/v1/group-provisioning-plans/{planId}/cancel
```

计划只能来自 `selected` 会话：

```json
{
  "expectedSessionRevision": 3,
  "actorId": "user-1007",
  "displayName": "退款问题分析协作群",
  "idempotencyKey": "refund-analysis-2026-08",
  "sourceMessageId": "msg-105"
}
```

审批：

```json
{
  "expectedRevision": 1,
  "actorId": "security-admin-1",
  "actorPermissions": ["group_formation.approve_high_risk"],
  "sourceMessageId": "approval-9001",
  "executeImmediately": true
}
```

计划响应 `schemaVersion=3.0`，关键字段为 `status/revision/highRisk/riskReasons`、
`requiredApprovalPermission`、`steps`、`externalGroupId` 和 `groupKey`。

所有计划都会经过 `approved` 审计状态。普通风险在用户明确确认时可由发起人审批并立即执行；高风险
计划停在 `pending_approval`，要求可信身份具有 `group_formation.approve_high_risk`。计划创建、审批、
执行和取消接口在生产还要求 `GM_AGENT_ORCHESTRATION_TOKEN` Bearer Token。

### 6A.5 IM 异步结果和卡片回填

通过 `/api/v1/im/events` 命中模块时，receipt 的最终结果包含：

```json
{
  "status": "completed",
  "result": {
    "analysis": {
      "routing": {"route": "group_formation"},
      "specialScenario": {
        "scenarioType": "collaboration.group_formation",
        "instanceId": "gfs_...",
        "status": "awaiting_selection",
        "revision": 1,
        "uiRenderer": "group_formation"
      },
      "groupFormation": {
        "id": "gfs_...",
        "currentRecommendation": {"recommendations": []}
      }
    }
  }
}
```

客户端可以在收到 HTTP 202 后立即显示“已受理”，轮询 receipt 到终态，再用
`result.analysis.groupFormation` 回填推荐卡片。刷新页面后应恢复 receipt 轮询。最终 IM outbox 只携带
轻量 `groupFormationSession` / `groupProvisioningPlan` 引用；需要完整卡片时查询对应领域 GET API。

### 6A.6 错误

| 状态 | detail/code | 说明 |
| --- | --- | --- |
| 401 | `unauthorized` | Provisioning Bearer Token 无效 |
| 403 | `group_formation_requester_mismatch` | 非会话发起人修改 |
| 403 | `group_provisioning_actor_not_allowed` | 操作者无权管理计划 |
| 403 | `group_provisioning_approval_required` | 缺少高风险审批权限 |
| 404 | `group_formation_session_not_found` | 会话不存在 |
| 404 | `group_provisioning_plan_not_found` | 计划不存在 |
| 409 | `group_formation_revision_conflict` | 会话版本冲突 |
| 409 | `group_provisioning_revision_conflict` | 计划版本冲突 |
| 409 | `group_formation_invalid_state:*` | 会话状态不允许操作 |
| 409 | `group_provisioning_invalid_state:*` | 计划状态不允许操作 |
| 422 | `group_formation_feedback_ambiguous` | 反馈无法唯一解释 |
| 503 | `GM_AGENT_ORCHESTRATION_TOKEN is required in production` | 生产缺少副作用接口服务令牌 |

## 7. Candidate 人工审核

### POST `/api/v1/groups/{group_key}/candidates/{candidate_id}/confirm`

```json
{
  "actor": "user_1007",
  "reason": "负责人已确认任务成立"
}
```

Pending Candidate 合入正式 Task，Candidate 变为 `merged/merged_into_task`，增加人工成任务计数，并在
任务变化时产生 task outbox。响应包含确认结果和最新 snapshot。

### POST `/api/v1/groups/{group_key}/candidates/{candidate_id}/reject`

请求体同 confirm。Candidate 进入 `ignored/rejected`，历史保留但不形成任务。

错误：404 `group_not_found`、404 `candidate_not_found`、409 当前状态不允许操作。

### POST `/api/v1/groups/{group_key}/agent-tasks/{agent_task_id}/confirm`

确认待人工授权的 Agent Task，允许它进入后续规划或分发阶段：

```json
{
  "actor": "user_1007",
  "reason": "任务范围和执行风险已确认"
}
```

`pending_human_confirmation` 会推进为 `ready_to_plan` 并产生 planning-requested；已经处于
`awaiting_dispatch_authorization` 的任务会推进为 `ready_to_dispatch` 并产生 dispatch-requested。该接口
不会直接调用执行引擎；规划与提交分别由 Dispatcher 消费事件后完成。

WebUI 兼容接口 `POST /api/agent-tasks/{agent_task_id}/confirm` 行为相同，目标群由
`groupKey` query 或默认群确定。

错误：404 `group_not_found`、404 `agent_task_not_found`、409 当前状态不允许确认。

## 8. Outbox API

### 8.1 GET `/api/v1/outbox`

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `channel` | string/null | null | `im`、`memory`、`task` |
| `status` | string/null | `pending` | `pending`、`delivering`、`delivered`、`failed`，空字符串表示全部 |
| `groupKey` | string/null | null | 只读取一个群 |
| `limit` | integer | 100 | 1 到 500 |

查询会先应用 `channel/status/groupKey` 条件，再按 `createdAt` 升序返回最多 `limit` 条记录。群聊页面、
单群诊断工具和其他只关心一个群的消费者必须传入 `groupKey`。未传 `groupKey` 的查询面向全局运维观察；
当全局记录数超过 `limit` 时，它不代表任意特定群的最新记录，不能先全局查询再由客户端按群过滤。

独立群聊模拟器使用以下只读查询展示 GM Agent 回复，不会调用 ack：

```http
GET /api/v1/outbox?channel=im&status=&limit=500&groupKey=grp_15a2c...
```

```json
{
  "items": [
    {
      "id": "out_5fb30c...",
      "groupKey": "grp_15a2c...",
      "channel": "im",
      "eventType": "gm.collaboration.requested",
      "payload": {},
      "status": "pending",
      "attempts": 0,
      "consumer": null,
      "deliveryId": null,
      "lastError": null,
      "leaseOwner": null,
      "leaseUntil": null,
      "nextAttemptAt": null,
      "deadLetteredAt": null,
      "replayCount": 0,
      "createdAt": "...",
      "updatedAt": "...",
      "deliveredAt": null
    }
  ]
}
```

按 createdAt 升序返回。该接口只用于观察，Relay 不应通过 list 后发送。

### 8.2 POST `/api/v1/outbox/claims`

```json
{
  "consumer": "teams-connector-1",
  "channel": "im",
  "groupKey": null,
  "limit": 10,
  "leaseSeconds": 30
}
```

原子领取当前可投递项并设为 `delivering`。同 channel 内同群保持先进先出，不同群可并行。
每次成功领取使 attempts 加 1。过期 lease 会被下一次 claim 回收；达到
`GM_OUTBOX_MAX_ATTEMPTS` 时转为 failed。

### 8.3 POST `/api/v1/outbox/{item_id}/lease/renew`

```json
{"consumer": "teams-connector-1", "leaseSeconds": 30}
```

只有当前 lease owner 可以续租，否则返回 HTTP 409。

### 8.4 POST `/api/v1/outbox/{item_id}/ack`

```json
{"consumer": "teams-connector-1", "deliveryId": "teams-msg-991"}
```

status 设为 delivered，清理 lease，并记录 consumer、deliveryId 和 deliveredAt。通过 claim
投递时 attempts 已在领取阶段增加；兼容旧客户端直接 ack pending 时才在 ack 增加一次。

### 8.5 POST `/api/v1/outbox/{item_id}/fail`

```json
{
  "consumer": "teams-connector-1",
  "error": "HTTP 429 rate limited",
  "retryable": true,
  "retryAfterSeconds": 30
}
```

可重试且未达到最大次数时回到 pending，并在 nextAttemptAt 后才可重新领取。永久错误或达到最大
次数时进入 failed/dead-letter。只有当前 lease owner 可以 fail delivering 项。

ack/fail 返回更新后的 item；不存在返回 404 `outbox_item_not_found`。

### 8.6 POST `/api/v1/outbox/{item_id}/replay`

```json
{
  "actor": "oncall-operator",
  "reason": "IM provider recovered",
  "resetAttempts": true
}
```

只允许重放 failed 项。记录 replayCount、lastReplayedAt、lastReplayedBy 和原因。

### 8.7 GET `/api/v1/integration/overview`

可选 query `groupKey`。

```json
{
  "persistence": {"backend": "sqlite", "enabled": true},
  "outbox": {
    "im": {"pending": 1, "delivered": 9, "failed": 0},
    "memory": {"pending": 2, "delivered": 40, "failed": 0},
    "task": {"pending": 0, "delivered": 3, "failed": 0}
  },
  "pendingTotal": 3,
  "group": {},
  "contextVersion": "ctx-91"
}
```

group 和 contextVersion 只在指定 groupKey 时返回。

## 9. Outbox 事件契约

### 9.1 `im / gm.collaboration.requested`

```json
{
  "schemaVersion": "1.0",
  "group": {},
  "traceId": "trace_aa72",
  "sourceMessageId": "msg_8931",
  "actionPlanId": "action-plan_1a2b",
  "interactionId": "interaction_3c4d",
  "goalId": "goal_5e6f",
  "mode": "group_message",
  "targetScope": "group",
  "targetUser": null,
  "replyToMessageId": "msg_8931",
  "interactionType": "direct_answer",
  "content": "今天是星期二。",
  "reason": "goal_interaction_policy",
  "reasonCodes": [],
  "confidence": 1.0
}
```

mode 可能为 `group_message`、`private_message`、`suggest_agent`、`escalate`。`interactionType` 描述
交互语义，例如 `direct_answer`、澄清、需求未解决或执行状态反馈；其中 `direct_answer` 仍使用
`mode=group_message` 投递。Agent 直接派发走 task outbox。
由 Goal ActionPlan 产生的消息会携带 `actionPlanId` 和 `interactionId`，供 IM Connector、管理界面和
审计链路稳定关联及去重。普通主动协作提醒和执行回执产生的消息可以不携带这两个字段。

### 9.2 `memory / gm.conversation.observed`

```json
{
  "schemaVersion": "1.0",
  "group": {},
  "traceId": "trace_aa72",
  "message": {
    "id": "msg_8931",
    "sender": {},
    "content": {},
    "timestamp": "2026-07-15T10:20:31+08:00"
  },
  "analysis": {
    "analyzed": true,
    "prefilter": {},
    "taskEvents": [],
    "contextLinks": [],
    "decision": {}
  }
}
```

即使消息被 prefilter 跳过也会产生。记忆引擎按 outbox.id 去重。

V7 分析对象保留互不混淆的视图：

- `semantic_observation`：只读的 MessageAct、工作身份/边界、ContextLink、证据和 `native_task_contracts`，不含参与或动作结论；
- `semantic_observation.native_task_contracts`：V7.3 Provider 在统一观察调用中通过命名字段输出原生合同；标量、角色、交付物、范围、步骤、要求、前置条件、风险和分类歧义均有独立通道，领域层只机械映射 `fact/action` 到 `value`；
- `task_contract_state_authority=llm_native_v7`、`semantic_postprocess_mutation_count=0`、`legacy_contract_fallback_used=false`：表示原生合同是事实权威，后端没有语义后修复或旧合同回退；
- `task_contract_compiler_applied=false`、`task_contract_compiler_calls=0`：V7.3 的预期值，表示事实理解已并入 Native Observer，而不是跳过事实理解；`native_contract_trigger*` 与独立 `task_contract_compilation` 仅是 V7.1/历史快照兼容字段；
- 批量接口的 `contract_batch_schedule.strategy=unified_native_observer_v73` 表示统一观察；`serial_fallback_count`、`initial_invalid_message_count`、`recovered_message_count`、`unresolved_message_count` 用于观察逐消息恢复。快照的 `intentPipelineRelease` 应为 `7.3`；
- `native_task_contract_commit`：ActionPlan effect 接受后实际绑定到 candidate/task 的 work ref、alias 和持久化结果；
- `action_decision`：参与必要性、每个 Delta 的 `work_readiness.collaboration_state`，以及带 `purpose` 的显式 interaction/execution proposals；`actionable` 表示当前 GM 动作有新增价值，不等于工作无人执行；生命周期状态只在 `validated_plan` 中由 Compiler 机械投影；
- `llm_proposal`：`action_decision.proposals` 的兼容快捷视图；
- `intervention_disposition`：由 Proposal 是否为空机械投影的 `no_action/action_proposed`，仅用于观测；
- `action_decision_count`：本消息执行的主动作语义决策次数；
- `action_decision_meta / action_revision_meta`：主 Arbiter 及其一次有界协议重试的 Provider、模型、时延和 token；不存在独立 silence/veto reviewer；
- `action_arbitration_reason / action_arbiter_skip_reason`：本条为什么调用或跳过动作 LLM；跳过只发生在 typed cost gate 可证明没有动作语义价值时；
- `active_execution_work_refs`：本条 Action 阶段实际读取的未完成 AgentTask 精确 work lineage，仅含不透明工作 ID，用于诊断重复派发和状态快照问题；
- `prompt_budget`：当前阶段的静态指令字符数、动态 payload 字符数，以及工作、最近消息、成员目录和未完成义务数量，用于诊断 token 膨胀；
- `interventionObligations / intervention_obligations`：尚待后续相关事实复核的参与义务，以及已关闭义务的审计记录；
- `initial_action_plan_validation` / `initial_action_violation_codes`：第一次硬约束驳回的完整计划和代码；
- `final_action_violation_codes`：有界 LLM 复议后的最终驳回代码；
- `validated_plan`：身份、权限、能力、并发、风险和 DAG 硬约束编译后的不可变计划；
- `effective_outcome`：实际写入的 Candidate/Task、AgentTask 和对外消息效果。

当前 V7.3 完整架构和 Prompt 边界见 [意图理解 V7 架构](intent-understanding-v7-architecture.md)；V6.5 文档仅用于回退路径。

旧客户端仍可读取 `decision.action`，但该字段是 `effective_outcome_compatibility` 投影；`decision.llm_action` 才表示原始交互 Proposal，`llm_proposal_unchanged=true` 表示后端没有改写模型提案。

精确 @Agent 的一次性分析、查询或总结使用 `execution.action=invoke_agent`。它不引用
`source_delta_indexes`，`effect_level=read_only`，完整请求位于 `instruction`。验证通过后兼容决策投影为：

```json
{
  "action": "execute_agent",
  "external_action": "none",
  "execution_kind": "one_shot"
}
```

对应执行信封具有 `planning_request_type=one_shot_agent_query`、`persistence=ephemeral`、
`formal_task_required=false`，不会创建 Candidate 或正式 Task。持久 Agent 派发仍使用 `dispatch_agent`，必须引用
TaskDelta，且 `instruction=null`；完整目标从所引用的 Task/Candidate 当前投影读取。

动作 JSON 结构合法但字段语义矛盾时不会直接丢弃整份结果。`initial_action_violation_codes` 会记录例如
`ONE_SHOT_SOURCE_DELTA_NOT_ALLOWED` 或 `DURABLE_EXECUTION_INSTRUCTION_NOT_ALLOWED`，随后最多执行一次只修改
Proposal 的有界 LLM 复议；后端不会按固定规则把它改成另一动作。

### 9.3 `task / gm.task.upserted`

```json
{
  "schemaVersion": "1.0",
  "group": {},
  "sourceMessageId": "msg_8931",
  "task": {
    "id": "task_17a9",
    "title": "竞品价格调研",
    "objective": "为定价会议提供公开价格对比",
    "deliverable": "竞品价格与 AI add-on 报告",
    "owner": "ResearchAgent",
    "deadline": "本周五 18:00",
    "status": "active"
  }
}
```

任务引擎应按 task.id upsert，不能把每次事件创建成新任务。

### 9.4 `task / gm.agent-task.proposed`

```json
{
  "schemaVersion": "1.0",
  "group": {},
  "sourceMessageId": "msg_8931",
  "requiresHumanConfirmation": true,
  "agentTask": {
    "id": "agent_task_88c1",
    "status": "pending_human_confirmation",
    "source_track_id": "candidate_39aa",
    "source_task_id": "task_17a9",
    "target_agent": "ResearchAgent",
    "title": "竞品价格调研",
    "description": "..."
  }
}
```

不能直接执行，应展示任务卡并等待人类确认。

### 9.5 `task / gm.agent-task.planning-requested`

结构同 proposed，但 Agent Task 状态为 `ready_to_plan` 且 `planning_ready=true`。Dispatcher 应按
`agentTask.id + planning fingerprint` 幂等生成、校验并持久化执行图，然后通过 plan event API 回报；该事件
本身不代表可以提交执行引擎。

### 9.6 `task / gm.agent-task.planning-blocked`

表示当前群能力、任务输入或执行图校验无法满足规划要求。`requiresHumanConfirmation=true`，消费者应展示
`agentTask.planning_error`，不能将其当作待执行任务。

### 9.7 `task / gm.agent-task.dispatch-requested`

结构同 proposed，但 `requiresHumanConfirmation=false` 且 Agent Task 状态为 `ready_to_dispatch`。Dispatcher
可以按 `agentTask.id + graph_sha256` 幂等向持久执行引擎创建 execution。

### 9.8 Goal 执行命令事件

| eventType | 含义 |
| --- | --- |
| `gm.goal-execution.requested` | 为新 Goal 建立执行 |
| `gm.goal-execution.revision-requested` | 按新 Goal revision 修订或重编译执行 |
| `gm.goal-execution.cancel-requested` | 取消当前执行 |
| `gm.goal-execution.suspend-requested` | 暂停当前执行 |

payload 包含 `goalId`、完整 `goal`、`command`、来源消息和群信息。Dispatcher 以 command ID 和 Goal
revision 去重，避免相同对话状态被重复提交。

### 9.9 重新校验与观察事件

- `task / gm.task.revalidation-requested`：消息撤回或证据失效后，要求下游停止使用旧结论并重新校验。
- `memory / gm.agent-task.plan-observed`：保存 Dispatcher 的规划结果和最新 Agent Task。
- `memory / gm.task-execution.observed`：保存普通任务执行回执和变更后的 Task/Agent Task。
- `memory / gm.goal-execution.observed`：保存 Goal 执行回执、stale 判定和最新 Goal 状态。

## 10. 任务执行回执

### 10.1 POST `/api/v1/task-events`

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `schemaVersion` | string | 否 | `1.0` | 回执版本 |
| `eventId` | string | 是 | - | 稳定幂等 ID |
| `tenantId` | string | 否 | `default` | 无 groupKey 时使用 |
| `platform` | string | 否 | `generic` | 无 groupKey 时使用 |
| `groupKey` | string/null | 条件 | null | 推荐直接提供 |
| `groupId` | string/null | 条件 | null | groupKey 缺失时提供 |
| `taskId` | string/null | 条件 | null | 正式任务 ID |
| `agentTaskId` | string/null | 条件 | null | Agent Task ID |
| `executionId` | string | 是 | - | 下游执行实例 ID |
| `status` | enum | 是 | - | 执行状态 |
| `progress` | number/null | 否 | null | 0 到 1 |
| `result` | object/null | 否 | null | 产物摘要或引用 |
| `error` | string/null | 否 | null | 阻塞或失败原因 |
| `actor` | string | 否 | `task-execution-engine` | 回执来源 |
| `occurredAt` | string | 否 | 当前时间 | 事件时间 |
| `metadata` | object | 否 | `{}` | 执行器和步骤信息 |

至少提供 groupKey 或 groupId；至少提供 taskId 或 agentTaskId。

状态：`accepted`、`queued`、`running`、`blocked`、`completed`、`failed`、`cancelled`。

```json
{
  "schemaVersion": "1.0",
  "eventId": "task_evt_301",
  "groupKey": "grp_15a2c4d5e6f7a8b9c0d1",
  "taskId": "task_17a9",
  "agentTaskId": "agent_task_88c1",
  "executionId": "execution_20260715_22",
  "status": "running",
  "progress": 0.45,
  "result": null,
  "error": null,
  "occurredAt": "2026-07-15T10:30:00+08:00",
  "metadata": {"currentStep": "collect_public_prices"}
}
```

响应：

```json
{
  "schemaVersion": "1.0",
  "eventId": "task_evt_301",
  "group": {},
  "duplicate": false,
  "changed": {"task": {}, "agentTask": {}},
  "emittedOutboxIds": ["out_..."],
  "processedAt": "..."
}
```

回执是可信事实，不经过 LLM。blocked/failed 会额外生成 IM 风险提醒。每次回执都产生 memory observation。
幂等 key 为 `task:{eventId}`。目标不存在返回 404 `task_or_group_not_found`。

### 10.2 POST `/api/v1/goal-events`

接收持久执行引擎对 Goal 命令的状态回执：

```json
{
  "schemaVersion": "1.0",
  "eventId": "goal_evt_301",
  "groupKey": "grp_15a2c4d5e6f7a8b9c0d1",
  "goalId": "goal_5e6f",
  "commandId": "execution-command_91",
  "executionId": "execution_20260715_23",
  "status": "running",
  "progress": 0.45,
  "result": null,
  "error": null,
  "metadata": {"goalRevision": 2}
}
```

状态为 `accepted`、`queued`、`running`、`blocked`、`completed`、`failed` 或 `cancelled`。系统按
`eventId` 幂等，并用 command ID/Goal revision 判断迟到回执；迟到事件保留审计但不能覆盖当前 execution
binding。`completed`、`blocked`、`failed` 会按交互策略生成 IM 反馈。

### 10.3 POST `/api/v1/groups/{group_key}/agent-tasks/{agent_task_id}/plan-events`

Dispatcher 回报任务拆解与执行图校验结果：

```json
{
  "eventId": "plan_evt_301",
  "agentTaskId": "agent_task_88c1",
  "groupKey": "grp_15a2c4d5e6f7a8b9c0d1",
  "status": "planned",
  "planId": "plan_17",
  "planVersion": 1,
  "graphId": "graph_17",
  "graphSha256": "9b0e...",
  "graphUri": "task-graph://graph_17",
  "planningMode": "llm",
  "planningStrategy": "autonomous",
  "validation": {"valid": true, "errors": []},
  "dispatchReady": true,
  "metadata": {}
}
```

`status` 只能是 `planned` 或 `blocked`。planned 且 `dispatchReady=true` 时，Core 将任务推进为
`ready_to_dispatch` 并产生 dispatch-requested；planned 但未获授权时进入
`awaiting_dispatch_authorization`；blocked 时保存错误并产生 planning-blocked。path 中的群和任务 ID 必须
与 body 一致。

### 10.4 POST `/api/v1/groups/{group_key}/task-decompositions`

供 Dispatcher 或调试工具按 Agent Task 生成并校验执行图。请求至少提供 `agentTaskId` 或 `task`：

```json
{
  "agentTaskId": "agent_task_88c1",
  "model": "deepseek:deepseek-v4-flash",
  "forceMock": false,
  "persist": true,
  "validateRemote": true,
  "reasoningEffort": "medium",
  "timeoutSeconds": 120
}
```

响应包含规划模式、LLM 调用、验证报告、稳定 graph hash/URI 和执行图。生产环境在
`GM_PRODUCTION_MODE=true` 时禁止 `forceMock=true`；远端执行图校验不可用时按配置返回 503 或本地验证
结果。完整执行图契约见 [任务拆解模块](task-decomposition.md)。

## 11. 外部 Context Engine 拉取契约

配置 `GM_CONTEXT_ENGINE_URL=http://context-engine:3050` 后，GM Core 调用（端口由上下文服务决定；本机
示例避开 Dispatcher 的 `3040`）：

```http
POST http://context-engine:3050/v1/context/query
Content-Type: application/json; charset=utf-8
```

```json
{
  "schemaVersion": "1.0",
  "tenantId": "company-a",
  "platform": "teams",
  "groupId": "group-product-release",
  "groupKey": "grp_15a2c...",
  "currentMessage": {
    "id": "msg_8931",
    "author": "Alice",
    "text": "口径就按刚才确认的版本，本周五出报告。",
    "timestamp": "2026-07-15T10:20:31+08:00"
  },
  "limits": {"recentMessages": 50, "longTermMemories": 20}
}
```

响应必须符合 ContextBundle。默认超时 2.5 秒，失败不阻断主流程，改用最近缓存。

## 12. WebUI 兼容 API

涉及群状态的兼容接口接受可选 query：

```text
groupKey=grp_...
```

未提供时使用默认 WebUI 群。

### 12.1 POST `/api/messages`

```json
{
  "id": "m_1001",
  "groupId": "web",
  "author": "Alice",
  "authorId": "user_1007",
  "authorType": "human",
  "text": "@Bob 本周五前把发布方案初稿整理出来，我来 review",
  "timestamp": "2026-07-15T10:00:00+08:00",
  "mentions": ["user_1020"],
  "replyToMessageId": null,
  "threadId": null,
  "metadata": {}
}
```

响应为 analysis，不包含 v1 envelope。空 text 返回 400 `text_required`。

### 12.2 GET `/api/state`

返回当前 group state，结构同 v1 group state。

### 12.3 POST `/api/reset`

请求体 `{}`，响应为重置后的 state。

### 12.4 POST `/api/scenario-context`

```json
{
  "groupMembers": [
    {"name": "Alice", "role": "decision_maker"}
  ]
}
```

这是预设兼容格式。外部系统应使用 v1 members 和稳定 Actor ID。

### 12.5 GET `/api/models`

返回当前模型、API 模型名、Provider、模型选项、API Key 配置状态和任务形成策略。

### 12.6 POST `/api/models`

```json
{"model": "gpt-5.4-mini"}
```

错误为 400 `model_required`、`model_not_available` 或 `model_access_denied`。

### 12.7 GET `/api/presets`

查询 `source=regular|golden`。响应：

```json
{"source": "golden", "presets": []}
```

非法 source 返回 400 `invalid_preset_source`。

黄金目录项额外返回 `benchmark_scope` 和 `default_in_full_suite`。现行
Full95 为 `benchmark_scope=core`；13 个 `post_dispatch_lifecycle` 附加案例
可被 `caseIds` 显式选择，但 `default_in_full_suite=false`，不会污染历史
Full95 对比口径。

### 12.8 GET `/api/preset-messages`

查询参数：

- `presetId`
- `source=regular|golden`

返回 preset 元信息、evaluation contract、group_members 和 messages。不存在返回 404。

### 12.9 POST `/api/candidates/{candidate_id}/confirm|reject`

```json
{"actor": "web-ui", "reason": "人工审核"}
```

行为同 v1 Candidate 审核，目标群由 groupKey query 确定。

### 12.10 POST `/api/demo`

```json
{
  "forceMock": false,
  "presetId": "auto_agent_pricing_research",
  "presetSource": "regular"
}
```

先重置当前群、加载预设成员，再顺序处理全部消息。响应包含 preset、loaded、results 和 snapshot。

### 12.11 GET `/api/simulator/group-profiles`

返回群聊模拟器可加载的群设定。每个设定包含稳定群身份、显示名、成员 `ActorRef`、职务、角色、
决策权限和人类/Agent 类型。设定源文件位于 `group_profiles/*.json`。

### 12.12 POST `/api/simulator/group-profiles/{profile_id}/activate`

```json
{"reset": true}
```

以设定中的 `tenantId + platform + groupId` 创建或恢复独立群运行时，更新成员上下文，并返回
`profile`、`group` 和完整 `snapshot`。`reset=true` 会清空该群的消息、轨迹、任务和短期上下文；
`reset=false` 保留该群已有状态。不存在的设定返回 404 `group_profile_not_found`。

## 13. 测评 API

### 13.1 GET `/api/evaluation`

查询：

- `presetId`：黄金样本 ID，必填
- `groupKey`：可选

返回当前运行的结果优先评分，包括最终任务、轨迹安全、主动协作、逐句诊断、token 和延迟。

### 13.2 POST `/api/evaluation/batch`

```json
{
  "model": "gpt-5.4-mini",
  "difficulties": ["easy", "medium", "hard", "extreme"],
  "caseIds": [],
  "repeats": 1,
  "forceMock": false
}
```

- repeats 为 1 到 5。
- caseIds 为空表示运行选定难度中 `default_in_full_suite=true` 的全部样本，
  当前即现行 Full95。
- 运行派发后生命周期子集时，从 `/api/presets?source=golden` 选择
  `benchmark_scope=post_dispatch_lifecycle` 的 13 个 ID 传入 `caseIds`；WebUI
  已提供同名范围选项，推荐 `repeats=3`。
- 每个样本使用独立 Engine，不影响 WebUI 当前群。

job 状态包括 `queued`、`running`、`cancelling`、`cancelled`、`completed`、`failed`。

### 13.3 GET `/api/evaluation/batch`

可选 query `limit`，默认 20。返回 `{"jobs": [...]}`。

### 13.4 GET `/api/evaluation/batch/{job_id}`

返回实时进度、逐例结果、聚合分数、token、延迟、重试、失败和 Mock fallback。
派发后子集还在 `summary.post_dispatch_lifecycle` 返回状态检查命中率、满分
运行数及通过/总检查数；逐例明细位于
`sections.final_outcome.post_dispatch_lifecycle`。

### 13.5 POST `/api/evaluation/batch/{job_id}/cancel`

当前模型调用完成后停止继续调度。不存在返回 404 `batch_evaluation_not_found`。

### 13.6 POST `/api/evaluation/human-action`

```json
{
  "presetId": "case-id",
  "afterMessageId": "m_5"
}
```

查找 checkpoint 对应 Candidate，并执行黄金集中声明的 confirm/reject，仅用于自动测评。

### 13.7 GET `/api/evaluation/task-graph/suite`

返回任务图黄金集元数据、难度/数据集切分统计和可选模型列表。用它确认 UI 与批量任务实际引用的是同一版
黄金集，而不是读取历史报告中的内嵌副本。

### 13.8 POST `/api/evaluation/task-graph/batch`

```json
{
  "model": "deepseek:deepseek-v4-flash",
  "difficulties": ["easy", "medium", "hard", "extreme"],
  "datasetSplits": ["regression", "dev", "held_out"],
  "caseIds": [],
  "repeats": 3,
  "forceMock": false
}
```

- `model` 必填；`repeats` 为 1 到 5。
- caseIds 为空时按 difficulty 和 datasetSplit 选择样本。
- 每次 run 分别记录结构有效性、任务覆盖、依赖关系、Agent 分配、用户约束遵循、稳定性、LLM 延迟与 token。
- 生产模式禁止 `forceMock=true`。

响应是异步 job；状态为 `queued`、`running`、`cancelling`、`cancelled`、`completed` 或 `failed`。

### 13.9 GET `/api/evaluation/task-graph/batch`

可选 query `limit`，返回最近任务图测评任务 `{"jobs": [...]}`。

### 13.10 GET `/api/evaluation/task-graph/batch/{job_id}`

返回实时进度、逐次 run、逐例聚合和模型总分，也包含 LLM/cache 使用量、失败阶段及结构校验诊断。

### 13.11 POST `/api/evaluation/task-graph/batch/{job_id}/cancel`

当前模型调用完成后停止继续调度。不存在返回 404 `task_graph_batch_evaluation_not_found`。

## 14. GM 决策枚举

### 14.1 action

| 值 | 说明 |
| --- | --- |
| `silence` | 不发言，忽略本消息的内部影响 |
| `hold` | 不发言，继续观察未决状态 |
| `ask_clarification` | 群内请求澄清 |
| `private_confirm` | 私聊相关人确认 |
| `group_sync` | 群内同步共识 |
| `update_task` | 只更新内部任务 |
| `create_agent_task` | 已授权直接派发 Agent |
| `suggest_agent_task` | 建议人类确认后交给 Agent |
| `risk_reminder` | 群内风险提醒 |
| `escalate` | 升级处理 |

### 14.2 external_action

```text
none
group_message
private_message
dispatch_agent
suggest_agent
escalate
```

### 14.3 internal_policy

```text
ignore
observe
await_confirmation
commit
clarify
sync
remind
escalate
dispatch_agent
suggest_agent
```

### 14.4 state_effect

```text
none
new_intent_track
update_intent_track
commit_task
ignore
```

## 15. Intent 和任务状态枚举

### 15.1 TaskEvent operation

```text
propose_update
commit_update
require_confirmation
```

### 15.2 TaskEvent link_type

```text
new_intent
candidate
task
```

### 15.3 formation_signal

```text
none
task_proposed
task_confirmed
task_rejected
```

### 15.4 Candidate status

```text
pending
merged
ignored
```

### 15.5 Candidate track_state

```text
pending_new_intent
awaiting_task_confirmation
ready_to_promote
merged_into_task
pending_task_change
reopened_task_change
ignored
```

### 15.6 Agent Task 状态

Core 产生：

```text
pending_human_confirmation
ready_to_plan
planning
planned
planning_blocked
awaiting_dispatch_authorization
ready_to_dispatch
dispatching
dispatched
dispatch_failed
```

执行引擎回写或映射：

```text
accepted
queued
running
blocked
completed
failed
cancelled
```

## 16. HTTP 状态码

| 状态码 | 场景 |
| --- | --- |
| 200 | 成功，包括幂等重复事件 |
| 202 | IM 事件已进入 durable inbox，需轮询 receipt |
| 400 | 文本为空、模型不可用、非法 preset source 或业务参数错误 |
| 403 | 生产模式禁止 Mock/不安全调试路径 |
| 404 | 群、Candidate、任务、outbox、preset 或 batch job 不存在 |
| 409 | IM sequence 乱序、审核/规划状态冲突、租约或版本不匹配 |
| 422 | Pydantic 字段或枚举校验失败 |
| 500 | 未处理的模型、上下文、数据库或内部异常 |
| 503 | durable inbox、持久化、远程依赖或生产必需能力不可用 |

## 17. 推荐接入流程

### 17.1 IM Connector

```text
收到平台 webhook
  -> 生成并持久化稳定 eventId
  -> 映射 sender.id、mentions、reply/thread
  -> POST /api/v1/im/events
  -> 200 时保存响应中的 groupKey 和结果
  -> 202 时保存 receiptId/Location，并轮询 GET /api/v1/im/events/{receipt_id}
  -> receipt completed 后再消费其 groupKey/result；failed 时按 retryable 分类处理

后台 relay
  -> POST /api/v1/outbox/claims 原子领取
  -> 按 mode 调用群发、私聊或升级 API
  -> 使用 outbox.id 作为平台幂等键
  -> 成功 POST /outbox/{id}/ack
  -> 失败 POST /outbox/{id}/fail 并给出 retryAfterSeconds
```

### 17.2 记忆与上下文引擎

```text
提供 POST /v1/context/query
  -> 按 groupKey 检索短期消息、摘要和长期记忆
  -> 返回 ContextBundle

消费 memory outbox
  -> 以 outbox.id 去重
  -> 保存原始消息和分析结果
  -> 异步抽取稳定事实、成员偏好和历史决策
  -> 必要时 PUT /api/v1/groups/{group_key}/context
```

### 17.3 任务拆解与执行引擎

```text
消费 task outbox
  -> gm.task.upserted: 按 task.id upsert
  -> gm.agent-task.proposed: 展示给人类，不执行
  -> gm.agent-task.planning-requested: 生成和校验执行图
  -> POST /groups/{groupKey}/agent-tasks/{agentTaskId}/plan-events 回报 planned/blocked
  -> gm.agent-task.dispatch-requested: 按 agentTask.id + graphSha256 创建 execution
  -> gm.goal-execution.*-requested: 按 commandId + goalRevision 创建、修订、暂停或取消执行

执行状态变化
  -> POST /api/v1/task-events
  -> Goal 命令使用 POST /api/v1/goal-events
  -> 每次变化使用唯一且重试稳定的 eventId
```

## 18. cURL 示例

开发环境写入一条无需真实模型的测试消息（生产模式会拒绝 `forceMock=true`）：

```bash
curl -X POST http://127.0.0.1:3030/api/v1/im/events \
  -H "Content-Type: application/json; charset=utf-8" \
  -d '{
    "eventId":"evt-test-1",
    "tenantId":"demo",
    "platform":"generic-im",
    "conversation":{"id":"group-1","name":"测试群"},
    "messageId":"m-1",
    "sender":{"id":"u-1","displayName":"Alice"},
    "content":{"text":"收到"},
    "forceMock":true
  }'
```

观察指定群的 IM outbox（Relay 应使用 claims 接口）：

```bash
curl "http://127.0.0.1:3030/api/v1/outbox?channel=im&status=pending&groupKey=grp_15a2c&limit=100"
```

OpenAPI 交互文档：

```text
http://127.0.0.1:3030/docs
```
