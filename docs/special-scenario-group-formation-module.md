# 自然语言 Agent 建群特殊场景子模块设计

自然语言 Agent 建群以 `collaboration.group_formation` 注册为特殊场景体系中的交互式子模块。它在
通用意图识别之前独立判断和处理建群请求，拥有自己的 LLM 解释器、Agent 推荐、会话状态机和受控建群
流程。未命中时返回 `None`，调用方把原消息交给现有意图链路。

需要把模块移植到仍使用旧版意图识别的主干 IM 时，直接参考
[主干 IM 独立集成指南](group-formation-standalone-im-integration.md)。本模块不要求主干升级 Intent Schema。

## 1. 设计目标

- 独立：不导入或修改通用 Intent Prompt、TaskDelta、Reducer、ActionPlan 或语义策略。
- 可发现：通过统一模块目录暴露版本、能力、触发模式和 UI renderer。
- 可交互：支持首次推荐、多轮自然语言反馈、选择、取消、恢复和确认建群。
- 可审计：会话、推荐快照、建群计划、审批和补偿都有 revision 与事件历史。
- 安全：LLM 只提供语义信号，权限、目录白名单和硬约束由确定性代码执行。
- 可降级：LLM 失败后保留安全的确定性基线；真实建群没有适配器时拒绝伪成功。

## 2. 模块合同

模块描述：

| 字段 | 值 |
| --- | --- |
| `scenarioType` | `collaboration.group_formation` |
| `version` | `1.0.0` |
| `moduleKind` | `interactive` |
| `triggerMode` | `pre_intent` |
| `stateModel` | `dedicated` |
| `uiRenderer` | `group_formation` |

核心入口定义在 `gmagent/scenarios/module_runtime.py`：

```python
result = await gateway.dispatch_async(context, force_mock=False)
if result is None:
    # 未命中，原样进入现有意图链路。
    result = await existing_intent_pipeline.handle(message)
```

`ScenarioDispatchContext` 包含租户、平台、来源群、请求者身份/角色/权限、消息与事件 ID、时间、文本、
回复目标、附件标志、群成员快照以及可信群/项目上下文。它不包含任何通用意图模型对象，也不会把完整
群聊历史加入特殊场景触发 Prompt。

当前 Gateway 采用两阶段合同：所有模块先通过无副作用 `precheck` 返回 `ScenarioClaim`；只有没有强规则
命中时，排名最前的少量弱候选才可执行 `refine`。Gateway 完成跨模块仲裁后只调用唯一胜者的 `handle`。
自然语言建群与晨会、日报、周报因此共享同一出口，但继续保持各自的状态和执行实现。完整仲裁、LLM
预算、微批入口和指标说明见
[SpecialScenarioGateway 统一前置路由设计](special-scenario-gateway-routing.md)。

`ScenarioDispatchResult` 包含：

- `descriptor`：模块元数据；
- `projection`：跨特殊场景统一的实例投影；
- `route`：`group_formation` 或 `group_provisioning`；
- `content`：文字降级回复；
- `decision`：本模块自己的审计投影；
- `compatibility_payload`：完整领域对象；
- `routing_context`：session/plan ID 和 revision；
- `message_metadata`：写回原消息的关联字段。

## 3. 运行关系

```mermaid
flowchart LR
    Event["IMMessageEvent"] --> Inbox["Durable Inbox"]
    Inbox --> Gateway["SpecialScenarioGateway"]
    Gateway -->|"命中"| Module["GroupFormationScenarioModule"]
    Gateway -->|"未命中"| Intent["现有任意版本 Intent"]
    Module --> Formation["GroupFormationService"]
    Module --> Provisioning["GroupProvisioningService"]
    Formation --> Directory["Agent Directory"]
    Formation --> LLM["专用结构化 LLM"]
    Formation --> Store["Dedicated State"]
    Provisioning --> Store
    Provisioning --> Adapter["IM Provisioning Adapter"]
    Module --> Projection["specialScenario 投影"]
    Module --> Compat["groupFormation / groupProvisioning"]
```

分层职责：

- `scenarios/module_runtime.py`：模块协议、注册表、前置分发和统一投影。
- `scenarios/group_formation_module.py`：入口判断、活动会话关联、异步 LLM 路径和领域服务编排。
- `group_formation/service.py`：Brief、推荐、会话、revision、幂等和授权。
- `group_formation/provisioning.py`：风险、审批、外部建群 Saga、补偿和重试。
- `group_formation/schema.py`：API、目录、会话、推荐和计划严格合同。
- `api.py`：模块发现、领域 REST API、完整 IM 入口和 receipt 查询。
- `core_service.py`：当前仓库中的宿主适配；不是模块运行所必需的意图依赖。

## 4. 命中和回退

### 4.1 首次请求

异步入口先运行高精度规则和 LLM candidate 前筛。只有以下情况才可能调用专用 LLM：

- 规则已经识别为 Agent 建群；
- 文本包含足够的 Agent 协作候选信号；
- 当前用户存在可关联的活动 Formation Session。

LLM 负责区分真实当前请求与教程、假设、延期、否定、引述、真人群和混合真人/Agent 请求。若最终不是
本模块请求，返回 `None`，不创建会话。

### 4.2 会话反馈

活动会话优先处理“更多方案”“更多 Agent”“换一批”“最多两个”“不要联网”“成本优先”“选第二个”等
反馈。确定性规则能完整解释时不调用 LLM；复杂改写、目标变化或隐含角色要求才走专用结构化 LLM。

以下情况不会凭最近会话猜测：

- 用户回复的是另一个线程的消息；
- 同一用户在同一群有多个活动会话且没有明确 reply/session ID；
- 文本无法确定是会话反馈；
- 发送者不是人类或消息带附件。

“另外/重新/再建一个 Agent 群”等明确表达会创建新会话，不修改旧会话。

### 4.3 命中后的短路

命中结果由宿主直接落为 Formation/Provisioning 回复和卡片；同一消息不能再次运行通用意图识别。这条
约束防止建群请求同时生成通用 Task/Goal。

## 5. LLM 与确定性职责

专用 LLM 可以：

- 判断请求或反馈语义；
- 提取目标、交付物、能力、人数、预算、联网、数据等级和优化偏好；
- 对目录内 Agent 做有界相关度评估；
- 提供最多两组团队组成提示；
- 提供解释和澄清问题。

专用 LLM 不可以：

- 发明目录外 Agent 或能力；
- 修改租户可见性和 requester 权限；
- 绕过数据等级、地域、联网、工具副作用、健康、容量和预算硬过滤；
- 直接写会话状态或执行外部建群；
- 自行批准高风险计划。

所有输出经过严格 Schema、目录白名单和确定性合并。`brief.interpretationTrace` 记录 mode、provider、
model、置信度、尝试次数、时延、token 和 fallback 原因。

## 6. 领域状态

自然语言建群不写入固定 SOP 的 `ScenarioRun`，而是拥有两套专用状态。

### 6.1 GroupFormationSession

```mermaid
stateDiagram-v2
    [*] --> awaiting_selection
    awaiting_selection --> awaiting_selection: feedback
    awaiting_selection --> selected: select
    selected --> awaiting_selection: feedback / restore previous
    selected --> selected: select current option
    awaiting_selection --> cancelled: cancel
    selected --> cancelled: cancel
    awaiting_selection --> expired: expiresAt
    selected --> expired: expiresAt
    cancelled --> awaiting_selection: restore
    expired --> awaiting_selection: restore
```

`revision` 对所有状态变化单调递增；`recommendationRevision` 只对推荐快照变化单调递增。会话保存原始
purpose、结构化 Brief、当前推荐、选择、所有权、来源群和过期时间。

### 6.2 GroupProvisioningPlan

```mermaid
stateDiagram-v2
    [*] --> pending_approval
    pending_approval --> approved
    approved --> provisioning
    provisioning --> active
    provisioning --> failed
    failed --> provisioning: retry
    pending_approval --> cancelled
    approved --> cancelled
    failed --> cancelled
```

每份计划都会经过 `approved` 审计状态。普通计划在用户“确认建群”时由发起人完成审计审批并立即执行，
不会额外停留等待；高风险计划要求 `group_formation.approve_high_risk` 并停在 `pending_approval`。

## 7. 统一投影与兼容字段

命中后的 `analysis` 同时输出：

```json
{
  "routing": {"route": "group_formation"},
  "specialScenario": {
    "scenarioType": "collaboration.group_formation",
    "moduleKind": "interactive",
    "moduleVersion": "1.0.0",
    "instanceId": "gfs_...",
    "rootInstanceId": "gfs_...",
    "phase": "formation",
    "status": "awaiting_selection",
    "revision": 1,
    "originGroupKey": "grp_...",
    "uiRenderer": "group_formation",
    "attributes": {"recommendationRevision": 1}
  },
  "groupFormation": {},
  "recommendation": {}
}
```

统一投影只用于模块发现、导航和列表，不替代完整领域对象。客户端展示方案时读取 `groupFormation`，展示
执行步骤时读取 `groupProvisioning`。

## 8. API

模块发现：

```http
GET /api/v1/special-scenarios/modules
GET /api/v1/special-scenarios/instances/{instanceId}?scenarioType=collaboration.group_formation
```

推荐和会话：

```http
POST /api/v1/group-formations/recommendations
POST /api/v1/group-formations
GET  /api/v1/group-formations/{sessionId}?includeHistory=true
POST /api/v1/group-formations/{sessionId}/feedback
POST /api/v1/group-formations/{sessionId}/selection
POST /api/v1/group-formations/{sessionId}/cancel
POST /api/v1/group-formations/{sessionId}/restore
GET  /api/v1/agent-directory
```

受控建群：

```http
POST /api/v1/group-formations/{sessionId}/provisioning-plans
GET  /api/v1/group-formations/{sessionId}/provisioning-plan
GET  /api/v1/group-provisioning-plans/{planId}?includeHistory=true
POST /api/v1/group-provisioning-plans/{planId}/approve
POST /api/v1/group-provisioning-plans/{planId}/execute
POST /api/v1/group-provisioning-plans/{planId}/cancel
```

异步 IM：

```http
POST /api/v1/im/events
GET  /api/v1/im/events/{receiptId}
GET  /api/v1/outbox?channel=im&status=&groupKey={groupKey}
```

完整请求、响应、错误和独立接入流程见[主干 IM 独立集成指南](group-formation-standalone-im-integration.md)
及 [API 参考](api-reference.md)。

## 9. 即时受理和回填

推荐的首次体验是：IM API 把消息持久化后立即返回 receipt；客户端展示“已受理，正在后台生成 Agent
推荐”；Worker 完成 `dispatch_async` 后，receipt 的 `result.analysis.groupFormation` 或 IM outbox
回填结构化卡片。

生成期间同群补充消息进入同一队列，不能越过首次请求。客户端保存未完成 receipt，页面刷新后继续
轮询。完成、失败、替代或取消均为终态；临时受理气泡不能当作 durable GM 推荐消息。

## 10. 持久化

专用领域表：

- `group_formation_session`
- `group_formation_recommendation`
- `group_formation_event`
- `group_provisioning_plan`
- `group_provisioning_event`

异步宿主还需要 durable message event、processing job/receipt 和 outbox。SQLite 和 PostgreSQL 参考实现
使用相同领域契约；多副本生产必须使用共享存储、CAS、租约和同群串行保护。

## 11. 安全和隔离保证

- 模块目录不导入通用意图实现。
- 建群命中时不调用通用意图引擎。
- 普通消息未命中时不产生领域状态，旧意图引擎由宿主调用且只调用一次。
- `requesterId/actorId/permissions` 必须由认证网关注入。
- Provisioning 副作用 API 在生产使用 `GM_AGENT_ORCHESTRATION_TOKEN`，同时仍需用户级授权。
- `sourceMessageId`、idempotency key 和 revision 不能由 UI 随机丢弃或重写。
- 真实平台凭证只存在于服务端适配器，不进入计划、日志或卡片。
- `active` 群不是 cancel API 的删除对象；群下线/解散应有单独的高风险生命周期。

## 12. 代码与验证

关键实现：

- `gmagent/scenarios/module_runtime.py`
- `gmagent/scenarios/group_formation_module.py`
- `gmagent/group_formation/*.py`
- `gmagent/api.py`
- `gmagent/async_processing.py`
- `gmagent/core_service.py`
- `gmagent/integration_store.py` / `gmagent/postgres_store.py`

关键测试：

- `tests/test_special_scenario_group_formation.py`
- `tests/test_group_formation.py`
- `tests/test_group_formation_llm.py`
- `tests/test_group_formation_sessions.py`
- `tests/test_group_provisioning.py`
- `tests/test_async_processing.py`

离线对抗集覆盖当前请求、礼貌条件句、教程、否定、延期、引述、真人/Agent 混合成员、规则外改写、
复合反馈和 Agent 推荐质量。新增目录能力或接入新 IM 平台时，应扩展这些测试而不是修改通用意图黄金集。
