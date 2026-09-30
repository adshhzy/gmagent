# 群聊状态脑图模块

当前任务中心已使用 schema 1.4 工作轨迹聚合视图，启动、数据源校验、只读预览和状态边界详见 [工作轨迹脑图首轮优化](visualization-workstreams-v1.md)。下文保留 schema 1.3 记录级兼容模式的设计说明。

## 目标

该模块把 GM Agent 已提交的群状态投影为可交互脑图，展示目标、意图 Candidate、正式 Task、AgentTask、ActionPlan、执行状态以及消息证据。它是只读投影，不改变意图识别、任务形成或派发状态。

## 数据流

```mermaid
flowchart LR
    A["GroupStateStore /api/v1/groups/:key/state"] --> B["V5/V6 状态别名适配"]
    B --> C["确定性 Graph Projector"]
    C --> D["GET /api/v1/groups/:key/state-graph"]
    D --> E["Agent 任务中心"]
    E --> F["G6 双向脑图"]
    E --> G["节点详情面板"]
```

投影服务在与现有 `/state` 接口相同的 `state_consistent` 读锁中读取快照，避免一次图查询混合两个修订版本。它通过稳定 ID 和显式引用建立关系：

- Candidate `target_task_id` / Task `source_candidate_id`：`evolves_to`
- Task `source_task_id` / Candidate `source_track_id` 到 AgentTask：`executes_as`
- ActionPlan `source_action_plan_id` 到 AgentTask：`proposed_by`
- Task 的真实任务 ID 依赖：`depends_on`
- `evidence_message_ids`：`evidence_for`
- 相同 `canonical_work_id` / `work_intent_id`：`same_work_stream`

不会按标题相似度猜测关系。找不到目标的显式引用会进入 `diagnostics.orphanReferences`；普通描述性依赖不会被误报为图关系。

### ActionPlan 投影规则

底层 ActionPlan 集合同时承担逐消息决策审计用途，因此不能直接等同于“当前执行计划”。脑图按以下规则生成当前视图：

- 只有包含有效执行命令、有效规划请求、被抑制命令，或被 AgentTask 精确引用的计划，才有资格成为独立节点；
- 仅包含 `goal_mutations` 的记录折叠进对应 Goal 的“最近目标变更”，不再生成重复方框；
- 没有 AgentTask 精确引用的计划，按 `goal_ids`、命令工作项引用或 V6 `resolved_work_ref` 聚合，只保留该工作流最新的一条；
- 被 AgentTask 引用的计划始终保留，确保来源关系不丢失；
- 只有被抑制且没有有效输出的计划标记为 `superseded`，因此不会出现在“进行中”；
- `summary` 和 `diagnostics` 同时返回源计划数、实际投影数和折叠数，保证折叠行为可观测。

ActionPlan 标题优先使用明确摘要、关联 AgentTask 标题、命令目标、目标变更文本和执行动作，不再统一显示“GM 动作计划”。详情保留来源消息、关联目标、有效输出、抑制原因和同工作流历史数量。

## 为什么渲染阶段不调用 LLM

意图系统已经产生 Candidate、Task、AgentTask 和 ActionPlan 等结构化事实，画图所需的节点、状态和主关系可由这些事实确定性生成。渲染时再调用 LLM 会带来关系幻觉、额外延迟、成本和同一状态多次渲染不一致。因此当前实现不依赖任何 LLM。

以后如果需要跨任务的“语义相关”辅助连线，可以新增异步 enrichment 层，但必须：

1. 与事实边分层存储和显示；
2. 标注模型、置信度和来源证据；
3. 失败时不影响基础脑图；
4. 不覆盖确定性关系。

## API

```text
GET /api/v1/groups/{group_key}/state-graph
    ?scope=active|attention|all
    &includeEvidence=false
    &maxNodes=180
```

响应的主要字段是：

- `nodes`：状态节点，包含 `kind`、原始 `sourceStatus`、统一 `canonicalStatus`、`recordRef` 和详情数据；
- `layoutEdges`：只用于生成稳定树布局的包含关系；
- `relationEdges`：业务关系边，布局完成后叠加，避免关系环破坏脑图；
- `summary`：各统一状态计数；
- `diagnostics`：孤儿引用、截断数和源 schema 版本；
- `stateToken`：权威状态内容摘要。

接口返回 `ETag`；前端使用 `If-None-Match`，状态未变化时服务端返回 `304`，不会重复传输整张图。

## 前端渲染

- 根节点居中，目标/意图和可选消息证据在左，任务/执行在右；
- `layoutEdges` 先交给 G6 mindmap 布局，`relationEdges` 再以虚线有向边叠加；
- 拓扑未变化时只更新节点数据，避免定时刷新导致脑图跳动；
- 支持拖动画布、缩放、适应画布、进行中/需关注/全部筛选和节点详情；
- G6 不可用时降级为可点击的可访问卡片列表；
- 请求带序号和 group key 校验，切群或快速筛选时旧响应不会覆盖新状态。

浏览器依赖固定为 `@antv/g6@5.1.1`，构建到本地 `web/vendor/g6.bundle.js`，运行时不依赖外部 CDN。重新生成资源：

```powershell
npm ci
npm run build:web
```

Docker 镜像使用 Node 构建阶段生成该资源，再复制到 Python 运行镜像。
