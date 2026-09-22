# 自然语言建群：当前 API 参考

2026-09-22 **GF40兼容性说明**：HTTP形状不变；隐式主题首句进入已有异步操作解析。内部`set/purpose/value`接受模型完整非空用途（≤2000字符），不要求value逐字摘取，但evidence仍须来自当前原文；显式名字/身份/卡片确认协议不变。详见[GF40](group-formation-initial-topic-gf40.md)，不要继续用旧用途逐字校验二次拒绝，亦不能由后台补用途。

2026-09-20 **GF-38 创建权限变更**：新增草稿 `POST /special-scenarios/group-formation/drafts/{id}/confirm-card` 与旧方案 `POST /group-formations/{id}/confirm-card`，普通 events 不再创建。旧 execute/enqueue/reconcile 与 approve(executeImmediately=true) 返回 409 卡片确认要求；纯审批仍保留。标准响应新增 `analysis.cardConfirmation`，区分 applied/created，原语义与 deferred create 分开审计。参数、示例、宿主认证责任、失败恢复与测评迁移见[完整说明](group-formation-card-confirmation-gf38.md)。

2026-09-18 **GF-35 生命周期生成提示**：[说明](group-formation-lifecycle-guidance-gf35.md)。没有新端点、参数、响应字段或 SQL 迁移。仅 legacy 小解析器在无草稿/有暂停草稿时追加模型输入说明，start/resume/query 的执行契约不变；1024 token、3 秒、零重试不变。宿主仍使用真实回执与最新草稿，不得把模型 start 当实际建群成功。候选测试及未解决入口问题见[验证报告](../reports/20260918_gf35_validation.md)。

2026-09-18 GF-34：[零 Agent 与长字段接入说明](group-formation-zero-and-long-fields-gf34.md)。API/SQL 不变；新增进入既有澄清通道的错误码 `pending_resolution_effect_unfulfilled`，位于 `routingTrace.rejectionCode`，`failureStage=execution`，业务整批回滚、`decisionAudit.effectiveOperations=[]`，拒绝元数据可保存。不得把 HTTP 200 当作完成或剥离 opaque 待办。明确 exact0/delta至0 的存储表示仍为 forbidden/target=None；无目标不普遍等于零，clear_target 与 exact0 不互换。重复事件不重复操作或发卡片。

2026-09-17 GF-33：[1024 预算与数量待办完成](group-formation-output-budget-gf33.md)。HTTP/SQL/草稿版本不变；模型上下文 `pendingAmendments.quantityRequirements` 仅投影已有合法的 field/relation/value。新的客观完成冲突返回已有澄清卡片，`routingTrace.rejectionCode` 为 `pending_resolution_quantity_scope_unfulfilled/invalid`，`failureStage=execution`，原提案保留、`decisionAudit.effectiveOperations=[]`。业务回滚但拒绝审计与非执行待办元数据可保存，客户端采用返回的新 revision，不把 HTTP 200 当作业务成功。可选 `quantityCompletionAudit` 标记 `executionDerived=true`，表示既定同槽同值完整重申的派生完成，不是 LLM 新操作或邀请指令。

2026-09-16 GF-32：[待办恢复协议](group-formation-pending-lifecycle-gf32.md)。HTTP 路径、草稿 schemaVersion 与 SQL 不变。内部新增 `resolve_pending/null/complete|partial/[待办ID,本批1起始操作序号...]`；typed 为 `kind=resolve_pending,requirement,mode,actionIndices`。`pendingAmendments` 增加 `textComplete`，原文最多展示 400 字；不完整来源不能声明完整完成。`pendingResolutionAudit` / `resolutionProgress` 是审计，不是执行指令。后端持有的版本、摘要和人选绑定不能由客户端生成；完整恢复必须与所关联修改同事务，创建另行确认。旧 opaque 记录不自动迁移、解析或解除。

2026-09-16 最新：[GF-31 客观执行边界](group-formation-objective-boundary-20260916.md)。HTTP 路径不变；内部模型协议新增成员 preserve、字段 keep、数量 keep_max/keep_target、精确 ID 的 withdraw_pending。Python 嵌入须同步 compiler/host/schema；客户端须保留 opaque 待办，不假定相似续聊可自动消除。历史“原句保护”不再授权后处理语义判断。

2026-09-14 三轮增量：[准备错误与内部身份回答契约](group-formation-three-rounds-20260914.md)。没有新增 HTTP 路径。Python 调用方须识别 FormationPreparationError，HTTP 适配仍由宿主映射；不得把超时/非法提案替换成规则推荐成功。内部 question/p 引用不可当作公开邀请权限。

2026-09-14 第二轮增量：[提案与执行协议对齐](group-formation-proposal-execution-20260914.md)。草稿增加 `maxAgentsSource`，新草稿区分默认推荐大小与系统硬顶；内部操作新增 `defer` 与 `clear_target`。HTTP 端点不变，客户端须按来源显示上限。继续遵守 GF-22，不重写 LLM 决策。验收以[本轮报告](../reports/20260914_proposal_execution_v2_validation.md)为准，以下旧报告保留作历史对照。

2026-09-14 决策权修订（优先于本文以下历史增量）：[LLM 决策保真边界](group-formation-decision-fidelity-20260914.md)。不再由规则把 unrelated/ambiguous 改成编辑、交换替换方向、修补字段/数量、删除查询或控制后执行剩余动作。冲突整体拒绝，合法提案原样编译；新增可选 decisionAudit，不改 HTTP 端点、通用意图和默认协议。当前仍为回归未通过的开发候选，不能因同步就上线；见[本轮验证报告](../reports/20260914_decision_fidelity_validation.md)。历史文中的语义恢复例外已撤销。

2026-09-14追问绑定增量：[当前身份答案与暂停理由](group-formation-followup-bindings-20260914.md)。无新端点或客户端参数；可选诊断 `routingTrace.identityAnswerBinding` 记录 `{reference,candidateId,revision}`，不能作为客户端权限使用。当前名录或追问revision变化时，保存仍返回既有 `draft_revision_conflict`，宿主应刷新卡片而非自动覆盖。部分同名选择只解决指定人，不清空另一人的待办或自动兑现先前确认。

2026-09-13字段保护增量：[字段级保护与冲突恢复](group-formation-field-constraints-20260913.md)。无新端点或客户端参数；`routingTrace`可含`fieldConstraints/constraintField/constraintEvidence`，仅供诊断。`pendingRequirements`新增`reason=field_constraint`，含`remainingFields`和`opaque`；这不是可执行操作。冲突时业务名单和配置不变，但记录待办、更新revision并产生新卡片，宿主须采用最新revision。通过原events提交明确修正，或用既有`withdraw_requirements`/自然语言撤回；不得按reason枚举不认识就过滤掉待办，也不得把待办中的字段直接提交为修改。只有已明确处理的字段可移出待办，未识别余项须撤回。创建仍受这些待办阻断。

2026-09-13候选增量：[类型化协议与有界重读](group-formation-commercial-candidate-20260913.md)，通过服务端 `GM_PARTICIPANT_OPERATION_PROTOCOL=typed/typed_repair` 在隔离环境试验；默认legacy。没有新HTTP参数、端点或数据库迁移。可选routingTrace增加 `semanticCalls/semanticAttempts/repairEnabled/firstPassRawSchemaValid`，前端忽略不认识的诊断字段即可，不得执行模型原始动作。重读不会发布中间名单；最终仍只通过原状态/CAS/创建门禁应用一次。

最新编译修正（2026-09-13）：[续聊矛盾复核与有界恢复](group-formation-semantic-guard-20260913.md)。不增加接口/参数或迁移数据库；`groupDraft.routingTrace`可含`routeRecovery=source_proven_agent_count`、`originalRoute`，成功解析模式可为`llm_ops_route_recovered`。`proposedRoute`/`proposedOperations`继续保留原模型输出，不应将恢复成功统计成原始模型路由正确。

数量追问仍使用已有`pendingQuestions[field=agent_count]`及`requirementId`/`revision`，新增未知基数时询问目标总数，不新增待办repair类型。客户端展示最新问题，答案仍提交events；不得据历史数字自动发送修改。`formatRepairs`可增加`ops.N.value:unwrap_selection_index`、`ops.N.value:unwrap_replacement_singletons`，并不代表已选择、创建或邀请。

上一轮[配置请求与名单保护一致性](group-formation-assignment-policy-20260912.md)继续保留：`normalizations`含`roster_status_to_protection`及`roster_count_keep_to_protection`。名单保护、只读核对和暂停保持不同语义，宿主继续按最新草稿状态渲染。

2026-09-12 后续增量：[格式容错与恢复](group-formation-format-recovery-20260912.md)未新增端点或请求字段；`groupDraft.routingTrace`追加 `rawSchemaValid`、`formatRepairs` 等可选审计信息，`proposedOperations`保留模型原始形状。客户端不可据此跳过确认、revision校验或自行重放操作。

核对日期：2026-09-14。适用统一成员草稿 `participant-draft/2`，含手动添加/移除真人和 Agent、普通/严格 Agent 目标数量策略，以及群名来源、长度与未执行要求保护。本文以当前 `gmagent/api.py`、`integration_schema.py`、`group_formation/participants.py` 和 `member_editor.py` 为准；历史 `gfs_` Agent 推荐会话是另一套兼容 API，不能替代本协议。

本轮接口兼容不代表语义验收通过；最终全量回放存在逐轮退化，发布边界见[验证报告](../reports/20260914_followup_semantics_validation.md)。默认协议不切换。

所有路径默认以 `/api/v1` 为前缀。示例身份、群名、ID 均为虚构；响应示例只列与接入有关的字段，客户端应容忍额外诊断字段。应用启动后的 `/openapi.json` 可核对 HTTP 请求 Schema，但 JSON 字典形式的响应还须结合本文与实际状态校验。

2026-09-12 语义一致性增量不新增端点或请求参数。服务端生成的数量待办可带 `repair={field,missing,value}`；当前 `pendingQuestions` 可带 `requirementId` 绑定唯一待办。宿主按最新 revision 展示问题，通过既有事件接口提交自然语言回答即可，不应直接提交或篡改这些内部状态字段。行为与兼容边界见[本轮说明](group-formation-consistency-20260912.md)。

## 1. 接入前必须确认的边界

- 独立主干接入使用 `POST /special-scenarios/group-formation/events`，保持 `fallbackToCore=false`。不需要升级主干旧意图识别，也不要将建群 Prompt 合并进去。
- HTTP 202 只表示请求已受理，不表示命中建群、不表示推荐成功，更不表示已创建群。必须等待 receipt 终态并检查 `result.handled`、`result.analysis.groupDraft`。
- 最新统一草稿的最终创建仍仅支持本地 Mock。生产环境、`GM_GROUP_PROVISIONING_MODE` 不是 `mock` 或没有 registrar 时，确认后返回 `groupDraft.status=blocked`，说明“尚未接入真人 IM 邀请适配器”。即便纯 Agent 请求使用统一草稿，也遵循此限制。仅注入旧 `GroupProvisioningAdapter` 不能使 participant 路径真实建群。
- 共享 Bearer token 是宿主服务凭证，不是终端用户身份认证。主干/BFF 必须可信地填充身份、租户、来源群、名录和权限；不可让浏览器自报这些字段获得授权。
- 当前通用 receipt/SSE/outbox 等端点没有逐端点的 Bearer/租户鉴权依赖。部署必须通过私网、网关或 BFF 限制访问，不能将整套服务无保护地暴露给终端。

## 2. HTTP 接口总览

下表“token”指端点显式使用 `_require_orchestration_token`，不代表已完成终端用户授权。

| 方法与路径 | 作用 | 正常返回 | token |
| --- | --- | --- | --- |
| `POST /special-scenarios/group-formation/events` | 只运行建群特殊场景 | 默认 202 receipt；`wait=true` 或未装配异步服务时 200 result | 是 |
| `GET /special-scenarios/group-formation/receipts` | 按来源群恢复 receipt 列表 | 200 `{schemaVersion,groupKey,receipts}` | 是 |
| `GET /im/events/{receiptId}` | 查询单个处理回执 | 200 receipt | 否 |
| `GET /im/events/{receiptId}/stream` | 订阅单个处理回执变化 | 200 SSE | 否 |
| `GET /special-scenarios/group-formation/drafts/{draftId}/candidates` | 查询可选成员及当前可编辑草稿 | 200 `{draft,items,nextCursor,total}` | 是 |
| `POST /special-scenarios/group-formation/drafts/{draftId}/actions` | 确定性批量增删或对齐 Agent 数量目标 | 200 result | 是 |
| `GET /outbox` | 查询下行事件 | 200 `{items}` | 否 |
| `POST /outbox/claims` | Relay 领取有租约的下行事件 | 200 `{items}` | 否 |
| `POST /outbox/{id}/lease/renew` | 续租 | 200 outbox item | 否 |
| `POST /outbox/{id}/ack` | 成功投递回执 | 200 outbox item | 否 |
| `POST /outbox/{id}/fail` | 失败及是否重试 | 200 outbox item | 否 |
| `POST /outbox/{id}/replay` | 管理员受控重放 | 200 outbox item | 否 |

没有通用 `GET /special-scenarios/group-formation/drafts/{id}`、草稿列表或 `POST /drafts/{id}/confirm` 接口。选择方案、改名、改用途、暂停、取消、确认等继续走自然语言事件。不能将不存在的接口列入客户端实现。

当前 `GET /special-scenarios/instances/{id}?scenarioType=collaboration.group_formation` 的实例查询实现只覆盖旧 `gfs_`/provisioning，尚不能用它读取 `pgd_` 草稿。可编辑草稿可从 candidates 响应取得；已创建/取消/blocked 的终态从已完成 receipt 或 outbox 读取。不要依靠 candidates 读取终态，它会返回只读错误。

## 3. 认证、作用域与可信输入

受保护接口头：

```http
Authorization: Bearer <由宿主安全存储注入的服务令牌>
Content-Type: application/json
```

`GM_AGENT_ORCHESTRATION_TOKEN` 有值时，缺失/错误 token 返回 401。环境为 `production` 且没有配置此 token 时，受保护接口返回 503；非生产未配置时为了本地兼容不检查 token，这不适用于开放部署。

participant 仓库按 `(tenantId, platform, originGroupKey, requesterId)` 隔离。`groupKey` 是服务根据平台来源群确定的内部 ID，使用 receipt 的 `groupKey` 或 result 的 `group.groupKey`，不是平台的 `conversation.id`，也不是将要创建的新群 ID。

宿主职责：

1. 从登录会话和平台 webhook 验证结果派生 `sender.id`、`tenantId`、`platform`、`conversation.id`。不得直接信任终端提交值。
2. 只提供用户在当前来源下可以使用的真实名录；更新来源群时同步更新成员，不能借用其他群通讯录。
3. `sender.metadata.permissions`、`decisionAuthority`、角色以及可信附件摘要必须来自宿主，不能来自普通聊天内容。对于卡片 actions，服务重新从来源群已保存成员记录取得身份与权限，因此宿主也必须及时同步这份名录。
4. 不向终端下发共享 token，不允许终端调用未鉴权的管理接口；对 receiptId/outboxId 查询再次校验群/租户授权。
5. 普通入站消息不得任意透传客户端构造的 `content.metadata.participantMemberEditor` 或同名控制数据。actions 接口才是本版对外的结构化成员编辑入口。

姓名是检索输入而非平台身份。推荐显示名、岗位、别名都不构成邀请授权；模型返回的名字/ID 必须经服务端目录解析。同名应澄清，找不到的人保留为 unresolved/pending，不允许猜人。

## 4. 自然语言事件入口

### 4.1 Query

`POST /api/v1/special-scenarios/group-formation/events`

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| `wait` | `false` | 有异步处理服务时持久入队；`true` 请求内等待并返回 result。生产交互推荐默认异步。 |
| `fallbackToCore` | `false` | false 时未命中只返回 `handled=false`；true 允许转入本仓库完整 Core，仅供内置宿主兼容，不应作为主干独立接入默认值。 |

未装配异步服务时即便 `wait=false` 也返回 200 同步 result。必须实际启用并启动 worker，不能仅由 query 推断服务已异步执行。

### 4.2 请求体

```json
{
  "schemaVersion": "1.0",
  "eventId": "evt-demo-001",
  "eventType": "message.created",
  "tenantId": "integration-test",
  "platform": "example-im",
  "conversation": {
    "id": "source-room-001",
    "name": "集成验证来源群",
    "conversationType": "group"
  },
  "messageId": "msg-demo-001",
  "sender": {
    "id": "human-owner",
    "displayName": "演示发起人",
    "actorType": "human",
    "roles": [],
    "metadata": {"permissions": []}
  },
  "members": [
    {"id":"human-owner","displayName":"演示发起人","actorType":"human"},
    {"id":"human-qa","displayName":"品控-演示同事","actorType":"human","aliases":["演示同事"],"metadata":{"personName":"演示同事"}}
  ],
  "content": {
    "contentType": "text",
    "text": "建个群讨论产品发布计划，拉上演示同事，再推荐两个Agent",
    "mentions": [],
    "replyToMessageId": null
  },
  "timestamp": "2026-09-11T12:00:00+00:00",
  "messageVersion": 1,
  "forceMock": false
}
```

字段默认值与约束：

| 字段 | 必填/默认 | 说明 |
| --- | --- | --- |
| `eventId`、`messageId` | 必填，非空字符串 | 平台稳定事件与消息 ID；重试不换 ID。 |
| `conversation.id` | 必填，非空 | 稳定来源群 ID。 |
| `sender.id`、`sender.displayName` | 必填；id 非空 | 可信调用者。`actorType` 默认 `human`，枚举 human/agent/system。 |
| `content` | 必填 | 非撤回事件的 text 或 attachments 至少一项非空。 |
| `schemaVersion` | `1.0` | 入站事件版本，独立于草稿版本。 |
| `eventType` | `message.created` | 本专用接口仅接受此类型；edited/recalled 返回 409。 |
| `tenantId` / `platform` | `default` / `generic` | 正式接入应显式设置，不跨租户复用默认值。 |
| `conversation.name` / `threadId` | `null` / `null` | 可选展示名/线程 ID；conversationType 默认 group，也支持 thread。 |
| `members` | `[]` | 非空时使用本轮名单，否则回用来源群当前名录；首次/切群应传可信名单。 |
| `sender.roles` / `aliases` / `metadata` | `[]` / `[]` / `{}` | 目录字段及宿主权限。成员同样使用 ActorRef。 |
| `content.contentType` / `text` | `text` / `""` | contentType 支持 text、markdown。 |
| `content.mentions` / `attachments` / `metadata` | `[]` / `[]` / `{}` | 附件默认不进入建群理解；可信摘要由宿主处理，不能由浏览器自封 trusted。 |
| `content.replyToMessageId` | `null` | 真实回复关联，映射规则见下文。 |
| `timestamp` | 服务端当前 UTC 时间 | 主干应传真实带时区时间，支持续聊证据审计。 |
| `traceId` / `sequence` | `null` / `null` | trace 用于追踪；sequence 若提供应为非负整数且保持该来源处理序列，不可混入全平台序列。 |
| `messageVersion` | `1`，整数 ≥1 | 同版本不可换内容；专用入口不承诺消息编辑协议。 |
| `previousMessageVersion` | `null` | 若提供需 ≥1 且小于 messageVersion；不要用它绕过本入口不支持 edited 的限制。 |
| 顶层 `metadata` | `{}` | 服务会注入 specialScenarioDispatch，调用方不能借此改变专用入口的 fallback 配置。 |
| `forceMock` | `false` | LLM/模型测试控制，不等于真实 IM 建群开关；生产不允许 Mock。 |

异步持久层按来源群与 eventId 去重，并按 `(groupKey,eventType,messageId,messageVersion)` 识别逻辑重复。重复回执可能带 `duplicate=true`、`duplicateBy=message_version`。始终原样重试；同一 ID 或版本不能承载不同操作。同步 `wait=true` 不能替代异步 inbox 的同群顺序与消息版本保护。

### 4.3 受理与完成：三层状态不可混淆

受理示例 HTTP 202，带 `Location: /api/v1/im/events/rcpt_example`；queued/processing 时带 `Retry-After: 1`：

```json
{
  "schemaVersion": "1.0",
  "receiptId": "rcpt_example",
  "eventId": "evt-demo-001",
  "groupKey": "grp_example",
  "messageId": "msg-demo-001",
  "messageVersion": 1,
  "eventType": "message.created",
  "status": "queued",
  "duplicate": false,
  "result": null,
  "error": null,
  "attempts": 0,
  "acceptedAt": "2026-09-11T12:00:00+00:00"
}
```

完成后单 receipt 的 `result` 才是业务结果；同步 200 和成员 actions 200 直接返回这一层，没有额外 `result` 外壳：

```json
{
  "receiptId": "rcpt_example",
  "status": "completed",
  "result": {
    "schemaVersion": "1.0",
    "eventId": "evt-demo-001",
    "group": {"groupKey":"grp_example"},
    "duplicate": false,
    "handled": true,
    "scenarioType": "collaboration.group_formation",
    "analysis": {
      "groupDraft": {
        "schemaVersion": "participant-draft/2",
        "id": "pgd_example",
        "originGroupKey": "grp_example",
        "requesterId": "human-owner",
        "revision": 1,
        "status": "needs_input",
        "purpose": "讨论产品发布计划",
        "displayName": "产品发布协作群",
        "nameSource": "suggested",
        "agentPolicy": "requested",
        "targetAgents": 2,
        "agentTargetPolicy": "ordinary",
        "maxAgents": 3,
        "agentSelectionMode": "proposal",
        "selectedAgentIds": [],
        "executionMode": "disabled"
      },
      "specialScenario": {
        "scenarioType":"collaboration.group_formation",
        "instanceId":"pgd_example",
        "phase":"participants",
        "uiRenderer":"participant_group_formation"
      }
    },
    "emittedOutboxIds": ["out_example"],
    "processedAt": "2026-09-11T12:00:04+00:00"
  }
}
```

宿主分支处理：

| 条件 | 正确处理 |
| --- | --- |
| receipt queued/processing | 保留“已受理/处理中”，不向旧意图分发。 |
| completed 且 `result.handled === false` | 将原始事件交给主干旧意图链路一次。HTTP 版未命中是布尔 false，不是 `None`。 |
| completed 且 `result.handled === true` | 消费本模块结果；包括正常回复、澄清和阻塞，均不再调用旧意图。 |
| `handled=true, discarded=true, reason=participant_group_reset` | 重置使在途结果失效；不回填旧卡片、不当作修改成功、不 fallback。 |
| completed 但 handled 缺失 | 不要等同 false；可能走了 bundled fallback 或其他协议，需按宿主配置检查。 |
| failed | 展示处理错误并走宿主故障策略；不是 unrelated，不能让旧 LLM 口头承诺建群。 |
| superseded/cancelled | 终止这次待回填结果，不展示旧成功卡片。 |

`completed` 表示处理完成，`handled` 表示场景归属，`groupDraft.status` 表示草稿业务状态。三者不是互相替代的成功码。澄清歧义也可能没有 groupDraft，仅有本模块文字/投影。

## 5. 回执查询、SSE 与刷新恢复

### 5.1 单回执与 SSE

```http
GET /api/v1/im/events/rcpt_example
GET /api/v1/im/events/rcpt_example/stream
```

无 query 参数。receipt 包含 status/result/error、attempts、jobId/workerId、acceptedAt/startedAt/completedAt/updatedAt 等字段，部分诊断与计时字段可为空或缺失，未知 token 不能当成 0。

SSE 的事件类型是 `receipt`，每次 data 都是一份完整 receipt，而不是卡片 delta：

```text
event: receipt
data: {"receiptId":"rcpt_example","status":"completed","result":{"handled":true}}
```

实现每 250ms 检查变化，最多 480 次，约 120 秒；终态 completed/failed/superseded/cancelled 会关闭，超时发 `event: timeout`、`data: {}` 后关闭。没有 SSE event id 或 Last-Event-ID 增量重放合同。客户端重连或改轮询即可读取最新完整状态；浏览器原生 EventSource 不宜持有共享服务 token，应走已鉴权 BFF。

### 5.2 来源群回执恢复列表

`GET /api/v1/special-scenarios/group-formation/receipts`

| Query | 必填/默认 | 说明 |
| --- | --- | --- |
| `groupKey` | 必填 | 来源群内部 ID。 |
| `status` | 不传时 queued 和 processing | 数组 query；多个状态重复参数，例如 `status=queued&status=processing&status=failed`。 |
| `limit` | 50，范围 1–200 | 无 cursor 分页接口；不要假设可以恢复无限历史。 |

```json
{"schemaVersion":"1.0","groupKey":"grp_example","receipts":[]}
```

仅列 `collaboration.group_formation` 专用分发回执；没有 requesterId 过滤，因此 BFF 必须控制哪些群成员可以查看何种结果。默认仅用于恢复待处理请求，不是完整草稿列表。

异步服务未装配：列表返回 503 `async_processing_disabled`；单回执/SSE 返回 503 `async_processing_not_configured`。未知 receipt 返回 404 `processing_receipt_not_found`。服务没有本模块专用的“重新执行失败 receipt”HTTP 端点；重投同一事件常返回原 receipt，不应假设它会自动重跑，更不能随意换 ID 重复执行。

## 6. 统一卡片/草稿契约

卡片来源为 `result.analysis.groupDraft` 或 `outbox.payload.groupDraft`，都是完整草稿。以 `(originGroupKey,requesterId,id,revision)` 定位并展示当前状态，切群/切身份/取消本地弹窗必须避免沿用前一个草稿；历史 outbox 不是最新状态本身。不得用晚到的旧 revision 覆盖当前卡片。

| 字段 | 接入含义 |
| --- | --- |
| `schemaVersion` | 输出当前版本 participant-draft/2；模型仍可读 participant-draft/1 旧记录。 |
| `id` / `revision` | pgd_ 草稿 ID / CAS 版本。修改使用当前真实版本。 |
| `status` | draft、needs_input、ready、cancelled、created、blocked。ready 不代表已创建；created/cancelled/blocked 对成员编辑只读。 |
| `purpose` / `displayName` | 群用途与群名独立，不能前端互相覆盖。默认名字不表示用途缺失；新写入显示名为1–40字符，用户超长名称不截断。 |
| `nameSource` | legacy / default / explicit / suggested，分别为旧记录未知来源、占位默认名、用户指定名、系统建议名；见6.2。 |
| `participants` | 当前已解析成员，含 kind、directoryId、displayName、source、sourceReferences、invitationStatus。 |
| `references` / `unresolved` | 输入人员引用与无法解析/需要消歧事项；未知人不可直接藏掉。 |
| `agentPolicy` | not_requested、forbidden、requested。纯真人组群不需要强制补 Agent。 |
| `maxHumans` / `maxAgents` / `maxTotalMembers` | 硬上限。Agent 默认上限 3，产品可配置输入字段限制为 0–8；真人/总人数上限可为 null。 |
| `targetHumans` / `targetAgents` / `targetTotalMembers` | 目标数量，null 是未知/未设，0 个 Agent 有确定含义。总人数/真人统计包括发起人。 |
| `agentTargetPolicy` / `agentTargetHistory` | legacy、ordinary、strict；目标调整历史保留来源和版本。 |
| `agentRecommendation` | 推荐响应，包含 recommendations/brief 等；可能为空。显示方案必须使用该草稿当前推荐。 |
| `agentSelectionMode` | proposal：选整套方案；custom：手动名单不必等于某套推荐。 |
| `selectedAgentIds` / `selectedAgentRecommendationId` | 当前已选 ID，custom 时清除整套推荐 ID。 |
| `manualAgentBrief` / `customAgentSummary` | 手动名单的后端校验约束与真实成本/覆盖摘要；前端不要重算另一份生效名单。 |
| `issues` / `pendingQuestions` / `pendingRequirements` | 冲突、追问与明确未执行要求。未解决事项不因新操作自动丢弃。 |
| `dialogueState` / `lastRelatedAt` | active/paused 与最近相关交互时间；只读查询不续期。 |
| `continuationWindowSeconds` | 草稿展示的续聊窗口；服务路由默认 180 秒，窗口结束不是删除草稿。 |
| `parserMode` / `routingTrace` / `operationNotice` | 可审计操作/模型路径及用户提示；不要把提示文案当状态。 |
| `executionMode` / `externalGroupId` / `groupKey` | 创建模式与结果；Mock 群 ID 不能对外宣称真实平台成功。 |

数量规则：普通“加两个 Agent”随后手动删除一个，目标跟随最新手动 Agent 名单改为 1；“必须恰好两个”等严格要求不静默降低。历史来源不明的目标也不会无条件放宽，可让用户点击 `align_agent_target` 明确以当前名单数量为准。硬上限、真人/总人数目标、其他未处理要求仍保留。用户在手动修改后又提出新的数量要求，旧名单不能覆盖这个更新的要求。

没有“所有消息无限经过一个建群 LLM”的合同：同来源/发起人作用域内先做明确回复、字段指令等快路由，近期弱关联才调用有界小模型；“收到/谢谢”等普通寒暄可直接放行，过窗口不再普遍检查闲聊，明确建群续接仍可找回草稿。多个草稿不能猜目标，宿主应支持引用卡片。当前无独立定时器自动向群里发送“草稿过期”消息，不要在集成说明中承诺该行为。

### 6.1 回复关联必须映射平台消息 ID

participant 路径当前的可信卡片绑定查询只接受本群 `out_...` 或 `im:out_...`，读取已保存 outbox 中的草稿 ID、发起人和 revision。它不会自动把任意平台 deliveryId 解析为 participant 卡片。

Relay 必须保存 `平台回复消息 ID → outboxId` 映射，收到平台“回复卡片”消息时，在可信宿主中把 `content.replyToMessageId` 换成对应 `out_...`，并保留原平台引用供审计。也支持已由该草稿实际消费并有持久回执的原始 sourceMessageId 关联；单靠任意客户端提交 draftId/revision 不构成确认权限。

旧卡片引用可能命中旧 revision，服务会要求核对新卡片，不能代用户绕过。没有真实引用的普通消息不要擅自绑定最后一张卡片，否则闲聊可能被强制截获。

### 6.2 群名值、来源与起名授权

改名和起名仍通过自然语言 events，不新增独立改名 REST 接口，也不向成员 actions 增加客户端任意写名称的能力。服务端区分以下来源，客户端应保留字段，不从名字长相反推来源：

| nameSource | 含义与升级行为 |
| --- | --- |
| `legacy` | 旧草稿没有来源信息时的兼容默认。保留已有名字，不能仅因用途改变就自动覆盖，也不批量补猜来源。 |
| `default` | 新草稿尚未指定名字的占位。用途可用于生成初始建议，生成后记为 suggested。 |
| `explicit` | 用户指定的完整群名；即使文字恰好为“新建协作群”也不是占位。修改用途、成员或人数不能覆盖它。 |
| `suggested` | 系统根据用途或明确起名请求给出的建议。展示时不得标作“用户指定”；后续明确改名记为 explicit。 |

新名称按后端字符串长度校验为1–40字符（不是字节数）。用户指定值超长时拒绝整条复合修改，不把前40字符当作其意思，也不先完成同句拉人等其他操作；已接受草稿保持原业务字段，另行提示并记录未执行要求。旧记录读兼容不等于允许新写入超长名字。

名字是数据，不是动作：`群名叫「Agent移除演示同事」` 只命名；`群名改为确认建群` 不创建；`群名改为产品评审群` 中的新名字不授权选择另一份恰好同名的草稿。真正的值外草稿地址与可信卡片引用仍可定位目标。完整显式命名可走确定性解析，不能仅凭引号强迫调用LLM。

普通“帮我起个群名”先复用当前 purpose 本地生成建议，不增加额外LLM调用。复杂语义可在已有的小解析调用内返回不超过40字符的建议。内部操作表示为 `op=set, target=name, mode=suggest`，写入后 `nameSource=suggested`；它不是新的HTTP接口。只有本轮明确请求系统起名且没有指定具体名称，才允许建议值不逐字出现在原文。普通显式命名仍绑定完整原文；用途、成员、数量、确认等其他操作的证据检查不因此放宽。

### 6.3 名称失败与复合待办

名称校验失败属于已认领但未执行的要求，不是 `handled=false`。客户端需要检查 `pendingRequirements`，不能仅看到 HTTP 200/receipt completed 或之后名字修改成功，就移除整条待办。

| `pendingRequirements[]` 字段 | 含义 |
| --- | --- |
| `reason: "name"` | 名称相关拒绝，保留本轮未执行要求。 |
| `namePending` | true 为名字仍待修正；有效的新名字可只将该部分解为 false。 |
| `references` | 原复合句中尚未处理的人选；不是草稿顶层已选名单，也不是自动执行命令。 |
| `opaque` | true 表示仍有无法完整解释的余项，不能自动当作已经处理。 |
| `text` / `originalText` / `messageId` | 当前待办说明、原始要求摘要与来源；用于核对，不作为重放权限。 |
| `opaqueText` / `sourceTruncated` | 未完整解析的余项及原文记录截断标记；截断只针对诊断留存，不是对用户名称的接受。 |

例如“超长群名＋拉上演示同事＋其他设置”被整批拒绝后，补一个有效群名只解决名字；尚未处理的人选仍保留，复杂余项需明确撤回后重新提出。只有名字、人选和余项都已解决或被明确撤回，待办才可清除。撤回仍走现有自然语言待办流程，多条待办时不得无差别清空；普通“确认建群”不能代替撤回。服务不会自动补执行原失败消息。

## 7. 候选成员查询

`GET /api/v1/special-scenarios/group-formation/drafts/{draftId}/candidates`

| Query | 必填/默认 | 限制 |
| --- | --- | --- |
| `groupKey` | 必填 | 来源群内部 ID。 |
| `requesterId` | 必填 | 由 BFF 映射当前登录者；必须是来源群中的真人，且该草稿属于这个作用域。 |
| `kind` | human | 仅 human / agent。 |
| `query` | 空字符串 | 最长 100 字符；按 ID、展示名、角色/描述/别名等当前可见候选内容过滤。 |
| `cursor` | 0 | 非负整数偏移量，不是不透明游标 token。 |
| `limit` | 50 | 1–100。 |

```json
{
  "draft":{"id":"pgd_example","revision":4,"status":"ready"},
  "items":[
    {"kind":"human","id":"human-qa","displayName":"品控-演示同事","description":"品控","selected":false,"locked":false}
  ],
  "nextCursor":null,
  "total":1
}
```

`draft` 实际为完整当前草稿，示例省略其他字段。selected 表示后端已选；locked 表示发起人不可移除。查询/翻页/关闭弹窗不写名单、不增加 revision、不续期。真人来自可信来源目录，Agent 按最新目录、租户/平台/权限、安全与可用性约束过滤；该结果不是最终授权，提交时再次验证。

## 8. 确定性成员操作

`POST /api/v1/special-scenarios/group-formation/drafts/{draftId}/actions?groupKey=grp_example&requesterId=human-owner`

query 只有必填 groupKey/requesterId。操作是短时同步确定性处理，不进入推荐队列，不调用小解析 LLM，不创建群或邀请人。服务仍通过同一建群状态机、持久化、outbox 回填更新卡片。

### 8.1 请求结构

```json
{
  "action":"update_members",
  "draftId":"pgd_example",
  "operationId":"member-edit-unique-001",
  "expectedRevision":4,
  "add":[{"kind":"human","id":"human-qa"},{"kind":"agent","id":"agent-from-candidates"}],
  "remove":[{"kind":"agent","id":"previous-selected-agent"}],
  "removeReferences":["尚未找到的演示同事"]
}
```

| Body 字段 | 默认/限制 |
| --- | --- |
| `action` | 默认 update_members；枚举 update_members / align_agent_target / withdraw_requirements。 |
| `draftId` | 必填，1–100 字符，必须与路径一致。 |
| `operationId` | 必填，8–150 字符；每项新操作唯一，网络重试原样复用。 |
| `expectedRevision` | 必填，整数 ≥1。 |
| `add` / `remove` | 默认 []，各最多 100 条；每项 `{kind:human|agent,id}`，id 长 1–200。 |
| `removeReferences` | 默认 []，最多 30 条；仅撤回草稿中指定的 unresolved/reference，不按模糊文本删人。 |
| `requirementIds` | 仅 withdraw_requirements 使用，非空且最多30项，指定 pendingRequirements 中的稳定 id；其他 action 不接受非空值。 |

update_members 必须至少有一项修改；不接受同一 `(kind,id)` 重复或同时增删。发起人不能移除。整批原子成功或失败；目录缺失、身份冲突、Agent 产品上限/安全/预算验证不能靠前端删行绕过。其他草稿人数要求产生 needs_input 时，200 也不表示可立即建群。

手动操作 Agent 会写入 `agentSelectionMode=custom`，保留当前名单与独立约束。显式把目标改为自定义名单当前数量：

```json
{
  "action":"align_agent_target",
  "draftId":"pgd_example",
  "operationId":"member-align-unique-002",
  "expectedRevision":5
}
```

align_agent_target 仅支持 custom 模式，不能同时携带 add/remove/removeReferences。服务计算真实 `selectedAgentIds` 数量，客户端不传新数量。此动作只更新目标与审计历史，保留硬上限和其他要求，绝不顺带创建群。

`withdraw_requirements` 只撤回指定待处理要求，不编辑成员或创建群；不允许同时携带 add/remove/removeReferences。使用同一套 operationId/expectedRevision/作用域和 outbox。旧命令省略新增空字段，保留历史幂等指纹。详见 [逐项恢复 API 和兼容约束](group-formation-recovery-20260912.md#api复用现有-actions)。

### 8.2 成功、冲突与重试

HTTP 200 直接 result：

```json
{
  "handled":true,
  "scenarioType":"collaboration.group_formation",
  "analysis":{
    "groupDraft":{"id":"pgd_example","revision":5,"status":"ready"},
    "memberEdit":{"applied":true,"operationId":"member-edit-unique-001","revision":5}
  },
  "emittedOutboxIds":["out_example_updated"]
}
```

不能只看 HTTP 200，消费 `analysis.memberEdit` 与完整 `analysis.groupDraft`。revision 冲突示例 HTTP 409：

```json
{
  "detail":{
    "code":"draft_revision_conflict",
    "message":"名单已被另一条消息更新，本次修改未保存。请核对最新名单后重新选择。",
    "draft":{"id":"pgd_example","revision":6,"status":"ready"}
  }
}
```

前置检查可能返回字符串 detail，例如 `draft_not_found`、`draft_read_only`、`operation_id_reused`，不能假设全部错误都有 `detail.code`。

同一 operationId、完整请求体不变的重试只执行一次，返回原操作结果；该历史结果不保证是草稿最新 revision。相同 operationId 不同请求体会拒绝。网络结果未知时保存原命令重试；确定 409 时保留本地勾选供用户核对，但禁止自动提升 expectedRevision 后覆盖。用户必须载入当前真实名单、重新核对，并提交新的 operationId。

## 9. Outbox 可靠下行

participant 卡片是 `channel=im`、`eventType=gm.collaboration.requested`，payload 包含完整 groupDraft，区别于旧 session 的轻量引用。

```json
{
  "id":"out_example",
  "groupKey":"grp_example",
  "channel":"im",
  "eventType":"gm.collaboration.requested",
  "status":"pending",
  "payload":{
    "schemaVersion":"1.0",
    "group":{"groupKey":"grp_example"},
    "sourceMessageId":"msg-demo-001",
    "mode":"group_message",
    "content":"请核对建群成员及当前方案。",
    "groupDraft":{"schemaVersion":"participant-draft/2","id":"pgd_example","revision":1},
    "specialScenario":{"scenarioType":"collaboration.group_formation","uiRenderer":"participant_group_formation"}
  }
}
```

`gm.collaboration.requested` 也被其他功能使用；Relay/客户端必须检查 payload.specialScenario.scenarioType 和 payload.groupDraft，不应把所有同类型事件渲染为建群卡片。只根据 eventTypes 过滤还不能隔离租户/场景。

### 9.1 GET /outbox

| Query | 默认/限制 |
| --- | --- |
| `channel` | null，不过滤；建群回复通常 im。 |
| `status` | pending；传空字符串 `status=` 表示不过滤状态。 |
| `groupKey` | null，不过滤；终端侧读取必须由 BFF 固定授权来源群。 |
| `limit` | 100，范围 1–500；无 cursor。 |

返回 `{items:[...]}`。这是查询，不领取租约。正式 Relay 使用 claims 而非多个消费者同时轮询 GET 后直接发送。

### 9.2 领取、续租与确认

```http
POST /api/v1/outbox/claims
```

```json
{"consumer":"im-relay-01","channel":"im","groupKey":"grp_example","limit":10,"leaseSeconds":30,"eventTypes":["gm.collaboration.requested"]}
```

| Body 字段 | 默认/限制 |
| --- | --- |
| `consumer` | 必填，1–200 字符，稳定 Relay 实例标识。 |
| `channel` | im；支持 im/memory/task。 |
| `groupKey` | null；可选，最长 200。 |
| `limit` | 10，范围 1–100。 |
| `leaseSeconds` | 30，范围 5–300。 |
| `eventTypes` | [] 不过滤；字符串数组会去重并去空白。 |

领取返回 `{items:[...]}`，item 进入 delivering，并携带 leaseOwner/leaseUntil/attempts。仅投递已领取项；按 outbox.id 在平台/BFF 做幂等去重。续租：

```http
POST /api/v1/outbox/out_example/lease/renew
```

```json
{"consumer":"im-relay-01","leaseSeconds":30}
```

consumer 必填 1–200 字符；leaseSeconds 默认 30，范围 5–300。成功收到真实平台投递回执后 ack：

```http
POST /api/v1/outbox/out_example/ack
```

```json
{"consumer":"im-relay-01","deliveryId":"platform-message-id-example"}
```

consumer 必填，deliveryId 默认 null；接入中应填平台消息 ID 并保存其与 outbox.id 的映射。ack 将状态改为 delivered，返回完整 item；重复已 delivered 的 ack 返回现有结果。代码兼容直接 ack pending，但正式 Relay 不应依赖此行为绕过 claim。另一个消费者持有租约或状态不允许时 409。

### 9.3 失败与人工重放

```http
POST /api/v1/outbox/out_example/fail
```

```json
{"consumer":"im-relay-01","error":"synthetic-platform-timeout","retryable":true,"retryAfterSeconds":2}
```

consumer 必填 1–200，error 必填 1–2000；retryable 默认 true；retryAfterSeconds 默认 null，提供时 0–86400。null 时使用 `GM_OUTBOX_RETRY_BASE_SECONDS`，默认 1 秒；最大尝试次数使用 `GM_OUTBOX_MAX_ATTEMPTS`，默认 5。失败回执不是用户群创建补偿或邀请结果。

```http
POST /api/v1/outbox/out_example/replay
```

```json
{"actor":"trusted-operator","reason":"平台恢复后人工核对重放","resetAttempts":true}
```

actor 必填 1–200；reason 默认 null，最长 2000；resetAttempts 默认 true。这是管理操作，必须经过宿主运维授权，不能将客户端自报 actor 当管理员权限。

这些接口无 query 参数，成功均返回完整 item。不存在返回 404 `outbox_item_not_found`；状态/租约冲突返回 409 字符串 detail。下行总体为至少一次交付，不是平台 exactly-once；平台结果未知时先查实际投递状态，不能盲目新建第二条卡片。

## 10. 当前明确的错误边界

| HTTP / 状态 | 实际场景 | 宿主处理 |
| --- | --- | --- |
| 401 | 受保护端点 token 不正确 | 修复服务凭证，不改 requester 冒充。 |
| 403 `requester_not_in_source_group` | candidates/actions 的调用者不是来源群真人 | 校验当前身份和来源名录。 |
| 403 `production_mock_disabled` | 事件入口拒绝生产 Mock | 禁用测试行为，不伪报真实结果。 |
| 404 `participant_module_disabled` | 未启用 participant 服务 | 核对功能开关与实际实例。 |
| 404 `group_not_found` / `draft_not_found` | 未知群或不属于当前请求者的草稿 | 不跨群搜索“相似 ID”。 |
| 409 `draft_read_only` | candidates/actions 遇到 created/cancelled/blocked | 使用已完成结果，不再编辑。 |
| 409 `draft_revision_conflict` | actions CAS 冲突 | 刷新、核对，再提交新操作。 |
| 409 `operation_id_reused` | 同操作号承载不同命令 | 保留原结果，给新操作新 ID。 |
| 409 `group_formation_dispatch_only_accepts_message_created` | 专用入口收到 edited/recalled | 使用宿主消息生命周期策略，不悄悄改为 created。 |
| 409 `out_of_order_event` | 同步序列校验不符 | 核对 expectedSequence/actualSequence；异步失败可能体现在 receipt.error，而非受理 HTTP。 |
| 422 | 缺少必填字段、非法枚举/范围；或 path/body draftId 不同 | 校验客户端请求，不交给 LLM 猜。 |
| 503 | 生产 token/模型凭证未配置、异步服务不可用 | 修复配置，避免降为 Mock 伪成功。 |
| 200/202 后 receipt.failed | 后台模型/处理失败 | 读取 error 与诊断；不当作 handled=false。 |
| 200 且 groupDraft.needs_input / blocked | 业务冲突、未知人、未接真实执行等 | 展示正确问题，禁止“建群成功”。 |

表不是“所有内部异常都必定映射成上述 HTTP”的承诺；例如专用事件入口没有统一捕获全部 ValueError。客户端仍应处理非 2xx/服务异常，并保持请求幂等。当前这些建群接口未实现专门的 HTTP 429/队列配额合同；若网关返回 429，应按网关策略处理，不能在文档中宣称服务已有内置限流。

## 11. 旧 API 的兼容范围

以下保留给旧 `GroupFormationSession`，ID 为 `gfs_...`，不是统一成员草稿：

| 旧接口 | 说明 |
| --- | --- |
| `POST /group-formations/recommendations` | 一次性 Agent 推荐，无持久 participant 草稿，返回 200 推荐响应。 |
| `POST /group-formations` | 返回 201，创建旧 Agent-only session。 |
| `GET /group-formations/{sessionId}?includeHistory=false` | includeHistory 默认 false，返回旧 session 或含历史响应。 |
| `POST /group-formations/{sessionId}/feedback`、`/dialogue` | 旧 feedback/只读对话协议。 |
| `POST /group-formations/{sessionId}/selection`、`/cancel`、`/restore` | 旧 session 选择及生命周期。 |
| `POST /group-formations/{sessionId}/provisioning-plans`、`GET /.../provisioning-plan` | 旧受控建群计划，可能有审批、执行与补偿。 |

这些接口均有 token 检查；读取身份/权限仍需 BFF 守护。请求详细字段另见 [历史 API 参考](api-reference.md) 和运行时 OpenAPI。不要把 pgd_ 传给这些接口，也不要把当前成员卡片绑定到旧 session API。统一入口启用后，纯真人、纯 Agent、混合新请求都进入 participant 卡片；不是按用户的“Agent/真人”措辞选择新旧实现。

旧指南中的“注入 GroupProvisioningAdapter 后直接真实建群”“所有卡片只有轻量 session 引用”“用 GET group-formations 读取当前卡片”“确认必经旧审批计划”，均不能直接套用当前 participant-draft/2。历史资料保留用于维护旧存量，不代表新统一路径已实现真实 IM 执行。

## 12. 联调最低检查项

1. 新来源群发送自然语言请求，获得真实 202 receipt；worker 完成后读取 result.analysis.groupDraft，正确渲染 participant 卡片。
2. 闲聊 `handled=false` 只执行一次主干旧意图；建群澄清、超时、failed、discarded 不能调用旧意图替代建群。
3. 使用同一真实前轮状态执行加人、消歧、推荐、选择、手动增删、普通数量对齐、严格目标显式调整；检查数据库及新版 outbox，而不只断言文字或 HTTP 200。
4. 跨群、跨发起人、过期/旧卡片、重复操作号不同请求体必须安全拒绝；切群时前端弹窗与后端名录一致。
5. SSE 断线、页面刷新、重复 webhook、并发 actions/语言修改不重复执行或覆盖新 revision。
6. Relay claim/renew/ack、投递重试和 deliveryId→outboxId 回复映射可恢复；终端不能访问其他群 receipt/outbox。
7. 明确区分离线测试、真实 LLM 验证、本地 Mock 群和实际企业 IM。当前不得把 Mock 联调通过写成真人邀请生产验收通过。

开发约束见 [建群回归约束与教训](group-formation-regression-contracts.md)；成员编辑交互与专项测评见 [成员编辑说明](group-formation-member-editor.md)。本次 API 文档未改变业务代码或冻结测评金标。
