# GM Agent Core 微服务接口

更完整的代码与运行时说明见 [项目结构与架构说明](project-structure.md)，逐字段接口契约、响应示例、
错误码和接入流程见 [API 接口参考](api-reference.md)。

## 1. 服务边界

GM Agent Core 负责群聊任务意图识别、意图轨迹合并、正式任务投影、协作介入决策和 Agent
任务建议。它不直接调用 IM SDK、不负责长期记忆抽取，也不在 API/Intent
Worker 事务中执行任务。独立 Task Execution Dispatcher 负责规划、幂等提交和状态回写，
Temporal Execution Core 负责实际执行。

四个系统的状态所有权如下：

| 系统 | 权威状态 | 与 GM Agent 的契约 |
| --- | --- | --- |
| 外部 IM | 群、成员稳定 ID、消息顺序、消息投递结果 | 写入 `/api/v1/im/events`；消费 `im` outbox |
| 记忆与上下文引擎 | 短期完整聊天、长期记忆、成员画像 | 响应 `/v1/context/query` 或推送 ContextBundle；消费 `memory` outbox |
| GM Agent Core | 意图轨迹、当前任务投影、GM 决策、Agent 任务建议 | 本文定义的 API |
| Task Execution Dispatcher | 规划检查点、派发租约、图 SHA、提交键和 execution ID | 消费目标 `task` outbox；调用规划/执行 API；回写 plan/task events |
| 任务执行引擎 | workflow、节点进度、结果与失败 | 接收 Dispatcher 的幂等提交并提供任务查询/取消 |

`tenantId + platform + conversation.id` 唯一确定一个群聊运行时。每群有独立消息窗口、意图轨迹、
任务、成员权限、上下文和串行处理锁，不同群可并行处理。

### 1.1 自然语言建群的独立边界

`collaboration.group_formation` 是运行在通用意图识别之前的独立特殊场景模块。它拥有专用结构化 LLM、
Agent Directory、Formation Session、推荐快照和 Provisioning Plan，不依赖当前主干采用哪一版 Intent
Schema。模块命中后短路通用意图链路；未命中返回 `None`，原消息继续进入主干现有意图模块。

因此仍使用旧版意图识别的主干可以单独移植该模块，而不合并 Prompt 或升级 TaskDelta。推荐的代码边界、
异步受理、回复关联、API、表结构和迁移清单见
[自然语言建群主干 IM 独立集成指南](group-formation-standalone-im-integration.md)。模块内部设计见
[自然语言建群特殊场景子模块](special-scenario-group-formation-module.md)。

## 2. 入站 IM 事件

`POST /api/v1/im/events`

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
    "threadId": "thread-release-0715"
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
    "attachments": []
  },
  "timestamp": "2026-07-15T10:20:31+08:00",
  "sequence": 31,
  "traceId": "trace_aa72",
  "members": []
}
```

- `eventId` 用于幂等，同一群重投会返回首次结果并标记 `duplicate=true`，不会再次调用 LLM。
- `sender.id` 是权限和身份关联依据，`displayName` 只用于显示和自然语言理解。
- `sequence` 可选，但一旦提供，必须是该群内连续递增序号。缺口或旧序号返回 HTTP 409，connector
  应先补投缺失消息。没有可靠群内序号的 IM 不应填写该字段。
- `mentions` 使用稳定成员 ID；reply/thread 信息会进入模型上下文，用于区分任务归属和指代。
- `members` 可在成员变化时携带完整快照；也可单独调用成员接口。

只要配置了异步处理，默认响应就是 HTTP 202、`receiptId`、`status=queued`、`Location` 和
`Retry-After`，无论 Worker 是内嵌还是独立进程。Connector 应轮询
`GET /api/v1/im/events/{receipt_id}`，直到 `completed`、`failed` 或 `superseded`。仅本地
兼容调试可使用 `?wait=true` 同步返回预过滤、LLM、状态合并和 outbox 结果；编辑事件必须走异步入口。
相同 eventId 重投复用同一 durable inbox/receipt，不会重复调用 LLM。

## 3. 上下文与记忆接口

### 拉取模式

设置 `GM_CONTEXT_ENGINE_URL` 后，GM Agent 会调用：

`POST {GM_CONTEXT_ENGINE_URL}/v1/context/query`

请求包含群身份、当前消息和数量限制。上下文引擎返回：

```json
{
  "schemaVersion": "1.0",
  "contextVersion": "ctx-20260715-91",
  "recentMessages": [
    {
      "id": "msg_8920",
      "groupId": "group-product-release",
      "author": "Bob",
      "authorId": "user_1020",
      "text": "报告要覆盖退款和优惠券。",
      "timestamp": "2026-07-15T10:10:00+08:00"
    }
  ],
  "conversationSummary": "发布报告口径正在收敛。",
  "longTermMemories": [
    {"id": "mem_77", "text": "Alice 是产品发布决策人", "confidence": 0.96}
  ],
  "memberProfiles": [],
  "activeTaskReferences": [],
  "generatedAt": "2026-07-15T10:20:30+08:00"
}
```

远程调用失败时使用最近一次缓存，并在响应 `context` 中标记 `cached-fallback`。长期记忆只用于
消歧，不能单独创建、提交或覆盖任务；当前消息的直接证据优先。

### 推送模式

`PUT /api/v1/groups/{group_key}/context`

请求体同 ContextBundle。适合上下文引擎主动刷新摘要或长期记忆。

GM Agent 每处理一条消息都会产生 `gm.conversation.observed` memory outbox，包含原消息、prefilter、
抽取事件和 GM 决策，供记忆引擎异步提取中长期记忆。

## 4. 输出 outbox

普通观察接口：

`GET /api/v1/outbox?channel=im&status=pending&groupKey=...&limit=100`

Relay 必须使用原子领取接口，不能先 list 再发送：

`POST /api/v1/outbox/claims`

```json
{
  "consumer": "teams-connector-1",
  "channel": "im",
  "limit": 10,
  "leaseSeconds": 30,
  "eventTypes": ["gm.collaboration.requested"]
}
```

成功领取的记录进入 `delivering`，带 `leaseOwner/leaseUntil`。同一 channel
内同群只领取最早一条，不同群可并行；Relay 崩溃后过期租约会自动重新变为
`pending`，超过最大尝试次数则进入 `failed`。

通道和事件类型：

| channel | eventType | 消费方 |
| --- | --- | --- |
| `im` | `gm.collaboration.requested` | IM connector 发送群聊、私聊或升级消息 |
| `memory` | `gm.conversation.observed` | 记忆引擎抽取和持久化记忆 |
| `memory` | `gm.task-execution.observed` | 记忆引擎记录执行结果 |
| `task` | `gm.task.upserted` | 任务引擎同步正式任务投影 |
| `task` | `gm.agent-task.proposed` | 编排层请求人类确认，不得直接执行 |
| `task` | `gm.agent-task.planning-requested` | 已授权复杂 Goal 请求生成并校验执行图，尚不可直接执行 |
| `task` | `gm.agent-task.planning-blocked` | 规划输入、群能力或执行图校验阻塞，需人工处理 |
| `task` | `gm.agent-task.dispatch-requested` | 执行图已验证并获授权，Dispatcher 可幂等提交 |
| `task` | `gm.goal-execution.requested` | 单 Agent 或轻量服务执行请求 |
| `task` | `gm.goal-execution.revision-requested` | 按新 Goal revision 修订/重编译执行 |
| `task` | `gm.goal-execution.cancel-requested` | 取消尚未完成的轻量服务执行 |
| `task` | `gm.goal-execution.suspend-requested` | 暂停尚未完成的轻量服务执行 |
| `task` | `gm.task.revalidation-requested` | 撤回或证据变化后要求下游重新校验 |
| `memory` | `gm.agent-task.plan-observed` | 记录 Dispatcher 规划结果和图版本 |
| `memory` | `gm.goal-execution.observed` | 记录 Goal 执行器的可信回执 |

`eventTypes` 可选。Dispatcher 使用它只领取规划、派发和 Goal 命令事件，因此同群更早但不属于
Dispatcher 的 `gm.task.upserted` 不会阻塞其消费。对相同 eventType 的同群事件仍保持先进先出。

投递成功：

`POST /api/v1/outbox/{id}/ack`

```json
{"consumer": "teams-connector-1", "deliveryId": "teams-msg-991"}
```

投递失败：

`POST /api/v1/outbox/{id}/fail`

```json
{
  "consumer": "teams-connector-1",
  "error": "rate limited",
  "retryable": true,
  "retryAfterSeconds": 30
}
```

长时间投递可调用 `POST /api/v1/outbox/{id}/lease/renew` 续租。不可重试错误或达到
`GM_OUTBOX_MAX_ATTEMPTS` 的记录进入 failed，可由运维调用
`POST /api/v1/outbox/{id}/replay` 重放。

outbox 提供 at-least-once 语义。内置 Relay 使用 outbox `id` 作为 HTTP
`Idempotency-Key`；最终 IM Adapter 仍必须用该 ID 去重。独立 Relay 的部署与 Webhook
信封见 [出站 Relay](outbox-relay.md)。

## 5. 任务执行回执

`POST /api/v1/task-events`

```json
{
  "schemaVersion": "1.0",
  "eventId": "task_evt_301",
  "groupKey": "grp_15a2c4...",
  "taskId": "task_17a9",
  "agentTaskId": "agent_task_88c1",
  "executionId": "execution_20260715_22",
  "status": "running",
  "progress": 0.45,
  "occurredAt": "2026-07-15T10:30:00+08:00"
}
```

状态支持 `accepted`、`queued`、`running`、`blocked`、`completed`、`failed`、`cancelled`。该通道是
任务执行引擎的可信事实回执，不再经过 LLM。`blocked/failed` 会额外生成带错误原因的 IM 风险提醒。

Goal 执行命令使用 `POST /api/v1/goal-events` 回报，额外要求 `goalId` 和 `commandId`。Core 按
eventId 幂等，并用 Goal revision/command ID 隔离迟到结果，避免旧 execution 覆盖已修订的 Goal。

Dispatcher 完成拆解后调用
`POST /api/v1/groups/{group_key}/agent-tasks/{agent_task_id}/plan-events`，回报 `planned` 或
`blocked`、图 ID/SHA/URI、校验报告和 `dispatchReady`。只有 planned 且 dispatchReady 的任务才会产生
`gm.agent-task.dispatch-requested`。按需直接触发拆解可调用
`POST /api/v1/groups/{group_key}/task-decompositions`；完整契约见
[任务拆解模块](task-decomposition.md)。

## 6. 管理与 WebUI 接口

- `GET /api/v1/special-scenarios/modules`：发现自然语言建群等独立模块。
- `GET /api/v1/special-scenarios/gateway`：查看规则 claim、LLM 精判和通用意图回退计数。
- `GET /api/v1/special-scenarios/instances/{id}?scenarioType=...`：查询统一实例投影。
- `POST /api/v1/group-formations/recommendations`：一次性只读 Agent 团队推荐。
- `POST /api/v1/group-formations`：创建可多轮调整的 Formation Session。
- `POST /api/v1/group-formations/{id}/feedback|selection|cancel|restore`：会话交互。
- `POST /api/v1/group-formations/{id}/provisioning-plans`：从 selected 方案创建受控建群计划。
- `GET/POST /api/v1/group-provisioning-plans/{id}/...`：查询、审批、执行、重试和取消计划。
- `POST /api/v1/groups`：预注册群运行时。
- `GET /api/v1/groups`：列出群运行时，WebUI 的群选择器使用此接口。
- `GET /api/v1/groups/{group_key}/state`：读取一个群的完整状态。
- `GET /api/v1/groups/{group_key}/processing-overview`：读取 durable inbox 各状态与待处理总数。
- `GET /api/v1/im/events/{receipt_id}`：读取异步入站事件进度和最终结果。
- `PUT /api/v1/groups/{group_key}/members`：更新稳定成员 ID、类型、角色和决策权限。
- `PUT /api/v1/groups/{group_key}/context`：推送带版本的 ContextBundle。
- `POST /api/v1/groups/{group_key}/reset`：只清空目标群运行状态。
- `DELETE /api/v1/groups/{group_key}`：删除非默认群及其运行数据。
- `POST /api/v1/groups/{group_key}/candidates/{candidate_id}/confirm|reject`：人工审核意图轨迹。
- `POST /api/v1/groups/{group_key}/agent-tasks/{agent_task_id}/confirm`：确认 Agent Task 并进入规划/授权流程。
- `POST /api/v1/groups/{group_key}/agent-tasks/{agent_task_id}/plan-events`：Dispatcher 回写规划结果。
- `POST /api/v1/groups/{group_key}/task-decompositions`：生成并验证任务执行图。
- `POST /api/v1/task-events`、`POST /api/v1/goal-events`：回写普通任务与 Goal 执行事实。
- `GET /api/v1/integration/overview?groupKey=...`：读取三类 outbox 积压和上下文版本。
- `GET /healthz`：进程健康检查。

旧 `/api/messages`、`/api/state`、`/api/reset` 等 WebUI API 保留，并通过 `groupKey` 查询参数转发到
同一个 Core Service。它们是页面兼容接口，新 IM connector 应使用版本化 `/api/v1` 契约。

主 WebUI 和独立 `/chat-simulator` 群聊模拟器会额外读取当前群的 `im` outbox，并把
`gm.collaboration.requested` 渲染成 GM Agent 消息，包括 `direct_answer`、澄清、主动提醒和状态反馈。
查询必须携带当前群的 `groupKey`：

```http
GET /api/v1/outbox?channel=im&status=&limit=500&groupKey=grp_...
```

不要先读取未限定群组的全局前 N 条记录再在前端过滤。Outbox 列表按创建时间升序且受 `limit` 限制，
全局积压超过上限后，这种实现会遗漏较新的群内回复。页面区分群聊、私聊、Agent 建议和升级提醒，
同时显示 `pending/delivered/failed`
投递状态、回复的原消息、关联 Goal、真实 IM `deliveryId` 及失败原因。页面只读展示，不调用 ack，
因此不会冒充或干扰生产 IM Connector；ActionPlan 交互仅作为历史数据缺少 outbox 时的兼容回退。
消息按真实 ISO 时间排序、最新消息位于底部；用户停留在底部时有新消息才自动跟随，查看历史消息时
不会被周期刷新强制拉回底部。

## 7. 部署约束

SQLite 适合单实例开发。多副本部署设置 `GM_AGENT_DATABASE_URL` 使用 PostgreSQL，并让 API 返回
异步 receipt、独立 worker 通过数据库租约处理。实现使用 `FOR UPDATE SKIP LOCKED`、group advisory
lock、消息版本投影和提交前 stale guard：同群串行、跨群并行，撤回/编辑期间的旧 LLM 结果不能落库。
生产部署和容器示例见 [云化存储与异步处理](cloud-async-deployment.md)。外部消费者仍须按 outbox ID
实现幂等。
