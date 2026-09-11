# 自然语言 Agent 建群特殊场景子模块设计

2026-09-09 增量：可选启用[真人成员草稿与模拟创建](group-formation-participant-drafts.md)。它仍属于同一特殊场景，不依赖通用意图模块；下文保留原 Agent-only 流程说明。真人、Agent 和混合群的已实现／待实现边界以新增文档为准。

自然语言 Agent 建群以 `collaboration.group_formation` 注册为特殊场景体系中的交互式子模块。它在
通用意图识别之前独立判断和处理建群请求，拥有自己的 LLM 解释器、Agent 推荐、会话状态机和受控建群
流程。未命中时返回 `None`，调用方把原消息交给现有意图链路。

需要把模块移植到仍使用旧版意图识别的主干 IM 时，直接参考
[主干 IM 独立集成指南](group-formation-standalone-im-integration.md)。本模块不要求主干升级 Intent Schema。

第四阶段增加持久建群 Worker、只读解释/澄清对话、跨轮约束来源、能力保底召回和多轮实测评估；新增接口和宿主接入示例见[第四阶段说明](group-formation-phase-four.md)。

[第五阶段](group-formation-phase-five.md)增加模块内部 v2 稀疏反馈协议（显式灰度，默认 v1）、解析质量诊断、静态能力摘要缓存、诚实的异步/渲染计时与开发/保留集门禁；仍不修改通用意图模块。外部 HTTP 与会话契约兼容。

当前 v2 为实验性协议，不能默认启用。[第六阶段](group-formation-phase-six.md)在本模块内部修正稀疏变更、只读边界与历史指代，并细分失败诊断；专用 HTTP/会话契约保持兼容。最新实测与补丁边界见[第七阶段验证报告](../reports/20260906_group_formation_stage7_validation.md)，历史基线见[第六阶段](../reports/20260906_group_formation_stage6_validation.md)及[第五阶段](../reports/20260906_group_formation_stage5_validation.md)。

## 1. 设计目标

[第七阶段](group-formation-phase-seven.md)进一步处理授权分句范围、独立数量槽位、可信相对预算及服务决策诊断。所有变更仍限制在本特殊场景模块，不改通用意图链路；专用 HTTP 与 session 契约兼容，新增诊断为可选字段。最新执行证据见[第七阶段验证记录](../reports/20260906_group_formation_stage7_validation.md)，默认协议保持 v1。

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

#### 闲聊后的接续与人数调整（2026-09-09）

会话关联来自持久化的当前用户活动会话，不依赖上一条消息是否为建群消息。普通闲聊原样回退；随后直接
发送“人数上限调整为 3 位”可以接续同一会话，无须引用旧卡片。仍要求同租户、同平台、同群、同发起人
且唯一活动会话；明确回复其他线程时不猜测。单独的“继续”“A”“好的”不作为跨话题接续依据。

- “返回建群流程”是只读回显当前条件和推荐，不修改 revision、选择或创建计划，也不恢复已取消/过期会话。
- 明确的上下限赋值支持“调整为、设为、放宽至”和中文数字，只有完整覆盖、授权成立时才走免 LLM 快路径。
  含不明要求的复合句仍走语义解析或澄清，不只执行已识别的半句话。
- 上限、下限、方案数量和预算是独立字段。可兼容的上下限不连带修改；首次“最多两位”不被解释为“恰好两位”。
  最新上限小于旧的“更多 Agent”/固定规模/模型推断下限时，解除旧规模偏好、恢复默认下限 1（存在仍有效的更早
  独立下限时恢复该值），并在回复和
  `feedback_applied.payload.memberBoundReconciliation` 中说明联动。原会话按持久来源证据直接兼容，无须重建。
  来源恢复沿持久化推荐历史向前核实：后续相对增员不抹掉独立下限，明确固定人数则替换此前的上下界；历史
  缺失或超过有界核实窗口时保守澄清。用户独立声明的“至少/下限”和 API 显式下限继续保留；同句“至少4位、最多2位”或明确保留下限时不自动修改，
  澄清会列出实际冲突数值并给出可执行的修改表达。
- “现在把Agent上限改为2个”只修改上限；“给我一个4个成员的方案”表示固定 4 人，不是改为 1 个或 4 个方案。
  完整获授权的固定人数也走免 LLM 快路径。
- 人数上限是硬约束，不表示一定推荐满员。卡片以结构化 `brief.constraints` 展示当前生效条件；原始需求
  只作为可展开背景，不用其中旧人数覆盖新值。解释/澄清回执不能提示“已更新方案”。

人数受限导致无法完整覆盖时，保留全部必需职责并优先推荐必需能力缺口最少、同档覆盖率最高的组合，再选择精简方案。
不能为满足人数而悄悄删除职责、必选成员或放松安全条件；部分覆盖方案明确标注缺口，不允许直接确认建群。

初次修复见[演示修复记录](../reports/20260909_group_formation_demo_fix_validation.md)；后续扩编再缩编的根因和
修正边界见[缩编修复验证](../reports/20260909_group_formation_shrink_validation.md)。后者修订了旧报告中一律拒绝跨下限缩编的策略。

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

模型输入目录不是完整原始 Directory。宿主先按 tenant、platform、visibility、requester permission 及当前
安全约束删除不可访问 Agent，再执行 Top-K；最终推荐阶段重新读取完整目录并再次硬过滤。默认推荐同时
执行无贡献成员和 Pareto 劣势方案剪枝，因此 `maxRecommendations` 表示返回上限，不保证为了填满卡片而
产生低价值组合。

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

每份计划都会经过 `approved` 审计状态。普通计划使用
`confirmationRequired=true, approvalMode=requester`，由发起人确认真实副作用后立即执行，不增加特权审批；
高风险计划使用 `approvalMode=privileged`，要求 `group_formation.approve_high_risk` 并停在
`pending_approval`。旧 `approvalRequired` 只作为兼容字段保留。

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
POST /api/v1/special-scenarios/group-formation/events
GET  /api/v1/special-scenarios/group-formation/receipts?groupKey={groupKey}
POST /api/v1/im/events
GET  /api/v1/im/events/{receiptId}
GET  /api/v1/im/events/{receiptId}/stream
GET  /api/v1/outbox?channel=im&status=&groupKey={groupKey}
```

独立主干接入使用第一个 POST，默认未命中返回 `handled=false` 且绝不调用旧意图；内置 WebUI 才设置
`fallbackToCore=true`。专用 Worker 在群运行时锁外完成建群 LLM 解析，再在锁内提交消息投影，避免数秒
模型调用阻塞同群状态读取。大目录先执行策略预过滤和确定性 Top-K 候选裁剪，最终硬过滤和团队推荐仍
使用最新完整目录。

完整请求、响应、错误和独立接入流程见[主干 IM 独立集成指南](group-formation-standalone-im-integration.md)
及 [API 参考](api-reference.md)。

## 9. 即时受理和回填

推荐的首次体验是：IM API 把消息持久化后立即返回 receipt；客户端展示“已受理，正在后台生成 Agent
推荐”；Worker 完成 `dispatch_async` 后，receipt 的 `result.analysis.groupFormation` 或 IM outbox
回填结构化卡片。

生成期间同群补充消息进入同一队列，不能越过首次请求。客户端保存未完成 receipt，优先订阅
`GET /api/v1/im/events/{receiptId}/stream`；SSE 断线时查询单 receipt，页面刷新后通过
`GET /api/v1/special-scenarios/group-formation/receipts?groupKey=...` 从服务端恢复。完成、失败、替代或取消均
为终态；临时受理气泡不能当作 durable GM 推荐消息。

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
- 建群推荐、会话、目录和 Provisioning API 在生产均使用 `GM_AGENT_ORCHESTRATION_TOKEN`，同时仍需
  Gateway 做用户级授权。
- 带附件消息只有在可信 Gateway 注入 `trustedAttachmentSummaries` 后才允许进入模块。
- 不合资格 Agent 的目录元数据在调用外部 LLM 前已删除，不能只依赖输出后的推荐过滤。
- 建群计划创建和执行前都会按最新目录重新验证 Agent 健康、容量、权限和安全约束。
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
