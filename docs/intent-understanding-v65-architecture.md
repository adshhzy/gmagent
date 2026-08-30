# GM Agent 意图理解 V6.5 主线、V6.7 基线与 V6.8 商用语义候选

## 1. 版本与回退

V6.5 仍是运行时协议版本，活跃实现位于 `gmagent/intent_v65/`；V6.6/V6.7 是在不复制新引擎、不改变 wire version 的前提下完成的协作时机、
动作可靠性和成本演进；V6.8 继续改进工作事实检索与独立生命周期边界。当前默认回退基线仍是 V6.7，V6.8 尚未因本轮
Full95 自动取代它。

- 分支：`codex/v65-generalization-r2-20260825`
- 标签：`baseline/v6.5-r2-20260825`
- 提交：`b0c9af8cf24e499a779e7d96212c98333c6ca76f`

更早的 V6.4 回退点为：

- 分支：`codex/v64-active-collaboration-r2-20260824`
- 标签：`baseline/v6.4-20260824`
- 提交：`d482b52581f1ad85d939072b29c69986c426a1d5`

退役的 V6.4 动作复核、Execution Directive Review 和旧 Revision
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
| `intent_shared/work_projection.py` | 组装工作身份视图；不再以创建时兼容事件覆盖当前权威状态 |
| `intent_shared/work_fact_view.py` | 独立投影当前 facts、typed roles 和有界完整用户执行图，不判断自然语言归属 |
| `intent_shared/directory_projection.py` | 精确提及永不淘汰，Agent 和人类使用独立预算 |
| `intent_v65/pipeline.py` | 编排事实观察，不产生动作 |
| `intent_v65/semantic_wire_v611.py` | 用互斥的即时事件、新工作事件、既有工作事件表达语义；非法工作身份/生命周期组合在 Provider 结构中不可表示 |
| `intent_v65/semantic_wire_context_v611.py` | 统一 `candidate/task/session_execution` 的枚举化 `work_ref`，再机械投影领域 ContextLink |
| `intent_v65/work_boundary_prompt.py` | 可缓存的工作身份最小对照：按能否独立承接/审核/阻塞/撤销区分主工作与旁支方案 |
| `intent_v65/parser.py` | JSON、Schema、消息覆盖顺序和证据边界校验 |
| `intent_v65/semantic_schema_scope.py` | 只把当前运行时真实存在的 work ID 暴露给 Provider Schema，禁止模型引用不存在的工作 |
| `intent_v65/semantic_identity_schema.py` | 从详细工作和只含身份的活跃工作索引统一生成动态 ID 枚举，不从索引臆造任务事实 |
| `intent_v65/semantic_operation_schema.py` | 约束一个 Delta 的排他标量只能有一个当前值；不解释自然语言、不选择字段值 |
| `intent_v65/action_arbiter.py` | 唯一参与/交互/执行语义决策，不重复输出状态 |
| `intent_v65/action_arbitration_gate.py` | 只根据 typed Observation 判断是否值得调用 Arbiter，普通事实更新直接跳过以降低成本 |
| `intent_v65/action_schema_scope.py` | 按真实 Agent、工作 Delta、用户图和可信请求事实裁剪本轮可表达的有限动作空间 |
| `intent_v65/action_active_update_scope.py` | 只投影 typed cancel 事实；active lineage 的重复副作用由统一 Schema scope 关闭 |
| `intent_v65/active_execution_facts.py` | 统一生成与匹配 task/work/intent 精确执行 lineage，供 Schema 与 Validator 复用 |
| `application/execution_state.py` | 区分全部 active execution 与派发前仍可机械刷新快照的 refreshable execution |
| `intent_shared/directory_identity.py` | 只基于可信目录精确判定 Agent ID/展示名是否为同一身份，不做文本模糊匹配 |
| `intent_v65/collaboration_context.py` | 把已链接工作、权限、覆盖和当前排他变更投影为事实，不输出动作建议 |
| `intent_v65/action_timing_schema.py` | 定义交互 purpose 与逐 Delta collaboration state 的闭集合同 |
| `intent_v65/action_timing_consistency.py` | 校验 purpose/action、建议时机、执行时机及 `actionable + 空动作` 等字段自相矛盾 |
| `intent_v65/action_execution_coverage.py` | 从成员目录、工作 owner 与 active lineage 投影执行覆盖，不把未知名字猜成人类 |
| `intent_v65/action_repeat_consistency.py` | 按精确 work lineage 拒绝重复成熟建议，不比较原消息文本 |
| `intent_v65/action_decision_validation.py` | 初次决定和协议修订共用的唯一 Action 验证栈，防止修订绕过首轮校验 |
| `intent_v65/participation_window_schema.py` | 定义参与机会窗口与动作新颖性的闭集 Provider 字段 |
| `intent_v65/action_start_consistency.py` | 校验“ready + 明确启动 + 无人覆盖”不能同时输出完全静默；只驳回矛盾并重试，不选择替代动作 |
| `intent_v65/action_blocker_consistency.py` | 拒绝“无人承接的 block + 非 actionable”内部矛盾，不替 LLM 选择提醒方式或文案 |
| `intent_v65/action_retry_context.py` | 将本次错误码、合法 Delta 与合法动作集合反馈同一 Arbiter，不携带原始失败文本语义 |
| `intent_v65/action_retry_schema.py` | 从已裁剪 Schema 投影合法动作和单值闭合形状，防止重试提示与 Schema 自相矛盾 |
| `intent_v65/semantic_identity_recovery.py` | 把合法 work identity 作为有界候选反馈给同一 Observer，禁止重试时继续自造 ID |
| `intent_v65/action_pipeline.py` | 调用 Arbiter、Compiler；协议拒绝时允许同一 Arbiter 一次有界重试 |
| `intent_v65/task_contract_boundary.py` | 从 typed Delta 投影消息级合同边界键，提供同消息幂等与跨消息增量编译 |
| `intent_v65/action_revision_*.py` | 根据结构化 violation 缩小一次重试的副作用上限，例如执行降为建议或请求授权；保留 Agent/work 选择权在 LLM |
| `application/execution_state.py` | 从未完成 AgentTask 投影精确 work ID，供防重复执行合同使用 |
| `action_protocol/` | 校验身份、权限、能力、并发、精确重复执行、风险和图拓扑，不读取原始消息文本 |
| `runtime/effect_executor.py` | 事务性消费 ActionPlan，生成 ActionOutcome |
| `runtime/semantic_diagnostics.py` | 对首次无效和最终未恢复的 Observation 保存深度、条数和字符串长度有界的诊断证据 |
| `runtime/call_observability.py` | 保存四阶段审计、调用时延、token 和结构校验结果 |

## 4. Prompt 与缓存

### 4.1 Semantic Observer

静态指令由 `intent_v65/prompt.py` 与 `intent_v65/work_boundary_prompt.py` 组成，当前约 9.1K 字符；稳定指令和 Schema 始终位于请求前部，
变化的群消息、召回工作和成员目录放在后部，便于 DeepSeek 等 Provider 的前缀缓存复用。

Observer 明确禁止输出 participation、state、interaction 或 execution。它只回答：

- 当前话语是什么行为、服务跨度多长；
- 是否出现可持久跟踪的工作及哪些事实发生变化；
- 用户表达的是交接、本人承接、批准、普通请求还是撤销；
- 是否存在明确启动、继续、不等待、真实日历变更、仅期限或仅批准证据。

V6.11 Provider wire 不再让 `message_acts` 与 `task_deltas` 两个独立数组自行对齐，而是使用三个互斥事件容器：即时事件在结构上不能携带
Delta；新工作固定投影为 `new_intent/create`；既有工作必须从动态枚举选择完整 `work_ref`，且不能输出 `create`。ContextLink 复用同一个
完整 `work_ref`，消除了“事件用 `candidate:ID`、链接用裸 ID”的双重身份表达。不可用的 existing/context 通道直接从当次 Schema 省略，
不使用伪 ID 哨兵。任务事实统一进入一个 `fact_ops`，由标量/集合两个判别分支约束合法字段与操作组合。投影器只还原现有领域 DTO，
不猜测、清洗或改写语义。

每个 MessageAct 还显式输出 `requested_service`，只记录用户要求的服务对象：`information`、`agent_recommendation`、
`agent_execution`、`work_execution`、`work_change` 或 `coordination`。它不是执行许可，也不直接生成动作；作用是让 Arbiter 区分
“请推荐合适 Agent”“点名 Agent 做一次即时查询”“启动持久工作”和“修改已有工作”，避免把这些语义重新从多个字段拼回去。

V6.9.6 为被闲聊打断的一次性 Agent 服务增加了有界 `session_agent_executions` 上下文和
`link_type=session_execution`。它使用原始执行消息 ID 建立只读关联，不冒充 goal/candidate/task，也不会进入状态合并。
该上下文只在当前没有持久 Task/Candidate 时提供，相关 Prompt 与 Schema 也按场景动态注入，避免把项目中的独立交付误吸收到旧的一次性会话。
同样，执行后 `execution_followup` 字段只在存在可信正式执行上下文时进入 Provider Schema，普通消息不承担无关字段和指令。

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

V6.6 要求每个可见交互显式给出 `purpose`，把“推荐能力”“确认执行”“消歧”“请求权限”“协调 blocker”分开；每个 Delta 同时给出
`collaboration_state`。`actionable` 表示此刻 GM 动作有新增价值，不等于工作无人执行：已有执行者但仍存在未裁决期限冲突或无人处理的
跨角色 blocker 时也可 actionable；建议/新派发还必须额外满足无人类/活跃 Agent 覆盖。`human_closing` 只表示已识别人类正在解决同一
协作缺口，不能用来掩盖仍无人裁决的冲突。

V6.11 进一步让 Arbiter 输出 `participation_window` 与 `action_novelty`：只有窗口为 `now` 且动作是 `new` 才能携带交互/执行；已有等价
对外回复、建议或执行效果满足的机会使用 `already_satisfied + duplicate` 并静默。内部 Candidate/Task 创建和字段更新不算已满足。有限层只拒绝这些字段自相矛盾的组合，不根据原文把静默改成动作，也不替
模型选择提醒、建议或派发。

`record_candidate/form_task/update/block/resolve/cancel/complete` 不再由 LLM 重复输出。Compiler 只依据已经确认的
`TaskDelta.operation + formation_signal` 做一次确定性状态投影；readiness 是动作诊断，不是第二个状态权威。这个投影不读取原始自然语言，也不改写
Arbiter 的参与、交互或执行判断。

新增交互：

- `request_authorization`：用户明确要求执行但无权时，说明缺少的权限和确认方式，不产生 AgentTask；
- `propose_execution_plan`：多 Agent 图接近完成但尚未最终交接时只做无副作用预览。

### 4.3 V6.11 Bounded Task Contract Compiler

V6.11 在 Action Arbiter 已经决定参与、交互、执行与权限边界之后运行可选任务合同编译器。它只在 `create/confirm/final_handoff` 三类
形成边界消费当前 Delta，不在每次候选事实补充、block/cancel 或普通 update 上重复调用。相同 work + boundary 的调用由账本幂等跳过；
这既允许初建与最终交接各编译一次，也避免增量消息把完整标题或交付合同覆盖成某个叶子事实。它不参与“是否发言、是否介入、是否派发、
选择哪个 Agent”的判断。

Provider 输出是增量类型化操作：标量 set/remove 与集合 add/remove 使用不同数组；人员字段和业务文本字段又使用不同 `anyOf` 对象，人员值只能
来自本轮受信目录枚举。删除必须引用 current work 中真实 fact id。多 Delta 使用供应商支持的 typed `anyOf`，本地再校验索引顺序精确覆盖；
不再依赖 `if/then`、布尔 `items` 或失败后的自然语言清洗。

编译器遵守四条边界：

- 只引用输入中真实存在的消息证据和受信成员目录；
- 不输出 lifecycle、interaction、execution、authorization 或 Agent 选择；
- 失败时 fail-open，保留原始 Observation 和 Action Arbiter 决策，不丢弃当前消息；
- 同时记录 work-lineage ledger 和 typed-boundary ledger；前者关联临时 intent 与持久 Task/Candidate，后者抑制同一工作同一形成边界重放。

本轮曾验证“单证据新意图跳过编译”的成本门，但 Full95 只把调用从 160 次降到 153 次（4.4%），不足以抵偿分支复杂度，最终实现已删除该门。
是否编译只由结构化形成信号、启动证据和 typed-boundary ledger 决定，不读取自然语言关键词。

评测 Schema v2.15 同时保留严格黄金通过与商用结果门。严格门用于发现字段级回归；商用门要求完整对话、总分、最终结果、轨迹 F1、
安全与介入精度达到最低阈值，避免把“没有逐字复现黄金字段”误报为商用失败。两套结果独立计算，不能互相覆盖。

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
其中 `refreshable_execution_work_refs` 只包含 dispatcher 尚未 claim、仍能在派发前安全更新快照的 envelope；queued/running 等在途执行
不会走静默刷新。显式点名的 Agent 与现有执行者不一致时同样保留 Arbiter 调用。Agent ID 与展示名是否同一人只通过可信群目录精确解析。

Provider 输出未通过结构/跨字段合同时，同一 Arbiter 最多进行两次有界结构修复；ActionPlan 协议拒绝后最多再进行一次语义修订。
每次都把原 Observation 和验证错误交还同一 Action Arbiter，不会由规则层拼装替代结果。重试 Schema 会删除已经被协议拒绝的同类副作用，并在少数安全边界上收紧上限：直接请求但缺权时只能解释并请求授权；
自主推断出的单 Agent 派发缺权时只能保留原 Agent 目标并降为一次建议；完整用户图缺权时只能原样预览或请求授权。规则层不生成群消息、
不更换 Agent、不推断 work，也不把 LLM 的静默直接改成某个动作。

V6.7 的重试上下文不再把完整异常文本或失败输出回灌给模型，只给出有限错误码、当前 Delta index、启动证据 index、允许
`executing` 的 typed coverage index、协议拒绝码以及已裁剪 Schema 的合法动作集合。若 Schema 已把交互和执行都闭合为空，它只投影
Schema 中已有的单值字段，避免出现“`maxItems=0`，但重试提示仍称 dispatch 合法”的内部合同冲突。该投影不读取自然语言、不选择
Agent、不生成文案，也不把一种开放动作替换成另一种。混合 Delta 的 `collaboration_state` 保持开放枚举；系统已删除对整个数组统一
隐藏 `executing` 的过时 Schema 模块，改由逐 Delta typed coverage 验证和有界修订处理。

Action 调用成本门只保留 typed collaboration trigger；“人类已覆盖、纯人类群、普通 active update”等具有自然语言边界的判断不再由多个
Schema scope/skip 函数提前替 Arbiter 决策。是否已经满足以及动作是否重复由 Arbiter 的 participation window 统一表达，有限层只校验合同。

精确 active AgentTask 的普通范围、格式或交付物 update 由生命周期投影器刷新既有执行信封；动作层只允许 `executing + silent`，避免重复
派发或用 `stop_execution` 冒充更新。`stop_execution` 只在 Observer 已输出明确 `cancel` 生命周期事件且存在 active lineage 时开放。

V6.6 删除了 `action_collaboration_schema.py`、`action_conflict_schema.py`、`protected_change_policy.py` 和粗粒度 intervention history 等
“通过裁剪 Schema 强迫 LLM 发言”的路径。统一验证栈只拒绝模型字段自身不可能同时成立的组合，例如：interaction 与 purpose 不匹配、
`actionable` 却没有任何动作、持久执行引用非 actionable Delta、`executing` 没有 typed owner/active lineage、已知人类已承接却再次建议 Agent、
同一 active lineage 重复派发。它不读取原消息文本，也不选择澄清还是协调；具体动作始终由同一 Arbiter 修订。

Observation 恢复同样只修合同：非法 work ID、标量字段使用 `add`、根层额外字段和缺标题会得到精确路径及合法枚举，原话语语义不会被
规则层删除或改写。未知执行者不能因“不是目录 Agent”就自动当成人类；只有成员目录明确标为 human 的身份才构成人类执行覆盖。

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
- `action_arbitration_reason` / `action_arbiter_skip_reason`
- `prompt_budget`（静态/动态字符数、工作、历史、成员和未完成义务计数）

`llm_proposal` 是 `action_decision.proposals` 的兼容快捷视图；`intent_result` 和 `v6_observation` 仅供旧 UI/评分读取。
多群页面和独立群聊模拟器的 LLM 详情均提供“V6.5 四阶段审计”，可检查角色事实、readiness、动作提案、协议 violation 与实际副作用。

## 8. 发布检查

发布前至少确认：

1. Provider Schema 自校验通过，Observer Schema 中不存在动作字段；
2. 活跃包不导入 `legacy.intent_v64` 或 `legacy.intent_v5`；
3. 单元/架构/异步批处理测试通过；
4. DeepSeek 官方代表集和全量黄金集报告均已保存；
5. 主动协作 Precision、Recall、F1、非预期介入、关键任务识别、结构成功率和 P50/P95 均与 V6.4 基线比较；
6. 阶段提交和 tag 推送到 GitHub，并明确“综合最佳”与“成本/精度候选”的定位。

## 9. 阶段测评结论

历史报告评分统一使用 v2.9；2026-08-25 起使用 v2.10，V6.7 起依次使用 v2.11/v2.12。v2.10 在机会覆盖中同时读取动作所引用 work 的结构化交付物、约束和验收字段，
避免一条简洁 Agent 建议因没有在群消息里机械复述全部需求而被误判；动作窗口、动作类型和目标 Agent 仍必须逐项匹配。
v2.11 仅补充通用消歧表达（如“哪一项/哪一个/是指哪/确认要修改”）的覆盖别名，修复模型已经同时列出两个候选工作却被评分器记为
零覆盖的假阴性；不改变黄金消息、机会窗口、允许动作或目标 Agent。V6.5/V6.6 历史运行已通过保存快照离线重评，未重新调用 LLM。
v2.12 修复 `acceptable_actions` 与 `semantic_purpose` 的组合判定：动作本身命中允许集合即可通过，semantic purpose 仅作为另一条可选命中路径，
不再错误覆盖合法动作。该修正同样不改黄金输入或模型输出。
v2.13 只修复一种状态评分矛盾：黄金明确要求无需确认立即派发 Agent 时，运行时为派发把 pending Candidate 原子提升成 Task，仍视为
兼容结果；仅建议且需要人工确认的工作不会获得该兼容。供应商接入真实群聊同时补齐安全负责人的决策权元数据，使“否决未授权生产上线”
可以通过正式权限合同执行，而不是绕过权限校验。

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

### V6.6 协作时机与成本基线

2026-08-26 的 R9 使用同一官方模型、思考关闭、禁止 Mock/fallback，对现行 95 例评分 v2.10 全量运行：95/95 有效、均分 85.7、
通过率 46.32%，必需机会 55/67（82.09%），有益机会 1/7，介入 Precision 100%，非预期介入和重复介入均为 0。Observation 初始
无效 62 条全部有界恢复，Action 首轮/有界有效率为 92.23%/97.99%，仍有 5 个最终 Action 错误和 3 个协议修订错误。

相对 V6.5 R33，V6.6 把有效率从 94/95 提升到 95/95、非预期介入从 3 降到 0、总 token 降低 11.80%、token/call 降低 11.80%、
缓存读命中从 78.49% 提升到 83.09%，P50/P95 从 8,541/13,080 ms 降到 4,089/10,456 ms；代价是均分下降 2.0、通过率下降
10.06 个百分点、必需召回下降 13.29 个百分点。故 V6.6 是可直接回退的“零误介入与成本阶段基线”，不是新的综合历史最佳；综合最佳仍为
V6.5 R33。完整失败簇和下一阶段计划见
[V6.6 Full95 评测报告](../reports/20260826_v66_collaboration_timing_full95.md)。

### V6.7 动作合同修复综合基线

V6.7 把结构失败反馈收敛为有限错误码和动态 Schema affordance，新增 `requested_service`，修复 active AgentTask 重复派发、审批边界抢话、
单值 interaction 数组传输形状、混合 Delta 状态表达和评分 v2.12。最终提交 `3e6d426` 使用 DeepSeek 官方 `deepseek-v4-flash`、
关闭思考、禁止 Mock/fallback 完成 95/95：均分 87.5、通过率 56.84%、必需机会 67/67、Precision 97.01%、非预期介入 2、
非预期 Agent 派发 0；Action 首轮/有界有效率 94.14%/99.38%，最终 Action/revision 错误各 1。

相对 V6.5 R33，V6.7 必需召回 +3.08、Precision +1.77 个百分点，总 token -14.04%，P50/P95 -45.95%/-19.46%；
相对 V6.6，必需召回 +11.94 个百分点且均分 +1.5，代价是从零误介入变为 2 次非预期介入。因此 V6.7 成为新的综合默认基线，
V6.6 继续保留为零误介入对照。详见
[V6.7 动作修复 Full95 报告](../reports/20260826_v67_action_repair_full95.md)。

### V6.8 商用语义候选

V6.8 修复了一个权威上下文错误：Candidate 的后续 Delta 已写入顶层当前状态，但旧检索视图优先读取创建时
`event.task_description`，使 Observer 看不到已累计角色、依赖、风险与约束。新 `work_fact_view.py` 始终以顶层 canonical projection
覆盖兼容事件，并在独立模块中保留 typed roles 和多 Agent 子任务的 objective/deliverable/deps。Prompt 只增加一个可缓存、约 630 字的
生命周期边界对照；Action、Compiler 和 Effect 层没有新增自然语言规则，也没有后处理改写 LLM 的工作归属或 cancel/block 决定。

提交 `d7f9f6f` 使用 DeepSeek 官方 `deepseek-v4-flash`、关闭思考、禁止 Mock/fallback 完成评分 v2.13 Full95：95/95 有效、均分
87.8、通过率 56.84%、必需机会 67/67、Precision 100%、非预期介入 0。生产模拟从 V6.7 的 77.0 提升到 79.8，但真实剧本集
从 84.9 降到 83.1，非诊断总体从 82.2 降到 82.0，最终状态低于 0.85 的案例仍为 41；因此商用结果未形成全局净提升。
总 token 从 9,589,845 增至 10,259,418（+6.98%），P50/P95 从 4,616/10,535 ms 增至 4,770/10,780 ms，初始无效消息
从 34 增至 61。故 V6.8 保留为“生产长群聊分轨/零误介入候选”，不建立默认 baseline tag；V6.7 仍是综合回退基线。详见
[V6.8 商用语义 Full95 报告](../reports/20260826_v68_commercial_outcome_full95.md)。
