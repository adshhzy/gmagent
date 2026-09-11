# 自然语言组队第二阶段

> 主干集成说明：Formation Session 可以作为独立特殊场景状态机移植，不依赖主干通用意图版本。
> 回复关联、revision、API、存储端口和即时回填见
> [主干 IM 独立集成指南](group-formation-standalone-im-integration.md)。

第二阶段把第一阶段的单次只读推荐升级为可持续交互的 `Formation Session`。用户可以在 API 或原 IM 会话中继续补充约束、切换偏好、指定或排除 Agent、选择方案、取消和恢复。所有变更都持久化并保留版本历史。

自然语言反馈采用“规则解析 + 专用结构化 LLM”混合模式。规则命中的操作提供稳定基线；LLM 负责理解
规则外改写、隐含的团队规模/角色要求以及目标或交付物变化。两者合并后仍由确定性会话状态机执行，
LLM 不能直接选择越权 Agent 或绕过硬约束。

本阶段自身仍不创建真实 IM 群、不邀请成员，也不生成 Goal/Task。完成方案选择后，状态停留在
`selected`，并由已实现的[第三阶段受控建群模块](group-formation-phase-three.md)继续完成发起人确认、必要的
高风险特权审批和执行。

## 能力边界

- 创建有时效的组队会话，默认 24 小时，最长可配置为 30 天。
- 将自然语言反馈转换为结构化 `FormationFeedbackPatch`，支持推荐数量/换批、团队人数范围、预算、联网、数据等级、成本/质量/速度偏好、Agent 和能力增删。
- 每次重新推荐生成不可变的推荐快照；会话版本和推荐版本分别单调递增。
- 支持选择完整覆盖必需能力的当前方案、取消会话、恢复取消/过期会话，以及恢复上一版推荐。
- 以 `expectedRevision` 实现乐观并发控制，以 `sourceMessageId` 实现消息级幂等。
- SQLite 和 PostgreSQL 使用相同的存储协议和数据模型。
- IM 回复优先通过 `replyToMessageId` 关联；没有显式回复时，仅在当前用户恰好存在一个活动会话且文本可明确解析时接管消息。
- 组队创建与反馈消息强制退出通用意图微批，避免误生成 Task/Goal；普通群消息不会被活动会话吞掉。

## 状态与版本

```mermaid
stateDiagram-v2
    [*] --> awaiting_selection: create
    awaiting_selection --> awaiting_selection: feedback / new recommendation revision
    awaiting_selection --> selected: select
    selected --> awaiting_selection: feedback / restore previous
    selected --> selected: select another current option
    awaiting_selection --> cancelled: cancel
    selected --> cancelled: cancel
    awaiting_selection --> expired: expiresAt reached
    selected --> expired: expiresAt reached
    cancelled --> awaiting_selection: restore
    expired --> awaiting_selection: restore
```

`revision` 在任何状态变更时递增；`recommendationRevision` 只在生成或恢复为一个新推荐快照时递增。恢复上一版不会回退版本号，而是把旧快照复制为新的单调版本，避免并发客户端看到时间倒流。

## API

### 创建会话

```http
POST /api/v1/group-formations
Content-Type: application/json
```

```json
{
  "tenantId": "company-a",
  "platform": "teams",
  "purpose": "帮我拉一个 Agent 群分析退款上涨原因并写报告",
  "requesterId": "user-1007",
  "requesterPermissions": [],
  "maxRecommendations": 3,
  "expiresInHours": 24,
  "originGroupKey": "company-a:teams:control-room",
  "sourceMessageId": "message-101"
}
```

返回 `201` 和完整 `GroupFormationSession`。相同 `originGroupKey + sourceMessageId` 的重试返回已有会话，不重复创建。

### 自然语言反馈

```http
POST /api/v1/group-formations/{sessionId}/feedback
Content-Type: application/json
```

```json
{
  "expectedRevision": 1,
  "text": "最多两个，不要联网，成本优先，去掉 ReviewAgent",
  "actorId": "user-1007",
  "sourceMessageId": "message-102"
}
```

下面是可识别反馈的示例，不是要求用户照抄的按钮口令或封闭短语表。确定性规则覆盖高频表达，专用结构化
LLM 负责理解同义改写、隐含人数/角色要求及目的变化，最终仍由服务端约束和目录白名单校验：

- `再给我更多方案`、`给我 5 套方案`、`还有别的方案吗`、`换一批`
- `加入更多 Agent`、`团队再大一点`、`至少 4 个 Agent`、`加到 5 个 Agent`
- `最多两个`、`预算不超过 20 元`
- `不要联网`、`必须联网`
- `内部数据`、`机密数据`
- `成本优先`、`质量优先`、`速度优先`、`均衡`
- `保留 DataAgent`、`去掉 ReviewAgent`
- `增加安全审核`、`不要写作能力`
- `选第二个方案`、`还是上一版`、`取消`、`恢复`

无法唯一解释的反馈返回 `422 group_formation_feedback_ambiguous`。IM 中的显式回复会收到澄清提示；非回复的普通消息则交还通用意图链路。

### 显式选择和生命周期

```http
POST /api/v1/group-formations/{sessionId}/selection
POST /api/v1/group-formations/{sessionId}/cancel
POST /api/v1/group-formations/{sessionId}/restore
GET  /api/v1/group-formations/{sessionId}?includeHistory=true
```

选择请求示例：

```json
{
  "expectedRevision": 2,
  "recommendationId": "gfr_abc123",
  "actorId": "user-1007",
  "sourceMessageId": "message-103"
}
```

`recommendationId` 必须来自当前推荐版本，且方案不能存在必需能力缺口。可选的 `selectedAgentIds` 若传入，必须与推荐方案中的 Agent 集合完全一致，防止客户端注入未审核 Agent。

通用错误契约：

- `403 group_formation_requester_mismatch`：操作者不是会话发起人。
- `404 group_formation_session_not_found`：会话不存在。
- `409 group_formation_revision_conflict`：`expectedRevision` 已过期，响应包含当前版本。
- `409 group_formation_invalid_state:*`：当前状态不允许该操作。
- `422 group_formation_feedback_ambiguous`：自然语言反馈无法唯一映射。

## IM 交互

首次显式消息如“帮我拉个 Agent 群分析退款原因”创建会话并返回方案。后续可直接回复该消息：

```text
用户：最多两个，而且不要联网
GM：返回 revision=2、recommendationRevision=2 的新方案

用户：再给我更多方案，也加入更多 Agent
GM：在同一会话中返回最多 5 套更大团队方案

用户：换一批
GM：保留当前约束，返回下一批不同组合

用户：选第二个方案
GM：保存选择，状态变为 selected

用户：取消
GM：状态变为 cancelled

用户：恢复
GM：重新进入 awaiting_selection，并续期 24 小时
```

下行 `gm.collaboration.requested` 和 memory outbox 都携带：

```json
{
  "groupFormationSession": {
    "sessionId": "gfs_...",
    "status": "awaiting_selection",
    "revision": 2,
    "recommendationRevision": 2
  }
}
```

客户端应把 GM 的推荐消息 ID 保存为可回复目标，并在卡片操作中始终提交最新 `revision`。

## 持久化模型

第二阶段新增三张表：

- `group_formation_session`：当前会话投影、所有权、状态、版本、当前 brief/推荐、选择和过期时间。
- `group_formation_recommendation`：按 `session_id + recommendation_revision` 保存不可变推荐快照。
- `group_formation_event`：保存 `session_created`、`feedback_applied`、`recommendation_selected`、`session_cancelled`、`session_expired`、`session_restored` 等审计事件。

会话更新和事件/推荐快照写入在一个数据库事务内完成。更新 SQL 带 `WHERE revision = expectedRevision`；竞争写入只有一个成功，其余返回版本冲突。SQLite 使用 `BEGIN IMMEDIATE` 和进程写锁，PostgreSQL 使用原子 `UPDATE ... RETURNING`。

## 关键代码

- `gmagent/group_formation/feedback.py`：自然语言反馈解析与 patch 应用。
- `gmagent/group_formation/service.py`：会话状态机、版本、幂等、授权和推荐修订。
- `gmagent/group_formation/schema.py`：第二阶段 API 和持久化契约。
- `gmagent/integration_store.py`、`gmagent/postgres_store.py`：双存储实现。
- `gmagent/core_service.py`、`gmagent/async_processing.py`：IM 多轮路由和严格串行处理。
- `tests/test_group_formation_sessions.py`：生命周期、并发冲突、API、IM、过期和批处理隔离测试。

## 生产接入注意事项

- 当前 API 中的 `requesterId/actorId` 是服务契约字段；接入网关时应由认证身份注入，不能信任终端自报值。
- `sourceMessageId` 应使用平台稳定消息 ID，确保重试幂等。
- PostgreSQL 若关闭自动建表，需要把三表 DDL 纳入正式迁移流程。
- 本阶段不会执行建群。第三阶段应在 `selected` 后增加审批、策略复核、平台适配器、补偿事务和最终群 ID 回写，不能直接复用只读选择接口产生外部副作用。
