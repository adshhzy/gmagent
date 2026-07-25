# GM Agent Core 微服务接口

更完整的代码与运行时说明见 [项目结构与架构说明](project-structure.md)，逐字段接口契约、响应示例、
错误码和接入流程见 [API 接口参考](api-reference.md)。

## 1. 服务边界

GM Agent Core 负责群聊任务意图识别、意图轨迹合并、正式任务投影、协作介入决策和 Agent
任务建议。它不负责直接调用 IM SDK、不负责长期记忆抽取，也不负责实际执行任务。

四个系统的状态所有权如下：

| 系统 | 权威状态 | 与 GM Agent 的契约 |
| --- | --- | --- |
| 外部 IM | 群、成员稳定 ID、消息顺序、消息投递结果 | 写入 `/api/v1/im/events`；消费 `im` outbox |
| 记忆与上下文引擎 | 短期完整聊天、长期记忆、成员画像 | 响应 `/v1/context/query` 或推送 ContextBundle；消费 `memory` outbox |
| GM Agent Core | 意图轨迹、当前任务投影、GM 决策、Agent 任务建议 | 本文定义的 API |
| 任务执行引擎 | 拆解、执行实例、进度、结果与失败 | 消费 `task` outbox；回写 `/api/v1/task-events` |

`tenantId + platform + conversation.id` 唯一确定一个群聊运行时。每群有独立消息窗口、意图轨迹、
任务、成员权限、上下文和串行处理锁，不同群可并行处理。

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

响应包含本次预过滤、LLM 结果、状态合并结果、群状态快照和 `emittedOutboxIds`。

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

`GET /api/v1/outbox?channel=im&status=pending&groupKey=...&limit=100`

通道和事件类型：

| channel | eventType | 消费方 |
| --- | --- | --- |
| `im` | `gm.collaboration.requested` | IM connector 发送群聊、私聊或升级消息 |
| `memory` | `gm.conversation.observed` | 记忆引擎抽取和持久化记忆 |
| `memory` | `gm.task-execution.observed` | 记忆引擎记录执行结果 |
| `task` | `gm.task.upserted` | 任务引擎同步正式任务投影 |
| `task` | `gm.agent-task.proposed` | 编排层请求人类确认，不得直接执行 |
| `task` | `gm.agent-task.dispatch-requested` | 任务执行引擎可进入拆解与执行 |

投递成功：

`POST /api/v1/outbox/{id}/ack`

```json
{"consumer": "teams-connector-1", "deliveryId": "teams-msg-991"}
```

投递失败：

`POST /api/v1/outbox/{id}/fail`

```json
{"consumer": "teams-connector-1", "error": "rate limited", "retryable": true}
```

outbox 提供 at-least-once 语义，消费者必须使用 outbox `id` 去重。`retryable=true` 会保留 pending；
不可重试错误进入 failed。生产部署可由单独 relay worker 轮询这些接口后投递到 Kafka、RabbitMQ
或各系统 webhook。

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

## 6. 管理与 WebUI 接口

- `POST /api/v1/groups`：预注册群运行时。
- `GET /api/v1/groups`：列出群运行时，WebUI 的群选择器使用此接口。
- `GET /api/v1/groups/{group_key}/state`：读取一个群的完整状态。
- `PUT /api/v1/groups/{group_key}/members`：更新稳定成员 ID、类型、角色和决策权限。
- `POST /api/v1/groups/{group_key}/candidates/{candidate_id}/confirm|reject`：人工审核意图轨迹。
- `GET /api/v1/integration/overview?groupKey=...`：读取三类 outbox 积压和上下文版本。
- `GET /healthz`：进程健康检查。

旧 `/api/messages`、`/api/state`、`/api/reset` 等 WebUI API 保留，并通过 `groupKey` 查询参数转发到
同一个 Core Service。它们是页面兼容接口，新 IM connector 应使用版本化 `/api/v1` 契约。

## 7. 部署约束

当前 SQLite 方案适合单实例快速落地。单实例内按群串行、跨群并行。扩展到多个 GM Agent Core
副本时，应将 `group_state`、幂等表和 outbox 迁移到 PostgreSQL，并按 `groupKey` 做一致性路由或
使用数据库行锁；不要让同一群被两个副本无序处理。LLM 调用前后的状态提交必须保持原子，外部
消费者则始终按 outbox ID 做幂等。
