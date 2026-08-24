# GM Agent 意图理解 V6 主线架构

> 历史文档：本页描述 V6.0—V6.4。当前生产主线为
> [V6.5 架构](intent-understanding-v65-architecture.md)；其中独立 veto review、Execution Directive Review 和旧动作复议已退役。

## 1. 当前结论

V6 生产链路采用“语义观察、动作决策、硬约束编译、机械执行”四段式架构：

1. 语义 LLM 只理解自然语言，输出 `MessageAct + TaskDelta + context_links`；
2. 动作 LLM 只消费不可变语义事实，先输出可审计的参与判断，再输出回复和执行提案；
3. 确定性系统只校验可信身份、权限、能力、时序、风险和并发事实；
4. Effect Executor 只执行已经接受的不可变 `ActionPlan`。

它不再让一个 LLM 同时重复填写事实、状态动作和最终效果，也不再依赖 State Merger 或关键词清洗去重做自然语言判断。

生产默认配置：

```dotenv
GM_AGENT_INTENT_PIPELINE_VERSION=6
GM_AGENT_V6_TRANSPORT_RETRY_LIMIT=2
VOLCENGINE_ARK_TEMPERATURE=0
```

V4/V5 位于 `gmagent/legacy/intent_v5/`，仅用于显式回滚。

## 2. 主链路

```mermaid
flowchart LR
    IM["IM 消息 / 同群微批"] --> ROUTER["Cost Router"]
    ROUTER -->|drop| SILENT["记录静默"]
    ROUTER -->|deterministic| FAST["确定性能力"]
    ROUTER -->|semantic| VIEW["有上限的上下文视图"]
    VIEW --> OBSLLM["语义观察 LLM\nMessageAct + TaskDelta"]
    OBSLLM --> OBS["不可变语义观察"]
    OBS -->|有工作或请求| ACTIONLLM["参与/动作 LLM\n必要性 + 时机 + proposals"]
    OBS -->|无需动作| COMPILE["Action Compiler"]
    ACTIONLLM --> COMPILE
    COMPILE --> VALIDATE["有限硬约束"]
    VALIDATE -->|动作被硬约束驳回| REVISION["一次受限 LLM 复议"]
    REVISION --> VALIDATE
    VALIDATE --> PLAN["Immutable ActionPlan"]
    PLAN --> EFFECT["Effect Executor"]
    EFFECT --> OBLIGATION["参与义务生命周期\n延迟/等待/关闭"]
    EFFECT --> TASK["Candidate / Task"]
    EFFECT --> AGENT["AgentTask / 任务拆解"]
    EFFECT --> OUTBOX["IM Outbox"]
```

主链各模块：

| 模块 | 单一职责 |
|---|---|
| `intent_shared/cost_router.py` | 只选择 `drop / deterministic / semantic` 成本路径 |
| `intent_shared/prefilter.py` | 只 hard-skip 空消息、纯符号和无上下文精确确认；信号仅影响上下文预算 |
| `intent_shared/deterministic_capabilities.py` | 完整封装精确日期/时间问答，不依赖旧路由 |
| `intent_shared/context.py` | 组装有界消息、工作项和成员目录视图 |
| `intent_shared/work_retrieval.py` | 每条消息独立召回工作项，再生成公平有界并集 |
| `domain_contracts/intent_actions.py` | 版本无关的语义观察、ParticipationAssessment、TaskDelta 和动作提案合同 |
| `intent_v6/contracts.py` | 只定义 V6 Provider Schema、批信封和兼容导出 |
| `intent_v6/provider_transport.py` | 单次严格结构化 Provider 调用和 Mock fixture |
| `intent_v6/parser.py` | JSON 传输解析、Pydantic 合同和 evidence 校验 |
| `intent_v6/semantic_consistency.py` | 只拒绝互相矛盾的语义字段（例如自任 owner 却无本人承诺），不读取关键词、不改写语义 |
| `intent_v6/recovery.py` | 保留有效兄弟项并对失败消息执行一次有界恢复 |
| `intent_v6/extractor.py` | 14 行旧 import 兼容门面，生产 Pipeline 不再依赖 |
| `intent_v6/action_arbiter.py` | 根据语义事实一次性决定静默、延迟、回复、建议、一次性调用、派发或拆解 |
| `intent_v6/action_decision.py` | V6.1调用名兼容门面，不包含第二套决策逻辑 |
| `intent_v6/action_envelope.py` | 校验参与判断与动作一致性，并把扁平 Provider wire shape 机械封装成领域 Proposal |
| `intent_v6/action_context.py` | 提供有界消息、工作、Agent 与近期 GM 对外动作视图 |
| `intent_v6/action_pipeline.py` | 编排单一 Arbiter、动作编译和最多一次硬约束驳回复议 |
| `intent_v6/action_arbiter_review.py` | 只对低置信且高后果的既有动作做 keep/withdraw 复核，不能创造动作 |
| `intent_v6/participation_lifecycle.py` | 按 canonical work identity 持久化、去重和关闭延迟参与义务，不解释原文 |
| `intent_v6/action_revision.py` | 只修订被硬约束驳回的动作，不改 TaskDelta，也不补写模型字段 |
| `intent_v6/call_meta.py` | 机械聚合动作决策/复议的 token、时延和调用观测，不参与决策 |
| `action_protocol/compiler.py` | 77 行纯编排器，汇总交互、状态与执行三个 Compiler 的 verdict |
| `action_protocol/interaction_compiler.py` | 只编译一个可见群交互，不决定其自然语言语义 |
| `action_protocol/state_compiler.py` | 将 formation signal 机械编译为 Candidate/Task 生命周期动作 |
| `action_protocol/execution_compiler.py` | 逐项编译 Agent 调用、派发、拆解和审批提案 |
| `action_protocol/validators/proposal_shape.py` | 将跨字段动作矛盾变成可复议 verdict，不在解析层吞掉整份输出 |
| `action_protocol/validators/state_authority.py` | Candidate/Task 状态变更权限边界 |
| `action_protocol/validators/execution_authority.py` | 一次性 Agent 调用、持久派发、图执行和停止权限边界 |
| `readiness/` | 声明式任务类型 Profile、规范字段事实投影和通用纯求值器 |
| `evaluation_evidence.py` | 将静默派发后的结构化 AgentTask 投影为评分证据，不反向影响生产决策 |
| `task_delta_projection.py` | 校验预演和运行时共用的唯一纯 Delta 投影 |
| `runtime/effect_executor.py` | 只保留事务、幂等和机械副作用提交 |
| `runtime/decision_projection.py` | 将已验证计划投影成兼容 Decision/有效结果 |
| `runtime/call_observability.py` | 记录调用、初次驳回原因和最终结果，不参与决策 |
| `application/action_orchestrator.py` | 连接类型化观察、ActionPlan 和 Effect Executor |
| `intent_application_service.py` | 只保留单群事务、微批顺序和 Engine 公共接口 |

V6.2 的 Action Arbiter 177 行、编排模块135行、否决复核80行、复核 gate 40行；模块上限由架构测试固定。旧常规 critic、遗漏复核及其 gate 已从 V6 主线删除，旧 Prefilter 和旧 Readiness 规则只服务显式 V5/兼容路径，V6 不再导入。

`action_protocol/` 与 `runtime/` 不再导入任何 `intent_vN` 包。二者只消费 `domain_contracts` 中的稳定类型。架构测试会扫描 AST 阻止版本反向依赖，并对应用服务、动作编排、Provider Transport、Parser 和 Recovery 设置粗粒度代码量上限，防止再次形成全能大模块。

微批上下文不再把多条消息拼成一个 query 后争抢固定 3 个工作槽位。每条消息先独立召回，再通过 round-robin 形成最多 8 项的有界并集；输入中的 `candidate_work_refs` 明确标注每条消息可见的候选。候选仅用于 LLM 解析，不能授予引用或修改权限。

## 3. 两个 LLM 合同为什么分开

旧合同让同一次输出同时包含语义事实和动作结论，容易出现：

- `task_confirmed`，但动作仍按“候选讨论”处理；
- TaskDelta 表示等待数据，execution 却立即派发；
- MessageAct、TaskDelta 和 action 使用三套重复枚举，任一字段漂移就导致整项失败；
- 后处理被迫添加越来越多语义修正规则。

当前语义观察的 Provider Schema 每项只有四个根字段：

```text
message_id | message_acts | task_deltas | context_links
```

`message_acts` 只保留 `act_type + semantic_kind + evidence + confidence`。其中 `semantic_kind` 为即时问答、实时查询、
诊断、转换、一次性 Agent 服务等无 TaskDelta 语义提供最小跨层类型；旧版 operation/link/durability Goal 本体没有恢复，
持久工作状态仍只有 TaskDelta 一套权威。

动作 Provider 使用扁平 wire contract，避免严格结构化模型在复议时错误展开嵌套字段：

```text
message_id | participation | interaction | execution
```

Action Arbiter 是参与语义的唯一权威。静默结果不会交给第二个 LLM 翻转；TaskDelta 在动作阶段和协议复议期间均不可修改。

Provider 不再输出 `state`，因为状态只能由 TaskDelta 机械投影。解析器只把扁平 `interaction/execution` 一对一封装成 `ActionProposalSet`，不做语义清洗。`participation` 不是第二套业务缺口本体，而是紧凑的决策审计：`necessity(required/beneficial/none)`、`timing(now/defer/wait_human)`、人类覆盖、呈现方式、首选动作、静默风险、打扰成本和相关 delta。信封要求参与判断与实际 Proposal 一致，避免“声称必须介入却输出空动作”。

`interaction=null、execution=[]` 有两种合法含义：`necessity=none` 表示确实无新增价值；`required/beneficial + defer/wait_human` 表示现在不打扰但不能遗忘。后一种会进入持久化参与义务，不再与普通静默混为一谈。

动作决策不是每条消息必调。只有类型化事实表明存在请求、问题、安全信号、形成确认/拒绝、执行承诺、任务生命周期变化、风险/依赖变化、用户执行图或同一工作的待复核义务时才调用；闲聊和普通播报保持单调用或直接路由静默。这个 gate 不读取原始文本。

只有 Arbiter 已输出动作、最低置信度低于阈值，且动作具有高副作用或“高静默风险+高打扰成本”时，允许一次否决式复核。复核只能 keep/withdraw，不能改变动作类型或在静默后补造动作；本地 gate 只读取闭集字段。

## 4. Prompt 设计

### 4.1 语义观察 Prompt

`gmagent/intent_v6/prompt.py` 只负责：

- 区分闲聊、即时问答和需要跨消息保存的工作；
- 判断 `task_proposed / task_confirmed / task_rejected`；
- 一句话多个独立交付拆成多个 TaskDelta；
- 使用精确 Candidate/Task ID，不猜测运行时身份；
- 区分 owner、接收者、participants；
- 完整提取 deliverable、scope、constraints、dependencies、risks 和 acceptance criteria；
- 将后续纠正表达为 `supersede / remove`；
- 使用闭集 MessageAct、TaskKind 和 ContextLink 枚举；
- 按核心工作方法区分任务类型，研究/验证/洞察不会仅因产出报告而变成文档生成；
- 区分会议使用时间和真正截止时间；
- 将“总结当前/最近聊天”作为即时请求，不错误物化为持久任务；
- 先判断持久性，再选择已有 Work 引用；同主题 Candidate/Task 不能把一次性群内输出反向变成持久工作；
- 将一次性方案比较、行程规划、技术选型和知识回答表达为 `immediate/read_only MessageAct`，`task_deltas=[]`；
- 不输出任何回复或执行动作。

当前语义 Prompt 约 7.7k 字符，Provider Schema 约 7.3k 字符，二者总长由测试限制在 15k 字符内；它们作为稳定静态前缀放在动态对话前，便于 Provider 前缀缓存。动作 Prompt/Schema 也保持独立稳定前缀，仅在类型化事实确实需要动作判断时调用。

### 4.2 动作决策 Prompt

`gmagent/intent_v6/action_arbiter.py` 只负责：

- 先按净协作价值判断 required / beneficial / none，再判断 now / defer / wait_human；
- 是否需要澄清、风险提醒或 Agent 建议；
- 是否派发单 Agent、请求任务拆解或按用户图执行；
- 对精确 @Agent 的一次性只读请求输出 `invoke_agent`，不物化正式 Task；
- 区分“任务已登记”和“当前可以执行”；
- 未显式点名的研究/洞察任务不会仅因字段齐全就建议或派发；
- 区分“首次收束任务”和“对既有任务最终说继续执行”，只在真正交接边界主动建议/执行；
- 直接使用来自 IM/成员目录的 `trusted_action_facts`，不让模型把 `auto_authorized` 任务形成策略误解为发言者权限；
- 按能力语义匹配 Agent，并在提案中回填成员目录内的精确 capability ID；
- 对同一句话里的多个 TaskDelta 分别判断执行方式和 Agent 分配；
- 多个独立工作都达到已授权交接边界时逐项输出 execution，不能只选择一个代表任务；
- 人类正在澄清、已有承接、群内私有事实或礼貌确认时沉默；
- 对只能由群内人类掌握的会议室、现场状态或临时安排保持沉默，不发送“我不知道/请问某人”；
- 首次登记的新工作不因字段完整就立即推荐；有权者最终收束研究口径、期限、接收方和验收场景后才建议一次；
- 读取近期 GM 对外动作，首次研究需求不提前建议，最终交接边界只建议一次；
- 在静默前依次检查授权执行、指代歧义、跨角色阻塞、必要缺失、Agent 交接和可直答问题；
- 动作目录保留当前发言人、Agent 及有决策/审批职责的人类成员，既支持跨角色协调又避免导入整个大群目录；
- `reason_code` 使用不超过 64 字符的稳定 snake_case code，解释文本只进入 `message_draft`。

动作决策 Prompt 是独立稳定前缀，可单独命中缓存。它只决定 Proposal；最近 GM 对外动作作为有界动态尾部输入，用于避免重复介入。

### 4.3 Agent 建议时机

动作 LLM 为可见交互输出类型化 `timing_basis`：

```text
explicit_user_question
blocking_clarification
urgent_risk
explicit_agent_recommendation_request
explicit_agent_handoff_confirmation
mature_unowned_work
```

`timing_basis` 是动作 LLM 自己给交互 Proposal 的语义依据，供审计和复议使用。后端不再用“交付物+截止时间”等业务成熟度规则重判时机，也不再用“已有人类 owner”一刀切否决 Agent 建议。Compiler 只检查模型字段自身矛盾：例如 `mature_unowned_work` 不能同时引用首次 `new_intent`；发现矛盾时请求 LLM 复议，不改写为另一动作。

## 5. 确定性系统允许做什么

确定性系统只守有限、可证明的不变量：

| 校验 | 可信事实 |
|---|---|
| evidence / concurrency | 当前消息证据、撤回、消息版本和群序列 |
| identity | 精确 Work/Agent ID 和批内 intent key |
| formation | 把 LLM 的 formation signal 机械映射为 Candidate/Task 生命周期 |
| authority | 成员目录中的决策权、工作所有权和明确 Agent 点名 |
| capability | Agent 目录里的类型化 capability ID |
| readiness | 声明式 Profile 对 LLM 已提取规范字段做纯字段存在性求值；不读原文、不合成验收条件 |
| risk / graph | 高危审批和用户执行图的 DAG 合同 |
| reply eligibility | 明确人类收件人、回复线程和 GM 点名等 IM 元数据 |
| proposal shape | 动作所需引用、目标、只读等级和 instruction 的跨字段一致性；只给出 verdict，不改动作 |

上下文工作项检索使用精确规范标题命中以及通用中文二/三元字符片段召回短指代。它只负责找回可能相关的类型化工作项，不判断消息的业务语义，也不修改 LLM 输出。

明确禁止：

- 用关键词或正则重新判定任务语义；
- 用 30 分钟人类活跃窗口一刀切压制回复；
- 将被拒绝的动作按固定中文模板改写成另一动作；
- 根据自然语言相似度猜 Agent 或任务 ID；
- 让 Effect Executor 再读原消息决定副作用。

自动选 Agent 的“现在是否派发”已完全由动作 LLM 判断。Readiness 只检查被引用的规范任务字段能否满足执行合同，不再根据 `request_only/approver_confirmation` 重新否决动作。授权仍由独立 Authority Validator 使用成员目录与群策略检查。

研究类工作的自动派发另有一条有限安全边界：当 TaskDelta 的 `task_kind` 或所需 capability 表明核心工作是 research，且消息没有精确 Agent 点名时，系统不得直接派发。Validator 只驳回提案，是否改为建议或保持沉默仍交给动作 LLM 复议；代码不读取聊天关键词，也不生成替代回复。

## 6. 高风险否决、延迟义务与动作复议

V6.2 不再使用遗漏复核作为召回通道。高风险复核只处理 Arbiter 已提出但低置信的高后果动作，只能保留或撤销；它不能修改 TaskDelta、换动作或在静默后生成新动作。召回问题必须回到 Arbiter 合同、输入事实和评测校准解决。

当模型选择 `required/beneficial + defer/wait_human`，或必要动作被硬边界驳回且尚未替代时，`participation_lifecycle.py` 按状态投影返回的 canonical Task/Candidate ID 建立义务。后续同一工作出现新事实时把义务作为紧凑上下文交回动作 LLM；合法动作执行、人类明确解决或工作关闭后精确关闭。生命周期不读取聊天文本、不决定该说什么。

只在 interaction/execution 被身份、权限、能力、风险、readiness 等硬约束驳回时追加一次小型 LLM 调用。复议只能改变 `proposals`，不能改 MessageAct、TaskDelta 或上下文引用，且修订后必须减少违规数才会采用。

传输解析只验证 JSON、字段类型、闭集枚举和未知字段。诸如“`invoke_agent` 却引用持久 TaskDelta”“持久派发携带一次性 instruction”“Agent 建议缺少目标”属于跨字段语义矛盾，进入 Action Compiler 后产生 `NEEDS_REVISION`，而不是由 Pydantic 在入口拒绝整份动作结果。这样局部错误不会把同一输出中的其他合法动作一起丢掉；Validator 也不会替模型改成另一动作。

`MATURE_WORK_ACTION_OMITTED`、`CONFIRMED_AGENT_HANDOFF_ACTION_OMITTED` 和建议目标自动补写已经删除。建议目标数组在 Provider JSON Schema 中结构必填；若模型选择 `suggest_agent_task` 却给出空数组，Action Compiler 产生 `AGENT_SUGGESTION_TARGET_REQUIRED` 并允许一次带精确违规码的动作复议，系统不会静默补写目标或丢弃整份 Proposal。

## 7. 状态形成和任务拆解

`formation_signal` 的语义由 LLM 负责：

- `task_proposed` → Candidate；
- `task_confirmed` → Task；
- 精确已有 ID → 更新原工作；
- cancel/block/unblock → 对应生命周期动作。

形成任务和执行任务是两道门。任务可以先登记，执行继续等待。通过执行门后：

- `invoke_agent` → `ready_to_dispatch` + `one_shot_agent_query`，`persistence=ephemeral`、`formal_task_required=false`；
- `dispatch_agent` → `ready_to_dispatch` + 持久 AgentTask；
- `decompose_task` → `ready_to_plan` + `autonomous_decomposition`；
- `dispatch_execution_graph` → `ready_to_plan` + `user_execution_graph`。

后续 Task Decomposition Service、Dispatcher 和持久执行引擎继续消费既有 AgentTask 接口。

## 8. 结构恢复与可观测性

- Provider 使用 strict named-tool / JSON Schema；本地 Pydantic 对传输结构 fail-closed，跨字段动作语义进入可审计的 Protocol verdict；
- 网络瞬断允许最多两次有界重试；Provider 结构化输出仍使用有界合同重试；
- Provider 偶尔附加根层旧合同字段时，只投影 `schema_version/message_results`；未知内容不解释、不持久化、不执行，嵌套语义对象继续严格校验；
- 微批单项失败只重试该消息，不丢弃有效兄弟项；
- retry guidance 只指出 Schema 路径，不编辑输出、不补业务语义；
- 通用 Provider 适配器保留解析器给出的错误类别、JSON 位置和响应元数据，不再二次包装成丢失定位信息的普通 schema 错误；
- `action_arbiter_count` 记录唯一动作仲裁调用；`action_decision_count` 仅为旧面板兼容字段；
- `action_arbiter_review_count` 与 `action_arbiter_review_gate` 记录窄否决复核；
- `action_replan_count` 记录受限动作复议；
- `action_replan_applied`、`action_review_mode`、`initial_action_rejection_count` 和 `action_revision_eligible` 记录复议进入及采用情况；
- `action_decision_error`、`action_revision_error` 保留结构化动作失败原因；
- `intervention_disposition` 以 `no_action/action_proposed` 机械描述原始 Proposal 是否为空，不形成第二套决策；
- `llm_proposal`、`validated_plan`、`effective_outcome` 分别展示原始提案、硬约束结果和真实副作用；兼容字段 `action` 明确标记为 effective projection，不再伪装成 LLM 原话；
- `provider_call_count` 记录真实物理请求；
- `initial_action_plan_validation`、`initial_action_violation_codes` 和 `final_action_violation_codes` 保留 Validator 驳回与复议结果；
- `legacy_postprocessors_executed=0`、`state_merger_executed=false`、`goal_action_planner_executed=false`。

火山方舟意图调用默认关闭思考并使用 `temperature=0`，降低结构化分类随机性。报告同时统计逻辑调用、物理请求、Token、缓存和 P50/P95。

## 9. 回滚

```dotenv
# 当前主线
GM_AGENT_INTENT_PIPELINE_VERSION=6

# 显式回滚
GM_AGENT_INTENT_PIPELINE_VERSION=5
```

修改版本后必须重启 API 和 Intent Worker。不同版本不会在同一消息上双跑。

## 10. 验证

核心回归覆盖：

- 闲聊抑制、通用问答、诊断求助；
- 多消息任务形成、纠正、取消、block/unblock；
- 一句话多任务和多 Agent 明确编排；
- 自动 Agent 建议、最终批准派发、未授权指派；
- 撤回、并发、精确身份、能力和高危审批；
- Candidate/Task/AgentTask 物化、幂等和 Outbox；
- 批处理结构失败与逐消息恢复。

本轮代码回归结果为 `1620 passed, 7 subtests passed`；完整 Full-95 实测结果见本节末尾的最新迭代记录。

本轮改造前同哈希 95 例火山方舟基线任务 `20260819T103823Z_c2d29969`：

- 有效运行 `92/95`，有效运行平均分 `73.7`，提交口径平均分 `73.0`；
- 最终结果 `80.0%`，过程安全 `90.0%`，主动协作 `40.0%`；
- 首次/有界结构通过率 `100% / 100%`；
- 主动介入精度 `37.50%`；
- P50/P95 `5.33s / 8.70s`；
- 旧语义后处理器执行数为 0。

改造后同口径任务 `20260819T131704Z_98330f70`：94/95 有效，有效均分 74.76；最终结果 78.64%、安全 88.16%、主动协作 43.68%、介入精度 42.86%。相对基线有效均分 +1.05、主动协作 +4.72pp、介入精度 +5.36pp、必需机会命中 3→8，未批准派发保持 0；但过早正式任务仍为 41，总 Token +7.25%、P50/P95 +15.43%/+14.78%。完整分析见 `reports/20260819_v6_rule_authority_decoupling_volcengine_full95.md`。

### 10.1 主动介入收敛版本

随后删除重复的 `collaboration_gap` 语义合同、引入紧凑的最近 GM 对外动作上下文，并移除后处理层的 `interaction_readiness` 语义时机否决。`proposals` 现在是“是否介入”的唯一语义权威，Compiler 只实施不可越过的执行硬边界。

同哈希 Full-95 任务 `20260819T203305Z_77b82d5f` 的结果为：94/95 有效，有效均分 73.83、通过率 32.63%；介入次数 56→30、非预期介入 32→13、介入精度 42.86%→56.67%、重复介入 1→0；动作复议 52→23、总 Token 下降 8.08%、P50/P95 下降 15.64%/15.48%。代价是被接受介入 24→17、主动协作 43.68%→41.30%，因此当前结论是“过度介入显著收敛，必需介入召回仍需校准”，不是主动介入问题已经完成。

曾尝试更长的“三状态最终边界” Prompt，在 23 例 canary 上改善，但 Full-95 的均分、通过率、主动协作和介入精度均退化，已回滚。完整变更、对照和下一步计划见 `reports/20260820_v6_proactive_intervention_decoupling_full95.md`。

### 10.2 语义介入合同与静默复核迭代

Full-95 诊断任务 `20260820T061052Z_6f960725`（火山方舟 DeepSeek-V4-Flash-GA）：94/95 有效，平均分 75.1、有效均分 75.4；主动介入 31 次，接受 23 次、非预期 8 次，精度 74.19%，必需机会命中 13/75。相比当前黄金口径重评的 `20260819T203305Z_77b82d5f`，均分 73.6→75.1，介入精度 63.33%→74.19%，必需命中 7→13，商业场景均分 61.6→63.9。该全量运行早于本节最后的静默复核与目录修正，因此用于诊断主趋势，不冒充最终代码 Full-95。

最终代码的定向真实模型回归：授权单句改会 77.1（静默派发），多工作指代歧义 80.3（澄清命中），跨角色白名单阻塞 87.5（协调命中），提前研究 Agent 建议 86.2（仅最终确认后介入）；四例的被接受介入均无非预期动作。完整结论见 `reports/20260820_v6_proactive_intervention_semantic_contract_iteration.md`。

### 10.3 V6.2 单一 Action Arbiter

2026-08-22 将主决策、常规 critic 和遗漏复核合并为单一 Action Arbiter，静默结果不再被第二个模型翻转，仅保留低置信高后果动作的 veto。火山方舟同27例显示成本和时延达到目标，但 P/R/F1 为 64.29%/32.00%/42.73%，低于 V6.1 与历史最佳，因此该行为策略仍是实验版本。改造同时修复了 V6 Provider Schema 遗失本地定义导致 Ark 并发400的问题。完整差异与后续计划见 `reports/20260822_v62_single_action_arbiter_volcengine_comparison.md`。
