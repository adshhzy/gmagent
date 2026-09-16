# 自然语言 Agent 建群模块：主干 IM 独立集成指南

> 最新交付入口（2026-09-11）：[当前统一成员建群集成手册](group-formation-integration-current.md)及[当前 API 参考](group-formation-api-current.md)。本文主体是早期 Agent-only/session 集成说明，保留用于旧 API；其中审批计划、session 查询和旧轻量卡片不能用于 `participant-draft/2`。发生差异时以当前手册与代码为准。

第二阶段增量：[岗位／项目资料查询与混合群草稿](group-formation-participant-phase-two.md)，新增 `participant-draft/2` 字段，仍沿用独立事件入口，不依赖通用意图识别。

2026-09-10 增量：[紧凑语义操作、只读追问与数量目标](group-formation-operation-parser.md)。独立 IM 事件接口不变，新增可选草稿字段与逐调用 Token 预算；现有通用意图模块不需要升级。

同日模拟回归修复：[新建隔离、数量续聊与重置代次](group-formation-conversation-continuation.md)。强归属解析失败不回落普通任务；重置失效请求返回 `handled=true, discarded=true, reason=participant_group_reset` 且不产生 outbox。宿主应终止该请求，不能将其解释为修改成功或再次调用旧意图识别。仅直接使用内部仓库的宿主需要接入可信重置代次；HTTP事件入口已封装该逻辑。

2026-09-09 增量：接入[统一成员草稿第一阶段](group-formation-participant-drafts.md)时，沿用本文独立事件／回执／outbox 入口，新增消费 `analysis.groupDraft`，并开启 `GM_PARTICIPANT_FORMATION_ENABLED`。真人执行目前仅支持本地 Mock，不能直接当成生产 IM 邀请实现。

本文面向需要把自然语言 Agent 建群能力移植到主干 IM 系统的研发、架构、客户端和测试同事。
文档以 2026-09-06 的当前代码为准，目标是让该能力可以运行在仍使用旧版意图识别模块的主干中，
且不要求升级、复制或修改主干的通用意图 Prompt、TaskDelta、Reducer 或执行策略。

实现总览见[自然语言建群特殊场景设计](special-scenario-group-formation-module.md)，逐阶段领域设计见
[第一阶段](group-formation-phase-one.md)、[第二阶段](group-formation-phase-two.md)和
[第三阶段](group-formation-phase-three.md)、[第四阶段](group-formation-phase-four.md)。完整 HTTP 字段以 [API 参考](api-reference.md)和 FastAPI
OpenAPI 为准。

[第五阶段](group-formation-phase-five.md)增加可灰度的首轮/反馈紧凑协议、隐私安全的解析诊断、客户端/服务端分段计时与独立保留集评测；默认仍为兼容协议 v1。专用 API 与 session JSON 不变，不依赖新版通用意图识别。真实平台及 PostgreSQL 验收见[生产接入检查](group-formation-cache-and-production-readiness.md)。

接入注意：第五阶段正式评测中 v2 性能通过、质量未通过。[第六阶段修正](group-formation-phase-six.md)已补充越界选择不变性、字段授权与语义变更回归；最新结果与补丁边界见[第七阶段验证报告](../reports/20260906_group_formation_stage7_validation.md)。勿把协议切换为 v2 作为生产集成默认步骤。保留 v1 也不代替宿主鉴权及真实 IM/数据库联调验收。

## 1. 集成结论

[第七阶段](group-formation-phase-seven.md)继续在模块内部改进局部否定、人数与方案数独立槽位及可信相对预算；仅新增可选 `interpretationTrace.feedbackDecisionReason` 诊断字段。无需迁移数据库或修改主干意图识别、专用消息 API、会话版本及确认建群调用。当前测评证据与剩余门禁见[第七阶段验证记录](../reports/20260906_group_formation_stage7_validation.md)，仍不得将实验 v2 自动切入生产。

推荐把本模块作为主干 IM 消息流水线中的 `pre_intent` 特殊场景网关：

```mermaid
flowchart LR
    IM["主干 IM 入站事件"] --> Inbox["主干 durable inbox"]
    Inbox --> Gateway["SpecialScenarioGateway"]
    Gateway -->|"命中"| Formation["collaboration.group_formation"]
    Gateway -->|"未命中：None"| Legacy["主干旧版意图识别"]
    Formation --> Domain["推荐 / 会话 / 受控建群"]
    Domain --> Outbox["主干 IM Outbox / 卡片消息"]
    Legacy --> LegacyOutbox["原有回复与任务链路"]
```

关键约束：

- 建群模块必须在旧版意图识别之前执行，命中后不得再把同一消息交给旧意图模块。
- 未命中返回 `None`，原消息和原上下文不做改写，继续走旧意图模块。
- 建群模块没有命中时不能产生 Group Formation 会话、Task、Goal 或外部群副作用。
- 主干只需要提供消息身份、持久化、LLM Provider、Agent Directory、下行投递和真实 IM 建群适配器。
- `GroupFormationScenarioModule` 不导入通用 `intent_skill`、`intent_v5/v6`、TaskDelta、Reducer、
  `semantic_policy` 或 ActionPlan，因此主干当前意图版本不会影响本模块行为。

## 2. 能力范围

本模块提供一条完整但可分阶段启用的链路：

| 阶段 | 能力 | 是否产生外部副作用 |
| --- | --- | --- |
| 推荐 | 自然语言理解、Brief 提取、Agent 硬过滤、团队组合和解释 | 否 |
| 会话 | 多轮反馈、更多方案、更多 Agent、换批、约束修改、选择、取消和恢复 | 否 |
| 建群 | 风险复核、计划、审批审计、外部建群、邀请 Agent、欢迎语、补偿 | 是 |

明确不负责：

- 不创建通用 Task、Goal 或 AgentTask。
- 不调用主干意图识别 Prompt。
- 不执行推荐 Agent 的业务任务。
- 不替代 IM 平台的身份认证、权限目录或消息投递。
- 不把 Agent Directory 中的描述性文本当作安全策略来源。

如果主干只需要推荐卡片，可以只暴露 `GroupFormationService` 的推荐/会话 API；若仍注册完整
`GroupFormationScenarioModule`，则必须传入 Provisioning Service，并在宿主策略中禁用确认建群入口或
使用 fail-closed 的平台适配器，不能让生产请求落入 Mock 建群。

## 3. 模块和依赖边界

### 3.1 建议移植的代码

```text
gmagent/group_formation/
├─ schema.py            全部请求、响应、会话、计划和目录契约
├─ intent.py            高精度规则前筛和确定性兜底
├─ brief.py             规则 Brief 基线
├─ llm_interpreter.py   专用结构化 LLM 解释器
├─ directory.py         Agent Directory 端口和 JSON 实现
├─ recommender.py       硬过滤、召回、组合和评分
├─ feedback.py          自然语言反馈 Patch
├─ service.py           推荐和 Formation Session 应用服务
└─ provisioning.py      审批、平台适配器、Saga 和补偿

gmagent/scenarios/
├─ module_runtime.py          独立模块合同、注册表和前置网关
└─ group_formation_module.py  collaboration.group_formation 适配器

agent_directory/agents.json   默认目录示例和 Schema 样本
```

### 3.2 主干需要提供的端口

| 端口 | 用途 | 当前参考实现 |
| --- | --- | --- |
| `IntegrationStorage` 子集 | 会话、推荐快照、事件、计划和幂等持久化 | `integration_store.py` / `postgres_store.py` |
| 结构化 LLM 调用 | 严格 Schema、超时、token/时延元数据和可选故障切换 | `structured_llm.py` |
| `AgentDirectory` | 返回带版本的可信 Agent 快照 | `JsonAgentDirectory` |
| `GroupProvisioningAdapter` | 创建群、邀请 Agent、欢迎语和补偿删除 | `MockGroupProvisioningAdapter` |
| `GroupRegistrar` | 可选：建群成功后登记主干内部群运行时 | `GMAgentCoreService._register_provisioned_group` |
| IM Outbox | 可靠发送文字和结构化卡片，记录平台 delivery ID | 当前 leased outbox |

存储适配器至少要实现以下方法族：

- Formation：`create_formation_session`、`load_formation_session`、
  `find_active_formation_session`、`update_formation_session`、
  `list_formation_events`、`list_formation_recommendations`、`get_formation_recommendation`、`formation_event_exists`。
  只读对话及重放还要求 `append_formation_dialogue_event`、`load_formation_event`。
- Provisioning：`create_group_provisioning_plan`、`load_group_provisioning_plan`、
  `find_group_provisioning_plan`、`update_group_provisioning_plan`、
  `list_group_provisioning_events`、`group_provisioning_event_exists`。
- 如果复用当前异步入口，还需要 message event、processing job、receipt、lease 和 outbox 方法。

不要复制完整通用意图引擎来满足这些依赖。主干可以让现有存储层直接实现上述窄端口。

`get_formation_recommendation(session_id, recommendation_revision)` 必须按会话和推荐版本精确取快照，不存在时返回 `None`；不能用最近一页的最老快照冒充首版，也不能返回其他会话的数据。第七阶段的初始/历史预算与历史成员绑定使用该已有端口，SQLite/PostgreSQL 实现无需新增表。自定义适配器应补超过20轮的首版引用、缺失首版不变性和精确旧版本读取测试。

`append_formation_dialogue_event` 保存解释/澄清及响应，不增加 session 或 recommendation revision；身份与版本校验仍必须保留。`load_formation_event(session_id, source_message_id)` 用于恢复同一消息的原响应。自定义存储须按会话与稳定消息 ID 原子去重，不能在重试时追加重复事件或丢掉原澄清响应。这两项属于已有窄端口，不需要引入通用意图存储。

## 4. 推荐的进程内接入方式

### 4.1 装配

下面的伪代码只装配特殊场景模块，不创建或引用通用意图引擎：

```python
from gmagent.group_formation import (
    GroupProvisioningService,
    JsonAgentDirectory,
)
from gmagent.group_formation.llm_interpreter import GroupFormationLLMInterpreter
from gmagent.group_formation.service import GroupFormationService
from gmagent.scenarios.group_formation_module import GroupFormationScenarioModule
from gmagent.scenarios.module_runtime import (
    ScenarioModuleRegistry,
    SpecialScenarioGateway,
)

formation = GroupFormationService(
    JsonAgentDirectory("agent_directory/agents.json"),
    store=main_store,
    language_interpreter=GroupFormationLLMInterpreter(),
)
provisioning = GroupProvisioningService(
    formation,
    main_store,
    enterprise_im_adapter,
    group_registrar=register_main_im_group,
)
registry = ScenarioModuleRegistry()
registry.register(GroupFormationScenarioModule(formation, provisioning))
formation_gateway = SpecialScenarioGateway(registry)
```

`enterprise_im_adapter` 在只启用推荐阶段时可以使用明确标识为 Mock 的适配器，但生产环境不得把 Mock
返回当作真实建群结果。

### 4.2 入站分发

主干把平台事件映射成 `ScenarioDispatchContext`：

```python
result = await formation_gateway.dispatch_module_async(
    "collaboration.group_formation",
    ScenarioDispatchContext(
        tenant_id=event.tenant_id,
        platform=event.platform,
        origin_group_key=stable_group_key,
        requester_id=event.sender.id,
        requester_name=event.sender.display_name,
        requester_type=event.sender.actor_type,
        requester_permissions=tuple(trusted_permissions),
        message_id=event.message_id,
        text=event.content.text,
        reply_to_message_id=event.content.reply_to_message_id,
        has_attachments=bool(event.content.attachments),
    ),
    force_mock=False,
)

if result is None:
    return await legacy_intent_pipeline.handle(event)

await publish_formation_reply(event, result)
return result
```

`result` 的主要字段：

| 字段 | 说明 |
| --- | --- |
| `descriptor.scenario_type` | 固定为 `collaboration.group_formation`；序列化后为 `scenarioType` |
| `projection` | 统一实例投影，包含 instance/root ID、phase、status、revision |
| `route` | `group_formation` 或 `group_provisioning` |
| `content` | 可直接用于文字兜底的 GM 回复 |
| `decision` | 本模块自己的可审计决策投影，不是通用 Intent ActionPlan |
| `compatibility_payload` | 完整 `groupFormation`、`recommendation` 或 `groupProvisioning` 数据 |
| `routing_context` | 会话、推荐或计划的 ID/revision |

命中后应使用 `compatibility_payload` 渲染卡片，同时保留 `content` 作为不支持卡片客户端的降级文本。

### 4.3 回复关联

推荐优先使用卡片携带的 `sessionId + revision` 调用领域 API。自然语言回复有两种关联方式：

1. 把平台 GM 回复消息 ID 映射到 `sessionId`，收到回复时先还原会话上下文；这是推荐做法。
2. 复用当前 outbox 的 `deliveryId` 映射。当前存储会从已投递 outbox 的
   `groupFormationSession.sessionId` 或 `specialScenario.rootInstanceId` 解析会话。

如果无法解析回复目标，模块只会在“当前群 + 当前用户恰好只有一个活动会话”时接管明确反馈；存在两个
活动会话时不会猜测。主干客户端应始终随卡片提交 `sessionId`，避免歧义。

附件不会直接交给模块读取。主干完成鉴权、病毒检查和文本抽取后，可把最多 5 条摘要写入
`content.metadata.trustedAttachmentSummaries`；只有该可信字段存在时，带附件消息才允许进入建群理解。
浏览器自行声明的附件摘要不能直接标记为 trusted。

## 5. 即时受理与异步回填

LLM 生成通常需要数秒，不应阻塞首次 IM 交互。推荐使用主干 durable inbox：

```mermaid
sequenceDiagram
    participant U as User
    participant IM as Main IM API
    participant Q as Durable Queue
    participant W as Formation Worker
    participant M as Group Formation Module
    participant O as IM Outbox

    U->>IM: 自然语言建群消息
    IM->>Q: 按 eventId/messageVersion 幂等入队
    IM-->>U: 即时显示“已受理，正在生成推荐”
    W->>Q: 按群串行领取
    W->>M: dispatch_async(context)
    alt 命中建群
        M-->>W: ScenarioDispatchResult
        W->>O: 写入推荐文字 + 卡片
        O-->>U: 异步替换/追加推荐卡片
    else 未命中
        M-->>W: None
        W->>W: 调用主干旧版意图链路一次
    end
```

实现要求：

- 接口在持久化成功后再确认受理；不要只在内存中排队。
- 同群消息严格串行，跨群并行。建群反馈不能和通用意图微批共享一次模型投影。
- 保存 `receiptId`，状态使用 `queued/processing/completed/failed/superseded/cancelled`。
- 首次受理消息是临时 UI 状态，不要伪造为最终推荐 outbox。
- 完成时用 receipt 的最终结果或 outbox 事件替换临时状态；客户端优先订阅 SSE，断线时轮询，页面刷新后
  从服务端的 group receipt 列表恢复，不能只依赖浏览器内存。
- 用户在首次生成期间补充要求时，补充消息进入同群队列，不能越过首次消息。
- 重投同一 `eventId` 或同一 `messageId + messageVersion` 必须复用原 receipt。

当前完整 Core 已提供：

```http
POST /api/v1/im/events
GET  /api/v1/im/events/{receiptId}
```

独立集成应优先使用模块专用入口：

```http
POST /api/v1/special-scenarios/group-formation/events
GET  /api/v1/special-scenarios/group-formation/receipts?groupKey={groupKey}
GET  /api/v1/im/events/{receiptId}
GET  /api/v1/im/events/{receiptId}/stream
```

专用 POST 默认 `fallbackToCore=false`。Worker 只调用
`SpecialScenarioGateway.dispatch_module_async("collaboration.group_formation", ...)`；未命中时 receipt 的
最终结果为 `handled=false`，不会调用本仓库或主干的通用意图模块。主干收到该结果后再把原事件交给自己
的旧意图链路，且只调用一次。内置 WebUI 为了继续模拟完整 GM Core，显式传入
`?fallbackToCore=true`；主干生产接入不要设置这个参数。

推荐通过 SSE 回填 receipt；不支持 SSE 时继续轮询。pending receipt 列表来自服务端持久化存储，不再只
依赖浏览器标签页的 `sessionStorage`。

## 6. 自然语言流程

### 6.1 首次请求

```text
用户：帮我建一个 Agent 群，分析退款上涨原因并输出改进报告
```

异步入口先返回受理状态。Worker 中的处理顺序是：

1. 规则判断是否为高置信建群请求或 LLM 候选。
2. 专用结构化 LLM 判断当前请求、提取目标、交付物、能力和约束。
3. 在调用 LLM 前按租户、平台、可见性、请求者权限和安全约束生成安全目录投影；不可访问 Agent 元数据
   不进入 Prompt。
4. 目录白名单清洗 LLM 输出；未知 Agent/能力被丢弃。
5. 确定性代码在最新完整目录上再次执行租户、权限、数据等级、地域、联网、工具副作用、可用性和预算
   硬过滤。
6. 生成精简、均衡、增强或替代方案，并删除无边际贡献及 Pareto 劣势组合。
7. 持久化 `GroupFormationSession(status=awaiting_selection)` 和推荐快照。
8. 返回推荐文字、结构化卡片数据和统一特殊场景投影。

LLM 超时、结构错误或无凭证时，模块使用确定性 Brief 和推荐兜底，并在
`brief.interpretationTrace` 中记录失败原因，不绕过安全过滤。

目录较大时不会把全量 Agent 都送入 LLM。模块先生成调用者可访问的策略过滤投影，再用目标、能力、角色
和当前方案执行确定性 Top-K 召回；合资格的必选 Agent 与当前卡片 Agent 优先保留。LLM 只做候选语义
评估，最终推荐器仍在最新完整目录上重新执行硬过滤和组合。默认候选上限为 20，可用
`GM_GROUP_FORMATION_LLM_CATALOG_LIMIT` 调整。

### 6.2 多轮调整

```text
用户：再给我五套，团队大一点，但不要联网，成本优先
```

模块先走确定性反馈快路径；规则不能完整解释时才调用专用 LLM。最终只执行结构化
`FormationFeedbackPatch`，并通过 `expectedRevision` 做乐观并发控制。每次推荐更新：

- `revision` 单调递增；
- `recommendationRevision` 单调递增；
- 历史推荐不可变；
- `sourceMessageId` 重放不重复修改。

闲聊后继续建群不要求客户端自动引用最后一张卡片。同一发起人在同群只有一个活动会话时，“人数上限调整为
3 位”等明确建群字段反馈会关联该持久化会话；普通天气、问候等消息仍交给宿主旧意图链路。多活动会话、
明确回复其他线程或身份不匹配时不猜测。宿主应始终传入真实 `replyToMessageId`，不要为普通消息伪造关联。

“返回建群流程”只回显现有会话，不变更条件、选择、revision 或创建计划；不是恢复已取消会话的 `restore`
操作。上下限可兼容时不联动；新上限低于旧的扩编/固定人数偏好或模型推断下限时，解除旧规模偏好并恢复默认
下限 1；若推荐历史中仍有未被明确替换的独立下限，则恢复该值而非丢弃。回复明确展示变化，事件 payload 的
可选 `memberBoundReconciliation` 保存原因、原下限及来源。历史核实缺失时保守澄清，不猜测更早约束。
独立声明的“至少/下限”、API 显式下限以及同句相互矛盾的要求仍需澄清，不能悄悄覆盖。完整且获授权的显式
上下限和固定人数赋值免 LLM；复杂反馈仍走专用语义解析。

缩编成功不等于全部职责仍可被覆盖。模块保留既有必需职责/必选成员/预算/安全约束，无法完整覆盖时优先展示
缺口最少的部分方案并明确缺口，不把“上限已修改”误报为“全部分工已满足”，也不允许直接确认部分覆盖方案。

客户端应突出结构化 `brief.constraints` 的当前值，将原始 `rawPurpose` / `brief.goal` 标为需求背景。
根据反馈对话类型区分解释、澄清、更新及确认回执，不能收到任意 completed receipt 都显示“方案已更新”。
本次兼容修复不新增 HTTP 接口、不迁移数据库、不修改通用意图识别模块。

### 6.3 选择和建群

```mermaid
stateDiagram-v2
    [*] --> awaiting_selection
    awaiting_selection --> awaiting_selection: feedback
    awaiting_selection --> selected: selection
    selected --> pending_approval: create plan
    pending_approval --> approved: authorized approval
    approved --> provisioning: execute
    provisioning --> active: success
    provisioning --> failed: failure + compensation
    failed --> provisioning: retry
    awaiting_selection --> cancelled: cancel
    selected --> cancelled: cancel
```

每份计划都经过显式 `approved` 审计状态，但这不等于每次都要增加一次人工审批交互：

- 普通风险：用户确认真实建群副作用时，`confirm_session()` 记录
  `confirmationRequired=true, approvalMode=requester` 并立即执行；这是发起人确认，不是额外的特权审批。
- 高风险：机密/受限数据、联网 Agent、`privileged/destructive` 工具等会使计划停在
  `pending_approval`，必须由具有 `group_formation.approve_high_risk` 权限的可信身份批准。

真实权限必须由服务端认证声明注入，不能相信消息正文、卡片 JSON 或客户端自报的权限数组。

## 7. HTTP API

### 7.1 模块发现和投影

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/v1/special-scenarios/modules` | 发现模块版本、能力和 `uiRenderer` |
| GET | `/api/v1/special-scenarios/instances/{id}?scenarioType=collaboration.group_formation` | 查询统一实例投影 |

模块描述固定包含 `moduleKind=interactive`、`triggerMode=pre_intent`、
`stateModel=dedicated` 和 `uiRenderer=group_formation`。

### 7.2 推荐和会话

| 方法 | 路径 | 成功 | 用途 |
| --- | --- | --- | --- |
| POST | `/api/v1/group-formations/recommendations` | 200 | 一次性只读推荐，不创建会话 |
| POST | `/api/v1/group-formations` | 201 | 创建可多轮反馈的会话 |
| GET | `/api/v1/group-formations/{sessionId}` | 200 | 查询会话；`includeHistory=true` 返回历史 |
| POST | `/api/v1/group-formations/{sessionId}/feedback` | 200 | 自然语言反馈 |
| POST | `/api/v1/group-formations/{sessionId}/dialogue` | 200 | 解释、澄清、修改和确认意图；返回带 kind 的对话响应 |
| POST | `/api/v1/group-formations/{sessionId}/selection` | 200 | 选择当前推荐方案 |
| POST | `/api/v1/group-formations/{sessionId}/cancel` | 200 | 取消会话 |
| POST | `/api/v1/group-formations/{sessionId}/restore` | 200 | 恢复会话 |
| GET | `/api/v1/agent-directory` | 200 | 查询调用者可见的目录摘要 |

创建会话示例：

```json
{
  "tenantId": "company-a",
  "platform": "teams",
  "purpose": "帮我建一个 Agent 群分析退款上涨原因并写报告",
  "requesterId": "user-1007",
  "requesterPermissions": [],
  "maxRecommendations": 3,
  "expiresInHours": 24,
  "originGroupKey": "grp_main_control_room",
  "sourceMessageId": "msg-101"
}
```

反馈请求：

```json
{
  "expectedRevision": 1,
  "text": "再给我五套，最多三个 Agent，不要联网",
  "actorId": "user-1007",
  "sourceMessageId": "msg-102"
}
```

选择请求：

```json
{
  "expectedRevision": 2,
  "recommendationId": "gfr_abc123",
  "selectedAgentIds": ["agent-data", "agent-review"],
  "actorId": "user-1007",
  "sourceMessageId": "msg-103"
}
```

`selectedAgentIds` 可省略；如果传入，必须与服务端推荐的 Agent 集合完全相同。

### 7.3 受控建群

| 方法 | 路径 | 成功 | 用途 |
| --- | --- | --- | --- |
| POST | `/api/v1/group-formations/{sessionId}/provisioning-plans` | 201 | 从 selected 会话生成计划 |
| GET | `/api/v1/group-formations/{sessionId}/provisioning-plan` | 200 | 按会话查询计划 |
| GET | `/api/v1/group-provisioning-plans/{planId}` | 200 | 查询计划；可带历史 |
| POST | `/api/v1/group-provisioning-plans/{planId}/approve` | 200 | 审批，可立即执行 |
| POST | `/api/v1/group-provisioning-plans/{planId}/execute` | 200 | 执行或重试失败计划 |
| POST | `/api/v1/group-provisioning-plans/{planId}/enqueue` | 202 | 持久入队，后台执行或安全重试 |
| POST | `/api/v1/group-provisioning-plans/{planId}/reconcile` | 202 | 重新核对未知结果，不能盲目重建 |
| POST | `/api/v1/group-provisioning-plans/{planId}/cancel` | 200 | 取消未激活计划 |

计划创建请求：

```json
{
  "expectedSessionRevision": 3,
  "actorId": "user-1007",
  "displayName": "退款问题分析协作群",
  "idempotencyKey": "refund-analysis-2026-08",
  "sourceMessageId": "msg-104"
}
```

审批请求：

```json
{
  "expectedRevision": 1,
  "actorId": "security-admin-1",
  "actorPermissions": ["group_formation.approve_high_risk"],
  "sourceMessageId": "approval-9001",
  "executeImmediately": true
}
```

生产环境下，推荐、会话、目录和 Provisioning API 均要求 `GM_AGENT_ORCHESTRATION_TOKEN`。该令牌只
证明调用方是可信 IM Gateway；Gateway 仍必须从已验证身份中注入 `requesterId/actorId/permissions`，
不能原样转发浏览器声明的权限，并要独立校验 tenant 和 origin group 所有权。

计划同时返回 `confirmationRequired` 和 `approvalMode`。`approvalMode=requester` 表示发起人确认真实
建群副作用即可自动执行；`approvalMode=privileged` 才表示必须由具有
`group_formation.approve_high_risk` 的审批人处理。旧字段 `approvalRequired=true` 仅为兼容保留。

### 7.4 IM 事件结果

本模块通过专用 `/api/v1/special-scenarios/group-formation/events` 或完整 `/api/v1/im/events` 命中时，
receipt 最终结果包含：

```json
{
  "status": "completed",
  "result": {
    "analysis": {
      "routing": {
        "route": "group_formation",
        "reasonCodes": ["llm_group_formation_request"]
      },
      "specialScenario": {
        "scenarioType": "collaboration.group_formation",
        "instanceId": "gfs_...",
        "phase": "formation",
        "status": "awaiting_selection",
        "revision": 1,
        "uiRenderer": "group_formation"
      },
      "groupFormation": {
        "id": "gfs_...",
        "status": "awaiting_selection",
        "revision": 1,
        "recommendationRevision": 1,
        "currentRecommendation": {
          "recommendations": []
        }
      }
    }
  }
}
```

客户端不要只依赖 `routing.route`。卡片应读取 `groupFormation` / `groupProvisioning` 完整领域数据，
列表页和统一导航可读取 `specialScenario`。

## 8. Outbox 和卡片契约

命中后当前 Core 产生 `im / gm.collaboration.requested`：

```json
{
  "schemaVersion": "1.0",
  "sourceMessageId": "msg-101",
  "mode": "suggest_agent",
  "targetScope": "group",
  "content": "我理解这次协作目标是……",
  "reasonCodes": ["llm_group_formation_request"],
  "groupFormationSession": {
    "sessionId": "gfs_...",
    "status": "awaiting_selection",
    "revision": 1,
    "recommendationRevision": 1
  },
  "specialScenario": {
    "scenarioType": "collaboration.group_formation",
    "rootInstanceId": "gfs_...",
    "uiRenderer": "group_formation"
  }
}
```

这个 outbox 只携带轻量关联信息。完整卡片可以从 receipt 的 `analysis.groupFormation` 取得，或通过
`GET /api/v1/group-formations/{sessionId}` 查询。Relay 投递成功后应把平台消息 ID 作为 delivery ID
回写，以便自然语言回复找到原会话。

客户端卡片至少保留：

- `sessionId`、`revision`、`recommendationRevision`；
- 每个方案的 `recommendationId` 和准确 Agent ID 集合；
- `status`、能力覆盖、缺口、成本和硬约束；
- `planId`、计划 `revision`、风险、审批状态和步骤；
- 原消息 ID 和 GM 回复消息 ID。

## 9. 持久化和一致性

生产至少需要以下表或等价集合：

| 表 | 作用 |
| --- | --- |
| `group_formation_session` | 当前会话投影、所有权、版本、Brief 和当前推荐 |
| `group_formation_recommendation` | 不可变推荐快照 |
| `group_formation_event` | 会话审计和 `sourceMessageId` 幂等 |
| `group_provisioning_plan` | 建群计划、审批、步骤、外部/内部群 ID |
| `group_provisioning_event` | 计划审计和消息幂等 |
| durable inbox/job/receipt | 异步受理、租约、重试和刷新恢复，可复用主干实现 |
| outbox | 最终回复的 at-least-once 投递 |

一致性规则：

- `originGroupKey + sourceMessageId` 保证首次会话创建幂等。
- `sessionId + sourceMessageId` 保证反馈、选择和生命周期操作幂等。
- `sessionId + idempotencyKey` 保证计划创建幂等。
- `planId + sourceMessageId` 保证审批、执行和取消幂等。
- Formation 和 Provisioning 都使用 CAS revision；收到 409 后必须重新读取，不能盲目覆盖。
- 平台建群各步骤使用稳定 `{plan.idempotencyKey}:{stepName}`。
- 创建计划和执行前都会使用最新目录重新检查 health、capacity、tenant、platform、requester permission、
  data classification、network、tool effect 和预算；推荐后失效的 Agent 会阻止副作用。
- 同群并发必须串行或使用数据库群锁；不同群可以并行。

SQLite 只适合单实例开发。主干多副本必须使用 PostgreSQL 或实现等价的共享事务、CAS 和租约。

## 10. Agent Directory

目录是推荐质量和安全边界，不能只提供 Agent 名称。每个 Agent 至少需要：

- 稳定 `id`、`version`、展示名、描述和角色；
- `tenantScopes`、`platforms`、visibility 和 required permissions；
- 能力 ID、名称、描述、标签和 level；
- 允许的数据等级、地域、联网要求和工具副作用；
- health、容量、当前负载、质量和预估成本；
- 真实执行后端元数据。

目录需要版本号。更新目录后旧推荐快照继续保留原结果，新反馈按最新目录重新推荐。目录描述和 LLM
建议都是软信号；权限、安全、网络、数据等级和可用性必须由确定性过滤执行。

## 11. 配置

最小相关变量：

```dotenv
GM_AGENT_DIRECTORY_PATH=agent_directory/agents.json
GM_GROUP_FORMATION_LLM_ENABLED=true
GM_GROUP_FORMATION_MODEL=
GM_GROUP_FORMATION_LLM_FALLBACK_MODELS=
GM_GROUP_FORMATION_MODEL_FAILOVER_ENABLED=false
GM_GROUP_FORMATION_LLM_MIN_CONFIDENCE=0.72
GM_GROUP_FORMATION_REASONING_EFFORT=low
GM_GROUP_FORMATION_TIMEOUT_SECONDS=30
GM_GROUP_FORMATION_STRUCTURED_RETRIES=1
GM_GROUP_FORMATION_LLM_CATALOG_LIMIT=20
GM_GROUP_PROVISIONING_MODE=external
GM_AGENT_ORCHESTRATION_TOKEN=<secret>
```

`GM_GROUP_FORMATION_MODEL` 为空时复用 `GM_AGENT_MODEL`。如果主干没有通用 GM 模型配置，应显式设置
专用模型。生产不得开启 Mock LLM 或 Provider 失败后的 Mock 降级。

当前仓库只内置 `mock` 建群适配器。设置 `GM_GROUP_PROVISIONING_MODE=external` 之前必须在代码装配时
注入真实 `GroupProvisioningAdapter`，否则服务应拒绝启动。

## 12. 错误处理

| HTTP/错误 | 主干处理 |
| --- | --- |
| `403 group_formation_requester_mismatch` | 拒绝跨用户操作并记录安全审计 |
| `404 group_formation_session_not_found` | 卡片过期或数据未迁移，提示重新发起 |
| `409 group_formation_revision_conflict` | 拉取最新会话并刷新卡片 |
| `409 group_formation_invalid_state:*` | 禁用当前不合法操作 |
| `422 group_formation_feedback_ambiguous` | 展示澄清问题，不调用旧意图补写结果 |
| `403 group_provisioning_approval_required` | 显示所需权限，进入审批工作流 |
| `409 group_provisioning_revision_conflict` | 拉取最新计划并刷新卡片 |
| receipt `failed` | 显示失败并允许基于同一业务请求安全重试 |
| receipt `superseded` | 新版本消息已替代旧结果，不再回填旧卡片 |

不要把本模块错误交给旧意图 LLM“猜一个结果”。业务冲突由确定性状态机处理，模型失败按
`interpretationTrace` 记录并在安全边界内兜底。

## 13. 主干迁移步骤

### 第 1 步：只读推荐

1. 导入 Schema、Directory、LLM 解释器、推荐器和 `GroupFormationService`。
2. 接入主干 Agent Directory 和专用模型配置。
3. 暴露 `/recommendations`，验证硬过滤和离线评估。
4. 不接真实建群适配器。

### 第 2 步：会话和 IM 前置网关

1. 创建 Formation 三张表及索引。
2. 注册 `GroupFormationScenarioModule`。
3. 暴露专用异步入口并调用 `dispatch_module_async("collaboration.group_formation", ...)`；模块不命中时
   返回 `handled=false`，宿主再把原事件交给旧意图一次。
4. 保存 GM 回复 ID 到 session 映射。
5. 上线反馈、选择、取消、恢复和卡片 revision 刷新。

### 第 3 步：即时受理

1. 接入主干 durable inbox/worker。
2. 入队成功后立即回执，后台调用模块。
3. 实现 receipt SSE、单 receipt 查询及按 `groupKey` 的服务端恢复列表。
4. 验证刷新恢复、重复 webhook、消息编辑和同群顺序。

### 第 4 步：真实建群

1. 实现企业 IM `GroupProvisioningAdapter`。
2. 创建 Provisioning 计划、事件及任务表；使用持久 Mock 时同时创建其群数据与操作回执表。
3. 接入可信身份和高风险审批权限。
4. 先在测试租户验证幂等、限流、部分失败和补偿。
5. 为慢速平台操作部署持久化 Provisioning Worker 和 reconciliation，再显式启用 external 模式。

当前仓库已提供独立持久化 `GroupProvisioningWorker`。主干使用 `/enqueue` 或审批请求
`executeAsync=true` 提交计划；Worker 通过专用任务表、租约和步骤检查点恢复，不调用旧同步 execute API
重新执行整个计划。终态在 outbox 持久回填后才完结任务；未知外部结果进入 `needs_reconciliation`，可通过
`/reconcile` 重新核对。独立接入代码、新 `/dialogue` 接口、配置与评测见
[第四阶段说明](group-formation-phase-four.md)。仓库仍需由主干注入实际企业 IM 平台适配器。

## 14. 验收清单

功能验收：

- 首次自然语言请求能够通过规则或专用 LLM 创建会话。
- 普通消息未命中时只调用一次旧意图链路。
- 建群命中时 Task/Goal 数量不增加。
- “更多方案”“更多 Agent”“换一批”和复合约束跨消息生效。
- 默认推荐不存在能力、得分、成本和规模维度上的 Pareto 劣势方案；没有足够有效组合时允许少于请求上限。
- 回复卡片和直接自然语言反馈都能定位同一会话。
- 旧 revision 返回 409，客户端可以刷新恢复。
- 普通确认完成授权审计后持久入队；高风险停在审批状态。
- 已知平台失败按策略补偿；未知结果先核对，相同幂等键重试不重复建群。

异步验收：

- 入队确认在本地网络条件下目标小于 300ms，不等待 LLM。
- 刷新页面后 receipt 继续恢复和回填。
- 同群补充要求不会越过首次请求。
- 同一 event/message version 重投不重复调用 LLM。
- 编辑或撤回期间的旧结果不能落库。

安全验收：

- 终端自报 requester/actor permissions 不被信任。
- LLM 不可推荐目录外 Agent 或绕过硬过滤。
- 跨租户、私有、无权限或其他策略不合资格 Agent 的元数据不进入 LLM Prompt。
- 真人拉群、教程、否定、延期和转述不创建 Agent 建群会话。
- 附件消息默认不由本模块接管。
- 生产 Mock 和真实建群 Mock 均被禁用。

当前仓库相关回归测试：

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
  tests/test_group_formation.py `
  tests/test_group_formation_llm.py `
  tests/test_group_formation_sessions.py `
  tests/test_group_provisioning.py `
  tests/test_special_scenario_group_formation.py `
  tests/test_async_processing.py

.\.venv\Scripts\python.exe scripts\evaluate_group_formation.py
.\.venv\Scripts\python.exe scripts\evaluate_group_formation.py --llm
```

`--llm` 进入真实结构化模型路径；仅本地契约验证可追加 `--force-mock`。CI 至少检查 Agent
Precision@3、首选方案命中率、无关成员、被支配方案、LLM 覆盖率和 fallback 率。

## 15. 不兼容做法

新增的推荐质量与产品效果计算接口、完整事件协议、可执行输入样例和公开开发测试集见 [一句话建群测试集与指标模块](group-formation-metrics-and-datasets.md)。计算器可脱离意图识别离线使用；宿主仍需上报真实卡片展示、建群/邀请和任务结果事件，不能用 Mock 回放替代生产观测。

- 不要把建群 Prompt 合并到主干旧意图 Prompt；这会重新耦合版本并扩大回归面。
- 不要在模块命中后继续运行旧意图，避免同一消息同时创建 Formation Session 和 Task/Goal。
- 不要让客户端直接提交任意 Agent ID 作为最终选择。
- 不要根据 LLM 分数绕过权限、安全、网络、数据等级或工具副作用过滤。
- 不要把 `pending_approval` 当成失败，也不要让高风险计划由普通发起人自动越权通过。
- 不要在生产把 Mock 外部群 ID 展示成真实建群成功。
- 不要只靠内存保存 session/revision 或异步 receipt。

## 16. 回滚

模块回滚不需要回滚主干旧意图版本：

1. 从 `ScenarioModuleRegistry` 取消注册 `collaboration.group_formation`，或在主干网关关闭该模块。
2. 停止新的 Formation Worker 领取，但让已经领取的 job 到达安全终态。
3. 保留表和只读查询，避免已有卡片、审计和计划失联。
4. 停止 external provisioning 后，不自动删除已经 active 的真实群。
5. 未命中消息继续走旧意图链路，原协议无需变化。
# 2026-09-11：成员编辑接入补充

统一 participant 卡片现支持手动添加/移除真人与Agent。请同时接入作用域内候选查询、revision+operationId批量命令，以及原有outbox卡片回填，勿在前端独立维护另一份生效名单。新增接口、身份信任边界、错误/重试和自定义Agent规则见 [成员编辑v1](group-formation-member-editor.md)。按钮命令不依赖通用意图识别。

2026-09-15数量范围修复：小解析新增`clear_max`，只撤销上限、不撤销目标；降低上限冲突整批拒绝，未执行数量要求按字段保留。旧`clear`不静默改义，前端不能将被拒要求显示为已执行。无需新HTTP端点，继续使用场景事件和同一草稿卡片。数据兼容、事务和测试边界见[数量范围说明](group-formation-quantity-scope-20260915.md)。

2026-09-15复合请求修复：明确数量与推荐可在同一完整提案执行；字段保持与查询、暂不创建与原因解释保持各自语义，拒绝后保留实际未完成字段。API端点、默认协议和草稿作用域不变，审计与集成边界见[复合请求说明](group-formation-compound-requests-20260915.md)。

2026-09-16同效推荐修复：模型明确提出的Agent数量修改与`recommend(first,null)`可在严格同源、完整验证后共享一次推荐，两个原动作均保留，不暗增方案套数/页码。新增可选`sharedRecommendationEffects`诊断；API、默认协议及创建权限不变，详见[执行契约与接入影响](group-formation-same-effect-recommendation-20260916.md)。

2026-09-16成员失败保留修复：明确加人要求被模型解析/schema/编译拒绝后，保留非执行待办并阻止缺人确认；不能由宿主把待办转成邀请操作。新增实际Mock创建名单审计，不改变旧评分或API，详见[连续交互、待办与接入边界](group-formation-rejected-membership-20260916.md)。
