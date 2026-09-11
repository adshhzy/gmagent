# 自然语言组队第三阶段：受控建群执行

> 主干集成说明：受控建群是独立的 Provisioning Saga，不依赖通用意图识别。真实 IM 平台需要注入
> `GroupProvisioningAdapter`；完整装配、API 安全和验收见
> [主干 IM 独立集成指南](group-formation-standalone-im-integration.md)。

第三阶段把第二阶段已选择的 Agent 方案转换成一份需确认、可审批、可审计、可重试的
`GroupProvisioningPlan`。发起人确认真实建群副作用后，普通计划可立即执行；高风险计划经特权审批后，
通过平台适配器建群、邀请 Agent、发送欢迎语，并把外部群登记为 GM Agent 的独立运行时群组。

默认实现使用确定性的内存 Mock 适配器，不会调用真实 IM 平台。真实建群必须显式注入实现 `GroupProvisioningAdapter` 的企业平台适配器；服务不会在缺少适配器时静默伪装成外部建群成功。

## 能力边界

- 输入只能来自状态为 `selected` 的第二阶段组队会话，Agent 集合以服务端保存的选择为准，客户端不能在建群请求中替换成员。
- 所有计划都经过 `approved` 审计状态，但普通风险只要求发起人确认真实副作用，不增加特权审批环节。
  `confirmationRequired=true, approvalMode=requester` 表示可由发起人确认并立即执行；高风险计划使用
  `approvalMode=privileged`，要求 `group_formation.approve_high_risk` 权限并停在审批状态。
- 机密/受限数据、需要联网的 Agent、带 `privileged` 或 `destructive` 工具副作用的 Agent 会触发高风险审批。
- `expectedRevision` 提供乐观并发控制，`idempotencyKey` 和 `sourceMessageId` 分别提供业务级和消息级幂等。
- 执行步骤、错误、补偿结果和每次状态变更均持久化为审计事件。
- 外部群创建成功但后续步骤失败时，系统调用适配器删除外部群；补偿失败会保留在计划的步骤和 `lastError` 中，供告警和人工清理。
- 本阶段只建立协作群和成员上下文，不自动创建 Goal/Task，也不自动开始 Agent 执行。

## 端到端流程

```mermaid
flowchart LR
    A["组队会话 selected"] --> B["生成 ProvisioningPlan"]
    B --> C{"风险策略"}
    C -->|"普通"| D["发起人确认"]
    C -->|"高风险"| E["特权审批人审批"]
    D --> F["执行 Saga"]
    E --> F
    F --> G["创建外部群"]
    G --> H["邀请 Agent"]
    H --> I["发送欢迎语"]
    I --> J["登记 GM Runtime Group"]
    J --> K["active"]
    G -.失败.-> L["补偿删除外部群"]
    H -.失败.-> L
    I -.失败.-> L
    J -.失败.-> L
    L --> M["failed，可重试"]
```

### 计划状态机

```mermaid
stateDiagram-v2
    [*] --> pending_approval: create plan
    pending_approval --> approved: approve
    pending_approval --> cancelled: cancel
    approved --> provisioning: execute
    approved --> cancelled: cancel
    provisioning --> active: all steps succeed
    provisioning --> failed: failure + compensation
    failed --> provisioning: retry
    failed --> cancelled: cancel
```

`active` 是终态，不允许重复执行或通过取消接口删除已创建群组。下线或解散群组应作为后续独立生命周期能力实现，避免把“取消尚未执行的计划”和“删除生产群”混成一个高风险操作。

## 执行步骤和幂等

计划内置五个步骤：

1. `create_external_group`
2. `add_agents`
3. `send_welcome`
4. `register_runtime_group`
5. `compensate_external_group`

每个外部步骤收到稳定的幂等键：`{plan.idempotencyKey}:{stepName}`。适配器必须保证相同键的重试不会重复建群、重复邀请或重复发送欢迎消息。执行失败后，计划进入 `failed`；再次调用执行接口会增加 `attempts` 并从头执行。Mock 适配器使用计划 ID 生成稳定外部群 ID，并支持删除后以同一计划安全重建。

建群成功后，GM Runtime Group 包含：

- 发起人：`owner + decision_maker`；
- 被选 Agent：目录中的角色、版本及执行后端元数据；
- 群元数据：`formationSessionId`、`provisioningPlanId`、`externalGroupId`、适配器名称和模式。

这使新群可以直接进入现有多群隔离、消息处理、任务编排和 outbox 链路，同时仍保持零 Goal/Task 的干净初始状态。

## API

生产环境下，本阶段所有创建计划或产生外部副作用的 Provisioning 接口都受
`GM_AGENT_ORCHESTRATION_TOKEN` Bearer Token 保护。开发环境未配置 token 时保持本地兼容行为。
Formation Session API 仍需由主干认证网关提供用户、租户和资源级授权。

### 创建计划

```http
POST /api/v1/group-formations/{sessionId}/provisioning-plans
Authorization: Bearer <token>
Content-Type: application/json
```

```json
{
  "expectedSessionRevision": 3,
  "actorId": "user-1007",
  "displayName": "退款问题分析协作群",
  "idempotencyKey": "refund-analysis-2026-08-16",
  "sourceMessageId": "message-104"
}
```

返回 `201` 和 `GroupProvisioningPlan`。相同 `sessionId + idempotencyKey` 返回同一计划。

### 审批与执行

```http
POST /api/v1/group-provisioning-plans/{planId}/approve
POST /api/v1/group-provisioning-plans/{planId}/execute
POST /api/v1/group-provisioning-plans/{planId}/cancel
```

普通审批请求：

```json
{
  "expectedRevision": 1,
  "actorId": "user-1007",
  "sourceMessageId": "message-105",
  "executeImmediately": true
}
```

高风险审批时，认证网关必须从可信身份声明注入权限，不能接受终端自报权限：

```json
{
  "expectedRevision": 1,
  "actorId": "security-admin-1",
  "actorPermissions": ["group_formation.approve_high_risk"],
  "sourceMessageId": "approval-9001",
  "executeImmediately": true
}
```

`executeImmediately=false` 会停在 `approved`，由执行器随后调用 `/execute`。失败计划可使用其最新 `revision` 再次调用 `/execute`。

### 查询

```http
GET /api/v1/group-formations/{sessionId}/provisioning-plan
GET /api/v1/group-provisioning-plans/{planId}?includeHistory=true
```

带历史的响应同时返回计划当前投影和按版本记录的审计事件。

常见错误：

- `403 group_provisioning_actor_not_allowed`：操作者既不是发起人，也没有管理/高风险审批权限。
- `403 group_provisioning_approval_required`：高风险计划缺少要求的审批权限。
- `404 group_provisioning_plan_not_found`：计划不存在。
- `409 group_provisioning_revision_conflict`：客户端版本过期。
- `409 group_provisioning_invalid_state:*`：当前状态不允许操作。

## IM 交互

用户在第二阶段选定完整方案后，可以回复：

```text
用户：确认建群
```

普通计划会在同一次交互中创建、记录发起人确认并执行，回复中包含外部群 ID、内部 `groupKey` 和计划号。
高风险计划只生成 `pending_approval` 计划，并提示所需权限；特权审批通过 API 或可信的审批工作流执行。

高置信常用表达先由确定性规则识别；更口语化的“按第二套直接建群”“这套认可，请落实”由专用结构化
LLM 判断是否为确认、是否同时选择某个方案。LLM 输出仍需通过会话版本、方案 ID、发起人身份和状态校验。
没有可识别选择时只返回澄清；没有已选方案或同句完成“选择并确认”时的合法方案时，不产生外部副作用。

### 群聊模拟器演示

打开 `/chat-simulator`，载入任意带人类成员的测试群，然后以该成员身份发送：

```text
帮我拉个 Agent 群分析退款上涨原因并写报告
```

模拟器会先即时显示“已受理”，再由服务端 receipt 通过 SSE 异步回填结构化组队卡片，展示候选 Agent、
能力覆盖率、成本、约束和方案分数；SSE 断线可退回 receipt 查询，刷新后可从服务端 receipt 列表恢复。
可以直接点击方案，也可以使用“更多方案”“更多 Agent”“换一批”“最多 2 个”“不要联网”“成本优先”
或任意自然语言继续反馈。选择完成后点击或自然语言表达“确认建群”，页面会展示确认/审批模式、风险状态、
执行步骤和补偿结果；成功后点击“进入新群”即可切换到新建的独立 Runtime Group，并看到发起人和入群 Agent。

高风险计划会停在审批卡片。将发言人切换为具有 `group_formation.approve_high_risk` 权限的成员后，可在开发模拟器中点击“审批并创建”。生产部署仍要求服务端认证网关注入身份与权限，并受 `GM_AGENT_ORCHESTRATION_TOKEN` 保护。

生成计划和真正执行 Saga 前都会重新读取权威 Agent Directory，校验状态、容量、租户、平台、权限、数据
等级、区域和工具副作用。推荐后已失效的 Agent 不会因为旧快照而被拉入真实群。

memory 与 IM outbox 会携带精简上下文：

```json
{
  "groupProvisioningPlan": {
    "planId": "gfp_...",
    "sessionId": "gfs_...",
    "status": "active",
    "revision": 7,
    "externalGroupId": "mockgrp_...",
    "groupKey": "grp_..."
  }
}
```

## 平台适配器

`GroupProvisioningAdapter` 是同步、最小化的端口：

```python
class GroupProvisioningAdapter(Protocol):
    name: str
    mode: str

    def create_group(self, plan, *, idempotency_key): ...
    def add_agents(self, external_group_id, agents, *, idempotency_key): ...
    def send_welcome(self, external_group_id, content, *, idempotency_key): ...
    def delete_group(self, external_group_id, *, idempotency_key): ...
```

真实 Teams、Slack、飞书或企业微信适配器应满足：

- 将租户和平台凭证放在服务端密钥存储中，不写入计划或 `adapterPayload`；
- 在平台支持时使用原生幂等键，否则维护本地“幂等键到外部对象”映射；
- 区分可重试错误、永久错误和限流，并在调用层采用有界退避；
- `delete_group` 必须可重复调用；平台不支持删除时，应实现关闭/归档/移除成员等明确补偿，并返回实际结果；
- 仅返回可审计但不敏感的元数据；
- 注入 `GMAgentCoreService(group_provisioning_service=...)`，不要把 `GM_GROUP_PROVISIONING_MODE` 改为 `external` 后仍使用 Mock。

默认配置：

```env
GM_GROUP_PROVISIONING_MODE=mock
```

如果环境设置为其他模式而代码没有注入适配器，服务会拒绝启动，以避免把模拟结果误报为真实建群结果。

## 持久化和一致性

第三阶段新增两张表，SQLite 与 PostgreSQL 契约一致：

- `group_provisioning_plan`：当前计划投影、审批信息、外部/内部群 ID、执行步骤、尝试次数和错误。
- `group_provisioning_event`：`plan_created`、`plan_approved`、`provisioning_started`、步骤完成、失败、补偿和最终完成事件。

计划更新使用 `WHERE revision = expectedRevision` 的 CAS；投影和审计事件在同一数据库事务内提交。`session_id + idempotency_key` 保证业务创建幂等，`plan_id + source_message_id` 保证消息重放幂等。

同步 Saga 保留兼容。第四阶段已增加独立持久任务队列、`GroupProvisioningWorker`、执行租约、步骤恢复和外部结果核对；慢速平台及 WebUI 使用 `/enqueue` 或 `executeAsync=true`，执行完成后异步回填卡片。详见[第四阶段说明](group-formation-phase-four.md)。

## 关键代码与验证

- `gmagent/group_formation/provisioning.py`：审批策略、状态机、适配器、Saga、补偿和重试。
- `gmagent/group_formation/schema.py`：第三阶段请求、计划和步骤模型。
- `gmagent/integration_store.py`、`gmagent/postgres_store.py`：双存储实现和 CAS。
- `gmagent/core_service.py`：IM 确认、Runtime Group 登记和 outbox 上下文。
- `gmagent/api.py`：计划创建、查询、审批、执行和取消 API。
- `tests/test_group_provisioning.py`：幂等成功、高风险审批、失败补偿与重试、并发保护、API 和 IM 端到端测试。
