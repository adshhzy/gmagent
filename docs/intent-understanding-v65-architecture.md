# GM Agent 意图理解 V6.5 架构

## 1. 版本与回退

V6.5 是当前生产主线。V6.4 已在 GitHub 固定为：

- 分支：`codex/v64-active-collaboration-r2-20260824`
- 标签：`baseline/v6.4-20260824`
- 提交：`d482b52581f1ad85d939072b29c69986c426a1d5`

V6.5 活跃代码位于 `gmagent/intent_v65/`。退役的 V6.4 动作复核、Execution Directive Review 和旧 Revision
实现统一放在 `gmagent/legacy/intent_v64/`，生产代码不导入它；`gmagent/intent_v6/` 仅保留迁移期 import namespace。

## 2. 设计目标

V6.5 解决 V6.4 的三个核心问题：

1. Observation 同时携带语义事实、参与判断和动作 Proposal，事实层与决策层边界不清。
2. `execution_commitment -> execution_directive -> directive review -> Action Arbiter` 存在重复语义权威。
3. Arbiter 后的 veto review 以及 violation-to-action 规则表会再次改变 LLM 决策，导致主动介入策略分散。

新主线遵循四个独立对象：

```mermaid
flowchart LR
    IM[IM 消息/微批] --> R[成本路由与上下文检索]
    R --> O[Semantic Observer]
    O --> SO[SemanticObservation]
    SO --> A[Action Arbiter]
    A --> AD[ActionDecision]
    AD --> C[Finite Action Compiler]
    SO --> C
    C --> AP[ActionPlan]
    AP --> E[Atomic Effect Executor]
    E --> AO[ActionOutcome]
```

- `SemanticObservation`：只记录 MessageAct、TaskDelta、ContextLink 和证据。
- `ActionDecision`：唯一的动作语义权威，统一给出参与必要性、每个 Delta 的 readiness、交互和执行提案；它不重复决定工作状态。
- `ActionPlan`：有限系统不变量校验后的不可变授权计划。
- `ActionOutcome`：实际写入的状态、AgentTask 和群消息效果，不再伪装成第二次语义判断。

## 3. 主链模块

| 模块 | 单一职责 |
|---|---|
| `intent_shared/prefilter.py` | 删除协议噪声和无需语义理解的消息，不判断复杂自然语言意图 |
| `intent_shared/cost_router.py` | 选择 drop、确定性能力或 LLM 语义观察成本档位 |
| `intent_shared/work_ranking.py` | 只做召回排序，输出 exact-id/title、reply/thread lineage、lexical overlap 原因 |
| `intent_shared/work_retrieval.py` | 为微批逐消息公平选择工作上下文，不建立语义链接 |
| `intent_shared/directory_projection.py` | 精确提及永不淘汰，Agent 和人类使用独立预算 |
| `intent_v65/pipeline.py` | 编排事实观察，不产生动作 |
| `intent_v65/parser.py` | JSON、Schema、消息覆盖顺序和证据边界校验 |
| `intent_v65/semantic_schema_scope.py` | 只把当前运行时真实存在的 work ID 暴露给 Provider Schema，禁止模型引用不存在的工作 |
| `intent_v65/semantic_identity_schema.py` | 从详细工作和只含身份的活跃工作索引统一生成动态 ID 枚举，不从索引臆造任务事实 |
| `intent_v65/semantic_operation_schema.py` | 约束一个 Delta 的排他标量只能有一个当前值；不解释自然语言、不选择字段值 |
| `intent_v65/action_arbiter.py` | 唯一参与/交互/执行语义决策，不重复输出状态 |
| `intent_v65/action_schema_scope.py` | 按真实 Agent、工作 Delta、用户图和可信请求事实裁剪本轮可表达的有限动作空间 |
| `intent_v65/collaboration_context.py` | 把已链接工作、权限、覆盖和当前排他变更投影为事实，不输出动作建议 |
| `intent_v65/protected_change_policy.py` | 只根据 Observer 的 typed event/operation 区分进度 ETA 与期限、优先级、责任人变更 |
| `intent_v65/action_conflict_schema.py` | 无权限的排他事实变更只能进入澄清/协调动作空间；不比较自然语言字面值 |
| `intent_v65/action_start_consistency.py` | 校验“ready + 明确启动 + 无人覆盖”不能同时输出完全静默；只驳回矛盾并重试，不选择替代动作 |
| `intent_v65/action_pipeline.py` | 调用 Arbiter、Compiler；协议拒绝时允许同一 Arbiter 一次有界重试 |
| `intent_v65/action_revision_*.py` | 根据结构化 violation 缩小一次重试的副作用上限，例如执行降为建议或请求授权；保留 Agent/work 选择权在 LLM |
| `application/execution_state.py` | 从未完成 AgentTask 投影精确 work ID，供防重复执行合同使用 |
| `action_protocol/` | 校验身份、权限、能力、并发、精确重复执行、风险和图拓扑，不读取原始消息文本 |
| `runtime/effect_executor.py` | 事务性消费 ActionPlan，生成 ActionOutcome |
| `runtime/semantic_diagnostics.py` | 对首次无效和最终未恢复的 Observation 保存深度、条数和字符串长度有界的诊断证据 |
| `runtime/call_observability.py` | 保存四阶段审计、调用时延、token 和结构校验结果 |

## 4. Prompt 与缓存

### 4.1 Semantic Observer

静态指令位于 `intent_v65/prompt.py`，当前约 5.6K 字符；基础严格 Schema 约 9.0K 字符。稳定指令和 Schema 始终位于请求前部，
变化的群消息、召回工作和成员目录放在后部，便于 DeepSeek 等 Provider 的前缀缓存复用。

Observer 明确禁止输出 participation、state、interaction 或 execution。它只回答：

- 当前话语是什么行为、服务跨度多长；
- 是否出现可持久跟踪的工作及哪些事实发生变化；
- 用户表达的是交接、本人承接、批准、普通请求还是撤销；
- 是否存在明确启动、继续、不等待、真实日历变更、仅期限或仅批准证据。

角色事实不再压入一个 `owner`：

- `accountable_owner`：最终负责；
- `execution_owner`：实际执行责任；
- `participants`：协作者；
- `reviewers` / `approvers`：审核和批准；
- `delivery_recipients`：交付接收方。

### 4.2 Action Arbiter

静态指令位于 `intent_v65/action_arbiter_prompt_v65.py`。动态输入只包含当前消息、相关历史、SemanticObservation、相关工作、
受信成员目录、权限事实、最近有效介入和未完成协作义务。

Arbiter 按顺序判断：

1. 每个工作 Delta 的 readiness 与阻断缺项；
2. 是否静默、直接回答、澄清、请求授权、协调提醒、Agent 建议或执行图预览；
3. 是否满足明确开始请求、权限、能力和风险条件，从而调用/派发/拆解/提交图。

`record_candidate/form_task/update/block/resolve/cancel/complete` 不再由 LLM 重复输出。Compiler 只依据已经确认的
`TaskDelta.operation + formation_signal` 做一次确定性状态投影；readiness 是动作诊断，不是第二个状态权威。这个投影不读取原始自然语言，也不改写
Arbiter 的参与、交互或执行判断。

新增交互：

- `request_authorization`：用户明确要求执行但无权时，说明缺少的权限和确认方式，不产生 AgentTask；
- `propose_execution_plan`：多 Agent 图接近完成但尚未最终交接时只做无副作用预览。

## 5. 后处理边界

V6.5 不允许后处理通过自然语言关键词或 violation-to-action 映射改写 LLM 决策。有限协议只能：

- 接受原 Proposal；
- 以结构化 violation 拒绝；
- 对需要人工权限的效果标记 `NEEDS_APPROVAL`；
- 在消息已撤回、版本过期、并发序列不符时拒绝提交。

Observer 的语义字段也不再由跨字段规则互相强绑：`agent_handoff`、`user_execution_plan`、本人承接和角色事实分别保存。
简单单 Agent 交接不必伪造一张用户图，用户描述图也不等于已经要求启动；它们由 Action Arbiter 在完整上下文中一次解释。
同一 work 可能有多个合法阶段，V6.5 不使用文本相似度或“曾经介入过”做粗粒度语义驳回。Arbiter 根据最近介入判断是否重复；此外，
系统把未完成 AgentTask 的稳定 work ID 投影为 `active_execution_work_refs`，只对同一精确 lineage 的第二次持久派发给出
`DUPLICATE_ACTIVE_EXECUTION`。状态更新仍正常写入并刷新既有执行信封。

若 Proposal 被拒绝或违反跨字段一致性，系统最多进行两次有界结构修复；每次都把原 Observation 和验证错误交还同一 Action Arbiter，
不会由规则层拼装替代结果。重试 Schema 会删除已经被协议拒绝的同类副作用，并在少数安全边界上收紧上限：直接请求但缺权时只能解释并请求授权；
自主推断出的单 Agent 派发缺权时只能保留原 Agent 目标并降为一次建议；完整用户图缺权时只能原样预览或请求授权。规则层不生成群消息、
不更换 Agent、不推断 work，也不把 LLM 的静默直接改成某个动作。

另外存在三类窄的一致性合同，它们都只消费结构化事实并要求同一个 Arbiter 重试：新报告的 `block` 没有 resolver 时，动作空间限于一次
协调/风险提醒；`ready + explicit_start_request + 无 owner/既有执行` 时，完全无动作的跨字段组合无效；Observer 已明确输出排他事实变更、
当前发送者又没有决策权或该 work 的责任权时，不能静默覆盖持久状态。它们解决的是不可能/不安全的输出组合，不用关键词理解原始自然语言。

责任权由可信群成员目录与持久 work 共同确定，`accountable_owner`、`owner`、`execution_owner` 和创建者均可构成该 work 的精确责任关系。
因此执行人报告自己的 ETA 不会因为字面时间不同而被误判成越权冲突；只有 Observer 明确输出 `deadline_change` / `priority_change` / `assign`
等 typed change event 时才进入排他变更合同。

## 6. 多消息与多群并发

同一群仍按版本和序列有序提交，多个群可由不同 Worker 并行处理。等待窗口内的消息可以组成微批：

- Provider 一次返回多个 `SemanticObservation`；
- 每条消息有独立 `message_id`、证据边界和恢复状态；
- 后一条只可引用同批更早消息；
- 每条消息按顺序独立执行 Action Arbiter 和 ActionPlan；
- 任一消息的结构失败先逐消息恢复，不让整批有效结果丢失。

## 7. API 与 Web 审计

分析响应和 `snapshot.llmCalls[]` 同时暴露：

- `semantic_observation`
- `action_decision`
- `validated_plan`
- `effective_outcome`

`llm_proposal` 是 `action_decision.proposals` 的兼容快捷视图；`intent_result` 和 `v6_observation` 仅供旧 UI/评分读取。
多群页面和独立群聊模拟器的 LLM 详情均提供“V6.5 四阶段审计”，可检查角色事实、readiness、动作提案、协议 violation 与实际副作用。

## 8. 发布检查

发布前至少确认：

1. Provider Schema 自校验通过，Observer Schema 中不存在动作字段；
2. 活跃包不导入 `legacy.intent_v64` 或 `legacy.intent_v5`；
3. 单元/架构/异步批处理测试通过；
4. DeepSeek 官方代表集和全量黄金集报告均已保存；
5. 主动协作 Precision、Recall、F1、非预期介入、关键任务识别、结构成功率和 P50/P95 均与 V6.4 基线比较；
6. V6.5 提交和 tag 推送到 GitHub。

## 9. 阶段测评结论

历史报告评分统一使用 v2.9；2026-08-25 起使用 v2.10。v2.10 在机会覆盖中同时读取动作所引用 work 的结构化交付物、约束和验收字段，
避免一条简洁 Agent 建议因没有在群消息里机械复述全部需求而被误判；动作窗口、动作类型和目标 Agent 仍必须逐项匹配。

DeepSeek 官方 95 例差异审计证明：V6.5 将首次语义错误从 V6.4 的 42 降至 27、串行恢复从 53 降至 35，
token/调用从 12,085 降至 10,583；但一次过强的主动参与 Prompt 使 Precision 降至 61.3%，该 Prompt 未进入最终提交。
最终 turn-taking 边界在 8 个集中失败例上达到 Precision 88.9%、必需机会 Recall 72.7%、8/8 有效且 0 未恢复。

2026-08-25 的泛化改造先建立 V6.5 初始 95 例基线：95/95 有效、均分 78.3、Precision 75.61%、必需机会 32/67、
10 次非预期介入。随后通过动态 Provider Schema、角色/工作身份约束、排他变更权限合同、活跃执行去重、统一 Delta 投影、
按 Delta 的启动一致性以及 Action Arbiter 语义校准完成主线收敛；有限层不根据自然语言替 LLM 选择动作。

最终 R33 使用 DeepSeek 官方 `deepseek-v4-flash`、关闭思考、禁止 Mock/fallback 完成 95 例：94/95 有效，有效均分 87.7，
通过率 56.38%，必需协作机会 62/65（95.38%），有益机会 3/7，介入 Precision 95.24%，非预期介入 3 次，
0 非预期 Agent 派发。结构化首轮/有界有效率为 98.47%/99.14%，唯一未恢复是复杂三工作流案例中模型输出了
`link_type=task` 但 `link_id=null`；系统正确拒绝了该无效引用，没有放宽身份合同或静默写入错误状态。

R33 相对 V6.4 R17 的同例平均分提升 4.93 分；相对 V6.5 初始基线均分提升 9.4 分、必需机会命中从 32 提升到 62、
非预期介入从 10 降到 3。相对 R31，均分提升 0.2、通过率提升 2.12 个百分点、必需召回提升 4.61 个百分点，
代价是 Precision 从 98.33% 降至 95.24%，P50/P95 从 6,736/11,325 ms 增至 8,541/13,080 ms。
完整运行、配对差异、成本和剩余边界见
[V6.5 R2 全量评测报告](../reports/20260825_v65_generalization_r2_deepseek_official.md)。
