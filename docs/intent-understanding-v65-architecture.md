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
| `intent_v65/action_arbiter.py` | 唯一参与/交互/执行语义决策，不重复输出状态 |
| `intent_v65/action_pipeline.py` | 调用 Arbiter、Compiler；协议拒绝时允许同一 Arbiter 一次有界重试 |
| `application/execution_state.py` | 从未完成 AgentTask 投影精确 work ID，供防重复执行合同使用 |
| `action_protocol/` | 校验身份、权限、能力、并发、精确重复执行、风险和图拓扑，不读取原始消息文本 |
| `runtime/effect_executor.py` | 事务性消费 ActionPlan，生成 ActionOutcome |
| `runtime/call_observability.py` | 保存四阶段审计、调用时延、token 和结构校验结果 |

## 4. Prompt 与缓存

### 4.1 Semantic Observer

静态指令位于 `intent_v65/prompt.py`，当前约 3.2K 字符；严格 Schema 约 8.4K 字符。稳定指令和 Schema 始终位于请求前部，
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

若 Proposal 被拒绝，系统最多把原 Observation、原 ActionDecision 和 violation 的 `code/path/message` 交还同一 Action Arbiter
重试一次。规则层不告诉模型应该改成建议、澄清或静默，也不会自行补一个动作。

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

评分统一使用 v2.9。DeepSeek 官方 95 例差异审计证明：V6.5 将首次语义错误从 V6.4 的 42 降至 27、串行恢复从 53 降至 35，
token/调用从 12,085 降至 10,583；但一次过强的主动参与 Prompt 使 Precision 降至 61.3%，该 Prompt 未进入最终提交。
最终 turn-taking 边界在 8 个集中失败例上达到 Precision 88.9%、必需机会 Recall 72.7%、8/8 有效且 0 未恢复。

2026-08-25 的泛化改造先建立了最终 V6.5 的 95 例基线：95/95 有效、均分 78.0、Precision 78.05%、必需机会 30/68、0 未恢复；
随后在 22 个高风险案例上进行了三轮真实 DeepSeek 迭代。R3 共同有效 20 例相对 V6.5 原始基线从 55.3 提升到 69.5，Precision
从 40% 提升到 80%，必需机会从 6/22 提升到 13/22，非预期介入从 9 降到 4，且 0 非预期派发。ActionDecision 错误从基线
17 次降到 R3 的 0 次。

R3 最后一例因 DeepSeek 官方余额不足失败，另有一例 Observer 结构未恢复；因此尚未完成改造后的 95 例发布复验。V6.4 标签仍是事故
回退点，本轮只作为候选分支保存。完整运行、配对口径、成本和剩余负向差异见
[V6.5 泛化性确认与改造报告](../reports/20260825_v65_generalization_iteration_deepseek_official.md)。
