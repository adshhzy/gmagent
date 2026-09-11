# 自然语言建群与成员组织：第一阶段实现

后续增量已实现：[第二阶段：岗位查询与混合群](group-formation-participant-phase-two.md)。本文保留第一阶段基线，第二阶段新增能力与当前生产限制以该增量文档为准。

更新时间：2026-09-09。实现开关：`GM_PARTICIPANT_FORMATION_ENABLED=true`，默认关闭。

本版本落实统一成员草稿、明确指定真人的身份核对、名单调整和模拟创建闭环。**不是完整的人／Agent 混合群生产实现**。原有 Agent 推荐、选择和 provisioning API 保持兼容。

## 1. 产品语义与当前边界

一句话建群的对象是沟通群及其成员，而不是必然包含 Agent 的执行团队。

- “帮我建一个销售复盘群，分析数据并写报告”：建立草稿，询问邀请谁；不把分析／写作推断为必须邀请 Agent，也不等待上传销售数据才受理建群。
- “拉韩舟、何嘉建一个销售复盘群”：查找当前来源群的可信真人名单，加入发起人，输出待确认名单。
- “拉韩舟、何嘉进群”：有活动草稿时补充该草稿，不重置原用途／群名。无草稿时不擅自新建群；邀请进现有群暂不支持。
- “加入杜妍”“去掉何嘉”“群名改为销售复盘群”：更新草稿。
- “人数上限改为2人”：真人上限按包含发起人的口径计算；立即更新约束。如果指定名单超额，保留名单并询问移除谁，而不是抛出人数冲突或自动删除指定成员。
- “最多3个成员”：总成员上限。第一阶段真人群中，总成员数与真人人数相同；不会把 Agent 上限当作真人上限。
- 闲聊不清除草稿；之后“回到建群流程”只读展示同一版本，也可直接继续调整名单。
- 同名不自动猜测。卡片展示完整显示名和 ID，回复完整显示名可完成消歧。查无此人时保留未解决引用，不能悄悄忽略后直接建群。
- “确认建群”：确认当前名单，重新核对可见成员；只执行本地 Mock。取消后再次确认不会创建。
- 明确要求 Agent 的初始请求仍走原 Agent 链路。明确同时指定人和 Agent 时保留真人草稿、标记混合需求并提示暂不支持混合执行，不偷偷退化成纯真人或纯 Agent 群。

第一阶段不支持：跨群／全公司通讯录、按岗位或项目自动找人、现有群补邀、真人与 Agent 联合推荐和执行、真实 IM 邀请、外部联系人、自动删除成员、真人审批流程、多活动草稿自动选择。复杂表述可能需要澄清，不宣称任意自然语言均可理解。

## 2. 模块与集成结构

仍由特殊场景 `collaboration.group_formation` 独占执行，版本在开启新能力后为 `1.1.0`。没有新增竞争路由，也没有修改通用意图识别实现。

- `gmagent/group_formation/participants.py`：成员／草稿模型、可信来源群名单解析、独立结构化解释器、数据库仓库、草稿状态和 Mock 创建授权。
- `GroupFormationScenarioModule`：前置认领、异步处理、统一场景投影及新旧模型兼容。构造函数可注入 `participant_service`；不注入时保留原行为。
- `GMAgentCoreService`：根据开关装配服务；将 Mock 创建的真人群注册为可进入的群运行时。
- 模拟器：消费 `groupDraft`，展示人和 Agent 分开的数量、名单、待核对引用、上限、执行模式及进入群入口。

新代码不把人包装成 `DirectoryAgent`，不往 `selectedAgentIds` 填真人 ID，不放宽原 Agent-only 数据模型的安全约束。

## 3. 数据契约

新业务模型版本为 **`participant-draft/1`**，与旧 Agent session schema 及实验性 LLM 协议 v2 无关。

`ParticipantDraft` 主要字段（JSON 为 camelCase）：

| 字段 | 含义 |
| --- | --- |
| `id`, `revision` | `pgd_` 开头的草稿 ID，递增版本 |
| `tenantId`, `platform`, `originGroupKey`, `requesterId` | 完整会话隔离范围 |
| `purpose`, `displayName` | 原始建群用途和当前群名 |
| `status` | `draft / needs_input / ready / cancelled / created / blocked` |
| `participants` | 已解析成员；允许没有 Agent |
| `references`, `unresolved` | 用户指定引用和无法唯一解析的引用；同名引用包含可见候选 |
| `maxHumans`, `maxTotalMembers` | 真人上限／总成员上限；null 表示未指定，不继承 Agent 上限8 |
| `agentPolicy` | `not_requested / forbidden / requested` |
| `issues` | 当前待补充／执行限制 |
| `parserMode` | `deterministic / llm / llm_unavailable / llm_ungrounded / mock_clarification` |
| `executionMode` | `disabled` 或 `mock`；不能把 Mock 当成已发送真实邀请 |
| `externalGroupId`, `groupKey` | Mock 创建后的群标识和模拟器入口 |

`Participant` 包含 `kind`、`directoryId`、`displayName`、`required`、`source`、`resolutionStatus` 和 `invitationStatus`。目前已解析真人入选来源为 `requester / named`，状态默认 `not_sent`；模拟创建后为 `added`，需结合 `executionMode=mock` 呈现为“模拟已加入”。

邀请状态契约已预留 `invited / pending_acceptance / denied / failed / unknown`，但第一阶段没有真实邀请执行器，不宣称这些状态已具备生产回调闭环。

## 4. API：不依赖通用意图识别

沿用独立特殊场景业务入口，不新增第二套 IM 接入协议：

`POST /api/v1/special-scenarios/group-formation/events?fallbackToCore=false`

- 使用既有 `IMMessageEvent`。
- 默认持久化异步受理，返回 HTTP 202 和 `receiptId`；需启用异步处理服务及 worker。
- `wait=true` 内联执行，返回 HTTP 200；没有注入异步服务时也会内联执行。
- 主干 IM 集成必须保持 `fallbackToCore=false`（默认），只有 `handled=false` 才调用主干自己的旧意图模块。
- `handled=true`、`specialScenarioOutcome=needs_clarification` 是模块内需要补充，**不能再交普通意图模块重复处理**。
- 只接受 `message.created`。重复事件沿用既有消息幂等契约，不能用同一个 `messageId` 表达新修改。

示例：

```json
{
  "eventId": "demo-event-1",
  "messageId": "demo-message-1",
  "tenantId": "example",
  "platform": "company-im",
  "conversation": {"id": "source-group"},
  "sender": {"id": "u1", "displayName": "梁清", "actorType": "human"},
  "content": {"text": "拉韩舟、何嘉建一个销售复盘群"},
  "members": [
    {"id": "u1", "displayName": "梁清", "actorType": "human"},
    {"id": "u2", "displayName": "韩舟-供应链", "actorType": "human"},
    {"id": "u3", "displayName": "何嘉-财务", "actorType": "human"}
  ],
  "timestamp": "2026-09-09T15:00:00+08:00"
}
```

后续修改和确认继续 POST 同一入口，保留 tenant/platform/conversation/sender，使用新的 eventId/messageId/timestamp。

结果读取与交付：

- `GET /api/v1/im/events/{receiptId}`：读取 `result.analysis.groupDraft`。
- `GET /api/v1/im/events/{receiptId}/stream`：沿用既有 receipt SSE。
- `GET /api/v1/special-scenarios/group-formation/receipts?groupKey=...`：读取来源群的处理回执。
- IM outbox 消息的 `payload.groupDraft` 携带该次回复的草稿快照；`payload.content` 为文本降级视图。刷新页面可从 outbox 重建历史卡片。
- `analysis.specialScenario.attributes.groupDraft` 提供统一场景投影；不是旧 `/group-formations/{id}` 的数据。
- 第一阶段没有按 `pgd_` ID 单独 GET/变更的 REST API；读取当前草稿可发送“回到建群流程”，或直接使用服务的带隔离范围仓库接口。

服务端 SDK：可直接构造 `ParticipantFormationService(store, resolver=..., registrar=...)` 并注入同一模块。仓库目前使用宿主 SQLite/PostgreSQL 连接事务接口；不是任意字典存储的通用实现。

## 5. 安全、存储和语言理解

- HTTP 入口沿用 `GM_AGENT_ORCHESTRATION_TOKEN` 的 Bearer 鉴权。主干 IM 网关必须从可信登录会话绑定 sender、tenant、conversation 和 members，不接受终端随意伪造身份或名录。该服务令牌是服务间凭据，不代替最终用户身份校验。
- 默认目录只有宿主当前群成员；不会枚举其他群、利用模型记忆找人或合成人员 ID。支持 IM camelCase 名录及宿主 engine 的 `name/actor_type` 格式。
- 新增 `participant_draft_scope`、`participant_draft_receipt` 两张独立表。按 tenant/platform/origin/requester 隔离活动草稿，以消息 ID 去重；数据库事务和版本栅栏保护并发更新。SQLite 使用立即事务；PostgreSQL 使用事务 advisory lock（本轮未做真实 PostgreSQL 验收）。
- 初始明确姓名、人数和确认走确定性快路径；需进一步语义理解的编辑调用独立的结构化 LLM，单次 provider 请求、无重试、外层9秒预算。失败保留原草稿并澄清，不退回通用意图执行。
- LLM 只能给出草稿编辑建议。新增引用必须来自本轮原文，最终身份必须经可见目录解析；数值约束必须有本轮明确证据。模型不能授予确认／取消权限。
- `确认建群` 等明确确认文本才允许进入创建。第一阶段不支持仅凭 LLM 判断的自由表述执行确认；复杂确认会澄清。
- 创建条件强制 `GM_GROUP_PROVISIONING_MODE=mock`、非 production 环境、存在 registrar。否则 `blocked`，无真实 IM 副作用。
- Mock 群 ID 由草稿 ID 确定。重试／重复确认返回同一群，不重新邀请、不重置已有群成员。注册失败后可通过事件重放恢复注册。
- 不复制原群消息、文件、身份权限或自动赋予其他成员群主角色。

## 6. 本地演示与验证

3031 的独立 demo 启动器已启用开关，不修改 `.env`、3030只读服务或历史对话。

打开 `http://127.0.0.1:3031/chat-simulator`，载入 Aurora 测试群，选择梁清，依次发送：

1. `帮我建一个销售复盘群，分析销售数据并撰写报告`
2. `拉韩舟、何嘉进群`
3. `加入杜妍`
4. `人数上限改为2人`
5. `去掉何嘉、杜妍`
6. 闲聊后发送 `回到建群流程`
7. `确认建群`

预期：始终是同一个草稿，保留用途；最终发起人和韩舟共2位真人、0 Agent，卡片标记 Mock，点击进入新群后可以作为这些模拟成员发言。

测试入口：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_group_formation_participants.py tests/test_group_formation_participants_core.py
.\.venv\Scripts\python.exe scripts/smoke_participant_formation.py --output reports/participant-smoke.json
node --test tests/test_group_formation_ui_state.mjs
```

smoke 仅连接本机3031，要求 development，创建独立的合成人物测试会话并使用 forceMock，不覆盖用户历史。用例覆盖用途→名单→增删→上限→闲聊→恢复→创建→重复确认，并断言原草稿 ID 不变。

## 7. 下一阶段（未实现）

接企业通讯录／项目关系和真实 IM 权限检查；统一真人／Agent 推荐和执行计划；实现每位成员的邀请回调、部分成功、超时核实、审批条件及多副本真实执行幂等。必须先明确宿主可用 API 和身份授权契约，不能把当前 Mock registrar 替换成一个网络请求就宣称生产可用。
