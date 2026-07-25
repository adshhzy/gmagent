# GM Agent API 接口参考

本文档以当前 FastAPI 实现为准，覆盖外部微服务 API、事件结构、状态枚举、错误码和 WebUI 兼容 API。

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

当前代码没有内置鉴权。生产部署必须由 API Gateway、反向代理或服务网格提供：

- 服务身份认证或 mTLS
- tenant 访问控制
- 请求大小和频率限制
- `forceMock` 字段剥离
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
| POST | `/api/v1/groups/{group_key}/reset` | 重置单群运行时 |
| PUT | `/api/v1/groups/{group_key}/context` | 推送 ContextBundle |
| PUT | `/api/v1/groups/{group_key}/members` | 更新群成员和权限 |
| POST | `/api/v1/groups/{group_key}/candidates/{candidate_id}/confirm` | 确认意图轨迹 |
| POST | `/api/v1/groups/{group_key}/candidates/{candidate_id}/reject` | 拒绝意图轨迹 |
| POST | `/api/v1/im/events` | 写入原始 IM 消息事件 |
| GET | `/api/v1/outbox` | 拉取待投递事件 |
| POST | `/api/v1/outbox/{item_id}/ack` | 确认投递成功 |
| POST | `/api/v1/outbox/{item_id}/fail` | 记录投递失败 |
| GET | `/api/v1/integration/overview` | 获取集成通道统计 |
| POST | `/api/v1/task-events` | 回写任务执行状态 |
| POST | `/api/v1/groups/{group_key}/task-decompositions` | 将 AgentTask 或详细任务编译为 MAOS 执行图 |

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
| POST | `/api/demo` | 整段运行一个预设 |
| POST | `/api/reset` | 重置当前群 |
| GET | `/api/evaluation` | 当前单样本评分 |
| GET/POST | `/api/evaluation/batch` | 查询或启动批量测评 |
| GET | `/api/evaluation/batch/{job_id}` | 批量任务详情 |
| POST | `/api/evaluation/batch/{job_id}/cancel` | 取消批量任务 |
| POST | `/api/evaluation/human-action` | 应用黄金集人工动作 |

外部系统应使用 `/api/v1`。兼容 API 的行为可能随 WebUI 演进。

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
    "external-context",
    "collaboration-outbox",
    "memory-observation-outbox",
    "task-command-outbox",
    "task-execution-receipts"
  ],
  "defaultGroupKey": "grp_8db645dd0e1f99cae1af"
}
```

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

### 5.4 POST `/api/v1/groups/{group_key}/reset`

请求体为空。清除消息、任务、Candidate、决策、LLM 调用、Agent Task、Context、sequence、幂等记录和
outbox；保留群身份、成员和模型。响应为重置后的完整 state。

### 5.5 PUT `/api/v1/groups/{group_key}/members`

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

### 5.6 PUT `/api/v1/groups/{group_key}/context`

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
| `eventType` | enum | 否 | `message.created` | 当前只支持该值 |
| `tenantId` | string | 否 | `default` | 租户 ID |
| `platform` | string | 否 | `generic` | IM 平台标识 |
| `conversation` | ConversationRef | 是 | - | 群和 thread |
| `messageId` | string | 是 | - | 原始消息 ID |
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

成功响应：

```json
{
  "schemaVersion": "1.0",
  "eventId": "evt_20260715_000031",
  "group": {
    "groupKey": "grp_15a2c4d5e6f7a8b9c0d1",
    "tenantId": "company-a",
    "platform": "teams",
    "groupId": "group-product-release",
    "displayName": "产品发布协作群",
    "memberCount": 8,
    "model": "gpt-5.4-mini",
    "createdAt": "...",
    "updatedAt": "..."
  },
  "duplicate": false,
  "analysis": {
    "message": {},
    "prefilter": {},
    "analyzed": true,
    "model": {},
    "skill_result": {},
    "merge_result": {},
    "snapshot": {}
  },
  "context": {"source": "remote", "remoteConfigured": true},
  "emittedOutboxIds": ["out_5fb30c...", "out_b54142..."],
  "processedAt": "2026-07-15T02:20:32+00:00"
}
```

prefilter 跳过时 `analysis.analyzed=false`，没有 model、skill_result 和 merge_result，但仍产生 memory outbox。

#### 幂等

幂等 key 为 `im:{groupKey}:{eventId}`。相同 key 重投不会再次调用上下文服务、LLM 或写 outbox；服务
返回首次完整响应并把 `duplicate` 改为 `true`。同一 messageId 但不同 eventId 不视为重复。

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

HTTP 状态为 409。无法提供每群连续序号的平台应省略 sequence，服务按到达顺序处理。

`context.source` 可能为 `remote`、`cached` 或 `cached-fallback`。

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

## 8. Outbox API

### 8.1 GET `/api/v1/outbox`

| 参数 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `channel` | string/null | null | `im`、`memory`、`task` |
| `status` | string/null | `pending` | `pending`、`delivered`、`failed`，空字符串表示全部 |
| `groupKey` | string/null | null | 只读取一个群 |
| `limit` | integer | 100 | 1 到 500 |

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
      "createdAt": "...",
      "updatedAt": "...",
      "deliveredAt": null
    }
  ]
}
```

按 createdAt 升序返回，提供 at-least-once 语义。读取不会 claim，当前版本要求每个 channel 只有一个
活跃 relay，或由 relay 自行选主。

### 8.2 POST `/api/v1/outbox/{item_id}/ack`

```json
{"consumer": "teams-connector-1", "deliveryId": "teams-msg-991"}
```

status 设为 delivered，attempts 加 1，并记录 consumer、deliveryId 和 deliveredAt。

### 8.3 POST `/api/v1/outbox/{item_id}/fail`

```json
{
  "consumer": "teams-connector-1",
  "error": "HTTP 429 rate limited",
  "retryable": true
}
```

retryable 为 true 时保持 pending；否则设为 failed。attempts 加 1，错误截断到 2000 字符。

ack/fail 返回更新后的 item；不存在返回 404 `outbox_item_not_found`。

### 8.4 GET `/api/v1/integration/overview`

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
  "mode": "group_message",
  "targetScope": "group",
  "targetUser": null,
  "content": "当前截止时间存在两个版本，请负责人确认最终时间。",
  "reason": "deadline has competing values",
  "reasonCodes": ["competing_values", "requires_human_confirmation"],
  "confidence": 0.93
}
```

mode 可能为 `group_message`、`private_message`、`suggest_agent`、`escalate`。Agent 直接派发走 task outbox。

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

### 9.5 `task / gm.agent-task.dispatch-requested`

结构同 proposed，但 `requiresHumanConfirmation=false` 且 Agent Task 状态为 `ready_to_dispatch`。任务执行
引擎可以按 agentTask.id 幂等创建 execution。

### 9.6 `memory / gm.task-execution.observed`

包含原始 executionEvent 和 GM Core 更新后的 `changed.task/changed.agentTask`，供记忆引擎保存结果。

## 10. 任务执行回执

### POST `/api/v1/task-events`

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

## 11. 外部 Context Engine 拉取契约

配置 `GM_CONTEXT_ENGINE_URL=http://context-engine:3040` 后，GM Core 调用：

```http
POST http://context-engine:3040/v1/context/query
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
- caseIds 为空表示运行选定难度的全部样本。
- 每个样本使用独立 Engine，不影响 WebUI 当前群。

job 状态包括 `queued`、`running`、`cancelling`、`cancelled`、`completed`、`failed`。

### 13.3 GET `/api/evaluation/batch`

可选 query `limit`，默认 20。返回 `{"jobs": [...]}`。

### 13.4 GET `/api/evaluation/batch/{job_id}`

返回实时进度、逐例结果、聚合分数、token、延迟、重试、失败和 Mock fallback。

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
ready_to_dispatch
```

执行引擎回写：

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
| 400 | 文本为空、模型不可用、非法 preset source 或业务参数错误 |
| 404 | 群、Candidate、任务、outbox、preset 或 batch job 不存在 |
| 409 | IM sequence 乱序、Candidate 状态不允许操作 |
| 422 | Pydantic 字段或枚举校验失败 |
| 500 | 未处理的模型、上下文、数据库或内部异常 |

## 17. 推荐接入流程

### 17.1 IM Connector

```text
收到平台 webhook
  -> 生成并持久化稳定 eventId
  -> 映射 sender.id、mentions、reply/thread
  -> POST /api/v1/im/events
  -> 保存响应中的 groupKey

后台 relay
  -> GET /api/v1/outbox?channel=im&status=pending
  -> 按 mode 调用群发、私聊或升级 API
  -> 成功 POST /outbox/{id}/ack
  -> 失败 POST /outbox/{id}/fail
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
  -> gm.agent-task.dispatch-requested: 按 agentTask.id 创建 execution

执行状态变化
  -> POST /api/v1/task-events
  -> 每次变化使用唯一且重试稳定的 eventId
```

## 18. cURL 示例

写入一条无需真实模型的测试消息：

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

读取 IM outbox：

```bash
curl "http://127.0.0.1:3030/api/v1/outbox?channel=im&status=pending&limit=100"
```

OpenAPI 交互文档：

```text
http://127.0.0.1:3030/docs
```
