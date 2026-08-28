# GM Agent 项目结构与架构说明

本文档描述当前 GM Agent 仓库的代码组织、领域模型、运行时数据流、微服务边界和扩展方式。
接口字段与调用示例见 [API 接口参考](api-reference.md)，服务职责见
[微服务集成说明](microservice-api.md)。

## 1. 项目目标

GM Agent 面向 IM 群聊中的多人、多 Agent 协作场景，持续完成三类工作：

1. 任务识别：从分散、交错、可能冲突的对话中识别任务事件，维护意图轨迹，并在条件满足时形成正式任务。
2. Goal 与交互编排：处理简单问答、诊断、澄清、状态解释、主动提醒和单 Agent 服务请求。
3. 任务规划与派发：把已授权 AgentTask 编译为可执行图，经 Dispatcher 幂等提交持久执行引擎。

开发环境可以用一个 FastAPI 进程和内嵌 Worker 快速启动；生产拓扑将 API、Intent Worker、IM Outbox
Relay 和 Task Execution Dispatcher 拆成独立进程，共享 PostgreSQL。核心算法不依赖 WebUI，可以被
IM Connector、记忆服务、任务执行引擎和自动化测试直接调用。

## 2. 系统边界

| 系统 | 权威数据 | GM Agent 的交互方式 |
| --- | --- | --- |
| 外部 IM / IM Adapter | 租户、群、成员稳定 ID、原始消息、群内顺序、发送结果 | 写入 IM 事件；接收 Relay 的稳定出站信封 |
| 记忆与上下文引擎 | 完整短期对话、中长期记忆、成员画像、外部任务引用 | 响应上下文查询或推送 ContextBundle，消费 `memory` outbox |
| GM Agent Core | MessageAct、GoalTrack、意图轨迹、任务投影、ActionPlan、AgentTask | 本仓库 API 与 Intent Worker |
| GM IM Outbox Relay | IM 投递租约、重试和 ack 状态 | 原子领取 `im` outbox，调用 IM Adapter |
| Task Execution Dispatcher | 规划检查点、图 SHA、提交幂等键和 execution ID | 领取 AgentTask 与 Goal 命令事件，调用拆解与执行 API，回写 plan/task/goal events |
| Temporal Execution Core | workflow、节点进度、产物、错误 | 接收执行图并提供持久执行与查询 |

GM Agent 不直接调用具体 IM SDK，不在核心事务中执行 Agent 任务，也不把长期记忆抽取逻辑内置到
意图识别流程。所有外部副作用均通过 outbox 与核心状态一起提交。

## 3. 总体架构

```mermaid
flowchart LR
    IM[外部 IM] --> ADAPTER[IM Adapter]
    ADAPTER -->|POST /api/v1/im/events| API[GM Core API]
    WEB[WebUI] -->|兼容 API + groupKey| API
    API --> INBOX[持久化 IM Inbox]
    INBOX --> DB[(PostgreSQL / SQLite)]
    WORKER[Async Worker] -->|lease claim| INBOX
    WORKER --> CORE[GMAgentCoreService]
    CORE --> CTX[ContextProvider]
    CTX -->|POST /v1/context/query| MEMORY[记忆与上下文引擎]
    CORE --> ENGINE[GMAgentEngine]
    ENGINE --> FILTER[高召回预过滤]
    FILTER --> ROUTER[状态感知路由]
    ROUTER --> FAST[确定性简单查询]
    ROUTER --> ACT[MessageAct Skill]
    ROUTER --> INTENT[Task Intent Skill]
    ACT --> MODEL[模型 Provider Adapter]
    INTENT --> MODEL
    MODEL --> NORMALIZE[严格 Schema 解析与语义修复]
    FAST --> GOAL[GoalTrack / ActionPlan]
    NORMALIZE --> GOAL
    NORMALIZE --> MERGER[Candidate / Task / AgentTask]
    GOAL --> CORE
    MERGER --> CORE
    CORE --> DB
    RELAY[IM Outbox Relay] -->|claim / lease| DB
    RELAY -->|幂等 Webhook| ADAPTER
    DB -->|channel=memory| MEMORY
    DISP[Task Execution Dispatcher] -->|claim task outbox| DB
    DISP -->|task-decompositions + plan-events| API
    DISP -->|Idempotency-Key + graph| EXEC[Temporal Execution Core]
    DISP -->|POST /api/v1/task-events| API
    DISP -->|POST /api/v1/goal-events| API
```

## 4. 仓库目录

```text
gmagent/
├─ server.py                         FastAPI 应用装配与 WebUI 兼容路由
├─ run.py                            本地启动入口
├─ pyproject.toml                    Python 项目与工具配置
├─ requirements.txt                 运行依赖
├─ .env.example                     环境变量示例
├─ gmagent/
│  ├─ api.py                         版本化 /api/v1 微服务路由
│  ├─ core_service.py                多群应用服务、锁、幂等、outbox 编排
│  ├─ integration_schema.py          IM、上下文、outbox、任务回执契约
│  ├─ integration_store.py           SQLite 状态、幂等表和 outbox 适配器
│  ├─ postgres_store.py              PostgreSQL 共享状态、inbox、租约和 outbox
│  ├─ async_processing.py            独立 worker、消息版本与撤回/编辑补偿
│  ├─ service_runtime.py              API/Worker 服务装配、启动和关闭生命周期
│  ├─ runtime_policy.py               生产模式、Mock 禁用和 Provider 凭证保护
│  ├─ batch_envelope.py              微批输入信封、顺序和逐条投影契约
│  ├─ batch_intent.py                同群微批正式任务意图识别
│  ├─ task_dispatch_store.py          任务派发检查点、租约、幂等和重试状态
│  ├─ task_dispatcher.py              规划、提交、轮询与状态回传状态机
│  ├─ task_dispatcher_api.py          独立 Dispatcher 运维 API
│  ├─ outbox_relay.py                 IM Outbox claim、续租、重试与 HTTP 投递
│  ├─ storage.py                     本地/云存储工厂与统一契约
│  ├─ engine.py                      单群意图识别编排与确定性策略修复
│  ├─ pre_filter.py                  多语言高召回信号与副作用/结构特征
│  ├─ routing.py                     相关状态解析、分层路由与上下文预算
│  ├─ message_act_skill.py            轻量服务请求与逐消息 MessageAct 识别
│  ├─ execution_intent.py              执行意图、用户授权和副作用判定
│  ├─ goal_orchestration.py           GoalTrack 合并、ActionPlan 与批末仲裁
│  ├─ interaction_policy.py           通用解释、诊断和友好交互策略
│  ├─ semantic_policy.py              事实与操作语义归一规则
│  ├─ fact_semantics.py                任务事实 stable key、冲突与 supersede 语义
│  ├─ group_member_policy.py           群成员身份、能力和权限归一
│  ├─ agent_registry.py                Agent 能力目录、可用性与执行画像索引
│  ├─ agent_task_revision.py           AgentTask 来源版本与修订一致性
│  ├─ intent_skill.py                Prompt 与动态模型输入构造
│  ├─ schema.py                      Intent Schema V2 与 Pydantic 模型
│  ├─ state_merger.py                意图轨迹、任务和 Agent 任务状态机
│  ├─ llm_client.py                  Provider 路由和统一调用入口
│  ├─ structured_llm.py              跨 Provider 严格结构化调用与重试
│  ├─ prompt_cache.py                 稳定 Prompt 前缀和缓存遥测归一
│  ├─ openai_client.py               OpenAI Responses API 适配器
│  ├─ deepseek_client.py             DeepSeek 官方 API 适配器
│  ├─ bailian_client.py              阿里云百炼适配器
│  ├─ modelarts_client.py            华为云 ModelArts 适配器
│  ├─ openai_compatible_chat.py      Chat Completions 兼容公共实现
│  ├─ model_catalog.py               模型目录、Provider 和访问状态
│  ├─ task_decomposer.py              用户保护拓扑与自主 PlanDraft 编译
│  ├─ task_decomposition_skill.py      任务拆解 Prompt 和结构化规划调用
│  ├─ task_decomposition_service.py   拆解、持久化和远程 preview 编排
│  ├─ task_decomposition_schema.py    拆解请求与中间计划契约
│  ├─ maos_task_graph.py              MAOS 图生成、校验和确定性 ID
│  ├─ task_plan_store.py              本地或 S3 任务图持久化
│  ├─ mock_skill.py                  本地 Mock Skill
│  ├─ presets.py                     普通预设和黄金集加载
│  ├─ group_profiles.py               模拟器群设定加载与成员完整性校验
│  ├─ evaluation.py                  单样本结果优先评分
│  ├─ batch_evaluation.py            批量测评调度、持久化和汇总
│  ├─ historical_rescoring.py         意图历史报告免重跑重评分
│  ├─ task_graph_evaluation.py        任务图语义评分
│  ├─ task_graph_batch_evaluation.py  任务图黄金集批量运行
│  ├─ task_graph_golden.py             任务图黄金集加载、切分和结构校验
│  ├─ task_graph_historical_rescoring.py 任务图历史报告免重跑重评分
│  └─ demo_data.py                   早期演示数据兼容模块
├─ scripts/
│  ├─ run_async_worker.py             独立 Intent Worker 启动入口
│  ├─ run_outbox_relay.py             独立 IM Relay 启动入口
│  ├─ run_task_dispatcher.py          独立 Dispatcher 启动入口
│  └─ run_realistic_acceptance.py     真实长群聊验收运行器
├─ web/
│  ├─ index.html                     原生 WebUI 页面结构
│  ├─ app.js                         UI 状态、API 调用和结果呈现
│  ├─ styles.css                     响应式样式
│  ├─ chat-simulator.html            独立 IM 风格群聊模拟器
│  ├─ chat-simulator.js              预设运行、单群状态和 IM outbox 呈现
│  ├─ chat-simulator.css             独立群聊模拟器样式
│  ├─ multi-group.html               多群并发模拟器
│  ├─ multi-group.js                 异步批次、Worker 和 LLM 观测
│  └─ multi-group.css                多群模拟器样式
├─ presets/                          可交互普通群聊预设
├─ golden_test/
│  ├─ easy/                          容易样本
│  ├─ medium/                        中等样本
│  ├─ hard/                          困难样本
│  ├─ extreme/                       极难样本
│  ├─ evaluation_contracts.json      评分窗口和硬约束
│  ├─ manifest.json                  数据集清单
│  └─ validate.py                    黄金集结构校验
├─ evaluation_runs/                  批量测评结果，运行时生成
├─ task_graph_golden/                任务拆解执行图黄金集与评分期望
├─ group_profiles/                   独立群聊模拟器的群设定
├─ reports/                          汇总与历史重评分报告
├─ tests/                            单元、契约和端到端测试
└─ docs/                             架构和 API 文档
```

## 5. 代码分层

### 5.1 接口层

`server.py` 创建 FastAPI 应用、加载 `.env`、装配 Core Service，并提供两组路由：

- `/api/v1/*`：面向外部系统的微服务契约，由 `gmagent/api.py` 定义。
- `/api/*`：现有 WebUI、预设和测评使用的兼容接口。涉及群状态的接口通过 `groupKey` 转发到同一个 Core Service。

静态文件由 FastAPI 直接提供。`/{file_name:path}` 位于最后，避免吞掉 API 路由。

### 5.2 应用服务层

`GMAgentCoreService` 是微服务化后的应用入口，职责包括：

- 根据 `tenantId + platform + groupId` 生成确定性的 opaque `groupKey`。
- 按需加载或创建 `GroupRuntime`。
- 为每个群维护独立 `asyncio.Lock`，保证同群消息串行处理。
- 调用 ContextProvider 获取外部上下文。
- 调用只属于该群的 `GMAgentEngine`。
- 比较处理前后快照，生成 IM、memory 和 task outbox。
- 在一个存储事务中提交群状态、幂等响应和 outbox（SQLite 或 PostgreSQL）。
- 处理人工确认、成员更新、上下文更新和任务执行回执。

`GroupRuntime` 中保存：

| 字段 | 说明 |
| --- | --- |
| `group_key` | 服务生成的群运行时主键 |
| `tenant_id/platform/group_id` | 外部系统身份三元组 |
| `display_name` | 群显示名 |
| `engine` | 单群 `GMAgentEngine` |
| `group_members` | 成员、角色、Actor 类型和决策权限 |
| `context` | 最近一次 ContextBundle 缓存 |
| `metadata` | sequence 游标、trace、最后事件和会话元数据 |
| `lock` | 同群串行锁 |

### 5.3 领域编排层

`GMAgentEngine` 只处理一个群。单条消息的流水线如下：

1. 将 `ChatMessageIn` 规范化为 `ChatMessage`，补齐消息 ID 和时间。
2. 执行 `prefilter_message`。
3. `routing.py` 结合消息复杂度、回复关系和相关 Goal/Candidate/Task 选择
   `drop/observe/deterministic/message_act/task_intent/hybrid`。
4. 合并 ContextBundle 与当前群最近消息，按消息 ID 和版本去重，并按所选阶段控制上下文预算。
5. 日期/星期等精确简单查询走确定性快路径；服务请求调用 MessageAct Skill；正式任务调用 Task Intent Skill。
6. 使用严格 Pydantic Schema 解析输出，并执行归属、权限、事实、操作和 Agent 能力的语义校验与有限修复。
7. MessageAct 合入 GoalTrack 并生成 ActionPlan；TaskEvent 合入 Candidate/Task/AgentTask。
8. 微批按原消息顺序逐条投影，并在批末抑制被后续纠正、取消或替代的过时命令。
9. 结构化批输出或逐条投影校验失败时回滚批状态，使用严格串行模式安全重跑。
10. 返回预过滤、路由、LLM/确定性调用元数据、合并结果、ActionPlan 和状态快照。

### 5.4 状态合并层

`TaskStateStore` 是单群领域状态机。它维护：

- `messages`：最近 200 条已处理消息。
- `tasks`：正式任务，以 task ID 为键。
- `candidates`：意图轨迹，包括未合入、已合入后重新打开和已忽略轨迹。
- `decisions`：最近 GM 决策。
- `llm_calls`：模型、token、延迟、结构化返回和任务影响。
- `agent_tasks`：建议或等待派发的 Agent 任务卡。
- `goal_tracks`：跨消息维护的轻量目标、事实、revision 和执行状态。
- `action_plans`：每条消息产生的执行/交互命令及批末抑制记录。
- `goal_attempts/goal_diagnoses/goal_inquiries`：执行尝试、机器可读阻塞诊断和只读追问记录。
- `processing_batches`：异步微批 ID、消息位置、分析模式和串行回退原因。
- `metrics`：分析、跳过、候选、提交、自动成任务等计数。

模型不直接替换最终任务。模型返回 `TaskEvent`，合并器根据 operation、link、证据、置信度、权限、
冲突和任务形成策略决定进入 Candidate 还是正式 Task。

## 6. 核心领域对象

### 6.1 消息

消息同时保留稳定身份和可读身份：

- `authorId`：外部 IM 的稳定用户或 Agent ID，用于权限匹配。
- `author`：显示名，用于 Prompt 和 UI。
- `authorType`：`human`、`agent` 或 `system`。
- `mentions`、`replyToMessageId`、`threadId`：用于归属和指代消歧。

不能只用显示名验权。同名或改名成员应依赖 `authorId`。

### 6.2 意图轨迹 Candidate

Candidate 是逐步积累的任务意图，不等同于正式任务。主要字段：

- `id`：后续模型必须精确返回的轨迹 ID。
- `status`：`pending`、`merged` 或 `ignored`。
- `track_state`：面向生命周期的细分状态。
- `event`：当前合并后的结构化 TaskEvent。
- `revision`：轨迹修订号。
- `target_task_id/merged_task_id`：与正式任务的关联。
- `formation_score`：形成正式任务的成熟度。
- `readiness_score`：交给 Agent 执行的可运行度。
- `promotion_status`：任务形成阶段。
- `field_items/conflicts`：可追溯事实和未解决冲突。

`track_state` 的主要值：

| 值 | 含义 |
| --- | --- |
| `pending_new_intent` | 尚未形成任务的新意图 |
| `awaiting_task_confirmation` | 信息接近完整，但等待任务成立确认 |
| `ready_to_promote` | 已达到人工正式化条件 |
| `merged_into_task` | 已被正式任务吸收，保留为历史来源 |
| `pending_task_change` | 针对既有正式任务的待确认变更 |
| `reopened_task_change` | 已合入轨迹因新对话重新打开，等待再次更新任务 |
| `ignored` | 被拒绝、取消或低质量轨迹 |

### 6.3 正式任务 Task

正式任务保存当前有效状态，同时通过 `history` 和 `field_items` 保留历史事实。结构化描述包括：

- `title`、`objective`、`deliverable`
- `owner`、`participants`、`deadline`、`priority`、`status`
- `scope`、`inputs`、`execution_steps`、`acceptance_criteria`
- `constraints`、`dependencies`、`risks`
- `readiness_score`、`missing_fields`、`is_runnable`
- `has_unresolved_conflicts`、`conflicts`
- `execution`、`execution_status`

互斥值不会直接从历史删除。`FieldMutation` 使用 `semantic_key`、`conflict_group`、`set`、
`supersede` 和 `remove` 表示当前值如何覆盖旧值，从而兼顾当前状态和审计历史。

### 6.4 Agent Task

Agent Task 是面向下游执行编排的任务卡，不是正式任务本身。它可能关联 `source_track_id`，也可能
关联 `source_task_id`。

| 状态 | 含义 | task outbox |
| --- | --- | --- |
| `pending_human_confirmation` | GM 建议由 Agent 执行，需要人确认 | `gm.agent-task.proposed` |
| `ready_to_plan` | Goal 预检通过且群内多 Agent 能力并集完整，等待生成执行图 | `gm.agent-task.planning-requested` |
| `planning_blocked` | Goal 新版本引入了当前群无法覆盖的能力或缺失输入 | `gm.agent-task.planning-blocked` |
| `awaiting_dispatch_authorization` | 图已生成并验证，但仍等待执行授权 | memory plan observation；暂不产生 dispatch |
| `ready_to_dispatch` | 有明确且有权限的派发指令 | `gm.agent-task.dispatch-requested` |
| 执行回执状态 | 已被任务引擎接收、运行、完成或失败 | 由 `/api/v1/task-events` 更新 |

### 6.5 GM 决策

决策拆成三个维度：

- `action`：产品语义动作，如 `ask_clarification`、`group_sync`、`suggest_agent_task`。
- `external_action`：外部副作用，如 `none`、`group_message`、`private_message`、`dispatch_agent`。
- `internal_policy`：内部策略，如 `ignore`、`observe`、`await_confirmation`、`commit`。

`silence` 和 `hold` 对群聊都不发言，但内部策略分别是 `ignore` 与 `observe`。旧式协作决策在需要外部
动作且存在 `message_draft` 时产生 IM Outbox；Goal ActionPlan 的有效 `interaction_commands`（例如
`direct_answer`、澄清和状态反馈）直接产生同一类 `im / gm.collaboration.requested` Outbox。

## 7. Intent Schema V2

模型顶层输出包括：

- `schema_version = 2.0`
- `is_task_related`
- `message_role_in_task`
- `task_events[]`
- `context_links[]`
- `collaboration_intents[]`
- `should_gm_agent_speak`
- `gm_agent_decision`

每个 TaskEvent 独立携带 operation、link_type/link_id、formation_signal、结构化任务描述、
field_mutations、证据、reason_codes 和 confidence。

生命周期硬约束：

1. `new_intent` 不允许直接 commit。
2. `candidate` 必须链接真实 Candidate ID，仍不能由模型直接变成任务。
3. 只有链接正式 task ID 的事件才可能 `commit_update`。
4. Candidate 是否自动成任务由后端策略、权限、冲突和形成度共同决定。

## 8. 预过滤策略

`pre_filter.py` 只做高召回特征提取，区分时间引用与真正 deadline、普通 mention 与 GM/Agent 请求，
并独立标记权限、付款、外发和删除等副作用。`routing.py` 再结合 reply/thread、活跃 Goal、相关
Candidate/Task 与消息复杂度，在 `drop/observe/deterministic/message_act/task_intent/hybrid`
之间选择执行路径和上下文预算。

预过滤与路由都不是任务证据。只有空消息、无上下文噪声等可以硬跳过；短确认、取消、进度和表情在
回复活跃目标时仍进入分析。跳过或仅观察消息仍会：

- 进入消息窗口。
- 产生 `silence + ignore` 决策。
- 产生 memory outbox，供记忆引擎保存完整对话。

## 9. 外部上下文

`ContextProvider` 支持：

1. 拉取模式：配置 `GM_CONTEXT_ENGINE_URL` 后调用 `{baseUrl}/v1/context/query`。
2. 推送模式：上下文引擎调用 `PUT /api/v1/groups/{group_key}/context` 更新缓存。

拉取失败时使用最近缓存并标记 `cached-fallback`。长期记忆只用于消歧，不能单独创建、提交或覆盖任务。

## 10. 持久化结构

开发模式单测仍可直接构造 `IntegrationStore`（SQLite）。运行时入口只走 PostgreSQL：
配置 `SQL_SERVER` + `SQL_PASSWD`（固定用户 `cellmem`、库 `gmagent`，对应
`CREATE DATABASE gmagent OWNER = cellmem`），保存群状态、消息版本、durable inbox、job lease、
幂等结果和 transactional outbox。执行图还可通过 `GM_TASK_GRAPH_S3_BUCKET` 写入 S3 兼容对象存储。

### 10.1 `group_state`

每行保存一个群的外部身份、成员、metadata、ContextBundle、`TaskStateStore.snapshot()`、当前模型和时间。
进程重启后按需恢复，不重放消息，也不重复调用 LLM。

### 10.2 `idempotency`

- IM key：`im:{groupKey}:{eventId}`
- 任务回执 key：`task:{eventId}`
- Goal 回执 key：`goal:{groupKey}:{eventId}`
- 规划回执 key：`agent-task-plan:{eventId}`

重复事件直接返回首次响应，并把 `duplicate` 改为 `true`。

### 10.3 `outbox`

保存 `im`、`memory`、`task` 三类外部事件及其
`pending/delivering/delivered/failed/superseded` 状态。群状态、幂等响应和本次 Outbox 在同一个
数据库事务中提交；SQLite 使用 `BEGIN IMMEDIATE`，PostgreSQL 使用行锁、事务和 group advisory lock。

## 11. 并发、顺序和一致性

### 11.1 同群串行、跨群并行

单进程内每个 GroupRuntime 有独立异步锁；多进程 PostgreSQL 部署还使用群级数据库锁和提交前消息版本
校验。相同群的状态按序投影，不同 groupKey 可并行等待模型响应。同群连续 created 消息可共享一次
微批模型调用，但每条消息仍保留独立 receipt、幂等键和状态投影。

### 11.2 IM 顺序

外部 IM 可以提供群内连续递增 `sequence`。已有游标时只接受 `lastSequence + 1`。乱序或缺口返回
HTTP 409。没有可靠每群连续序号时不要填写 sequence，服务按到达顺序处理。

### 11.3 失败回滚

LLM、上下文或数据库提交抛出异常时，Core Service 用处理前 snapshot 恢复内存状态。事务失败不会留下
半份 Outbox；异步 Worker 在最终提交前再次检查消息版本和生命周期，编辑或撤回后的旧 LLM 结果不能落库。

### 11.4 Reset

重置会清除消息、任务、Candidate、决策、LLM 调用、Agent Task、Context、sequence、幂等记录和
outbox；保留群身份、成员和模型，适合 WebUI 与测评从头重放。

## 12. 模型 Provider 层

模型使用 provider-qualified ID 避免同名冲突，例如：

- OpenAI：`gpt-5.4-mini`
- DeepSeek 官方：`deepseek:deepseek-v4-flash`（当前默认）、`deepseek:deepseek-v4-pro`
- ModelArts：`modelarts:deepseek-v4-flash`、`modelarts:deepseek-v4-pro`
- 百炼：`glm-5.1`、`glm-5.2`

各适配器统一返回 `IntentResult` 和 meta。meta 记录 provider、模型、网络和总延迟、input/output token、
重试、fallback、解析修复及错误。OpenAI 使用 Responses API 严格 JSON Schema；兼容 Provider 复用
Chat Completions 公共解析器。

## 13. WebUI 架构

WebUI 使用原生 HTML、CSS 和 JavaScript，没有构建步骤。`web/app.js` 负责主控制台；
`web/chat-simulator.js` 负责更接近真实 IM 的独立单群页面；`web/multi-group.js` 负责并发压测页面。
这些页面共同负责：

- 群运行时选择和 groupKey 注入
- 模型选择
- 普通预设、黄金集逐句和自动运行
- Candidate 人工确认和拒绝
- 消息、任务、轨迹、GM 决策、Agent Task 和 LLM 调用呈现
- 三类 outbox 积压和 Context 版本
- 单样本与批量黄金测评结果

单群页面读取 GM Agent 主动回复时直接用当前 `groupKey` 查询 `im` outbox。由于 Outbox API 按时间升序
并受 500 条上限约束，禁止先读取全局列表再在浏览器中按群过滤。页面只投影回复，不 ack outbox，真实投递
仍由 Relay 和 IM Adapter 负责。

页面兼容 API 与外部 v1 API 最终调用同一个 Core Service，因此 WebUI 展示的是外部 IM 使用的同一状态。

## 14. 测评体系

黄金集按 easy、medium、hard、extreme 分层，覆盖多任务交错、共识漂移、权限、Candidate 重开、阻塞、
取消、依赖碰撞、Agent 建议、未授权派发、转述和歧义指代。

意图黄金集评分以最终任务结果为主，同时检查轨迹安全、主动协作窗口和逐句诊断。任务图黄金集独立评估
规划策略、节点语义、依赖、Agent 分配、图合法性和稳定性。两类批量调度器都为每个 case 使用隔离
Engine，并分别持久化到 `evaluation_runs/{jobId}` 与 `evaluation_runs/task_graph/{jobId}`；历史报告可在不
重跑模型的情况下按新版评分器重算。

## 15. 关键环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `GM_AGENT_ENVIRONMENT` | `development` | `production/prod` 时强制禁用 Mock 执行和 Mock 降级 |
| `GM_AGENT_HOST` | `127.0.0.1` | 监听地址 |
| `GM_AGENT_PORT` | `3030` | 监听端口 |
| `SQL_SERVER` | — | PostgreSQL host 或 host:port（必配） |
| `SQL_PASSWD` | — | PostgreSQL 密码（必配；用户固定 `cellmem`，库固定 `gmagent`） |
| `GM_AGENT_EMBEDDED_WORKERS` | `4` | API 内 worker 数；生产独立 worker 时设为 `0` |
| `GM_AGENT_DEBOUNCE_MS` | `1000` | 非撤回消息的短暂缓冲 |
| `GM_AGENT_INTENT_BATCHING_ENABLED` | `true` | 是否启用同群语义微批 |
| `GM_BATCH_INTENT_RETRY_LIMIT` | `1` | 批结构修复次数，失败后安全回退严格串行 |
| `GM_AGENT_TIMEZONE` | `Asia/Shanghai` | 简单日期问答和相对截止时间的业务时区 |
| `GM_TASK_GRAPH_S3_BUCKET` | 空 | S3 兼容执行图 bucket |
| `GM_CONTEXT_ENGINE_URL` | 空 | 外部上下文引擎 base URL |
| `GM_AGENT_MODEL` | 模型目录默认值 | 启动模型 |
| `GM_AGENT_AVAILABLE_MODELS` | 内置列表 | WebUI 可选模型 |
| `GM_AGENT_TASK_FORMATION_POLICY` | `assisted` | `manual`、`assisted` 或 `auto_authorized` |
| `GM_AGENT_REASONING_EFFORT` | `low` | OpenAI reasoning effort |
| `GM_AGENT_TIMEOUT_SECONDS` | `30` | OpenAI 请求超时 |
| `GM_AGENT_MOCK_LLM` | `0` | 强制 Mock，仅开发/测试环境允许 |
| `GM_AGENT_FALLBACK_TO_MOCK` | `1` | 模型失败后是否 Mock 降级；生产环境固定关闭 |
| `OPENAI_API_KEY` | 空 | OpenAI 凭证 |
| `DEEPSEEK_API_KEY` | 空 | DeepSeek 官方凭证 |
| `DASHSCOPE_API_KEY` | 空 | 百炼凭证 |
| `MODELARTS_API_KEY` | 空 | ModelArts 凭证 |

完整示例见 `.env.example`。密钥只写入 `.env` 或部署平台 Secret，不应提交到 Git。

## 16. 本地运行与验证

```powershell
.\.venv\Scripts\python.exe run.py
```

- WebUI：`http://127.0.0.1:3030/`
- 独立群聊模拟器：`http://127.0.0.1:3030/chat-simulator`
- 多群并发模拟器：`http://127.0.0.1:3030/multi-group`
- OpenAPI：`http://127.0.0.1:3030/docs`
- 健康检查：`http://127.0.0.1:3030/healthz`

测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

## 17. 扩展指南

### 新增 IM 平台

1. 将平台消息映射为 `IMMessageEvent`。
2. 使用稳定 sender ID，传递 mentions、reply、thread 和附件元数据。
3. 调用 `/api/v1/im/events`。
4. HTTP 202 时保存 receipt，并轮询 `/api/v1/im/events/{receipt_id}` 到终态。
5. 消费 `im` outbox，按 outbox ID 去重，并回写 ack/fail。

Core Service 不需要平台特定分支。

### 新增模型 Provider

1. 实现异步 Intent Skill 适配器。
2. 返回 `IntentResult` 和统一 meta。
3. 在 `model_catalog.py` 注册 provider-qualified ID。
4. 在 `llm_client.py` 增加路由。
5. 增加结构化输出、token、重试和 fallback 测试。

### 替换持久化

`storage.py` 已提供 SQLite/PostgreSQL 选择；新后端必须保持 group、message projection、processing
lease、idempotency 和 outbox 的原子语义。异步 worker 入口见 `scripts/run_async_worker.py`。

## 18. 当前限制

当前版本已具备共享存储和独立 worker；生产上线仍应处理：

1. API 尚未内置认证授权。
2. SQLite 仍只支持单实例；多副本必须启用 PostgreSQL。
3. 已内置 outbox claim/lease 和通用 HTTP Relay；具体 IM 平台仍需把稳定 Webhook 信封映射为
   平台 SDK/API 请求，并以 outbox ID 做最终幂等。
4. ContextProvider 当前由 worker 对每条非重复 IM 事件拉取上下文，包括最终被 prefilter 跳过的消息；需结合
   延迟预算把预过滤前移，或增加缓存和并行预取。
5. `forceMock` 是调试字段；系统在 `GM_AGENT_ENVIRONMENT=production`
   时会直接拒绝，不再仅依赖生产网关剥离。
6. 群成员变化依赖 connector 提供完整快照或调用成员更新接口。
7. 任务回执是可信接口，生产环境必须使用服务身份认证、签名或 mTLS。
