# GM Agent 意图理解 V5.2 回滚架构

> 状态：历史兼容。生产主线已经切换到 V6，详见
> [意图理解 V6 主线架构](intent-understanding-v6-architecture.md)。V5 实现已整体迁入
> `gmagent/legacy/intent_v5/`，只有显式设置 `GM_AGENT_INTENT_PIPELINE_VERSION=5`
> 时才加载。

## 1. 改造结果

V5.2 将原来的“轻量 MessageAct 调用 + Task Intent 调用 + 交叉校验 + 多轮文本修复”改为单次语义观察：
同一消息或同群微批只调用一次 LLM，同时输出逐消息 `MessageAct`、`TaskDelta`
和 `CollaborationSignal`。模型只负责语义观察，不能决定建任务、权限、Agent 分配或 GM 最终回复。

V5 回滚使用 `GM_AGENT_INTENT_PIPELINE_VERSION=5`；V4 回滚使用 `4`。

```mermaid
flowchart LR
    IN["同群有序消息 / 微批"] --> COST["Cost Router\n只决定 drop / deterministic / semantic"]
    COST -->|精确日期时间查询| FAST["确定性观察"]
    COST -->|语义消息| VIEW["Minimal Work View\n最多 3 个工作 + 6 条历史"]
    VIEW --> ONE["Unified Intent Skill\n单次 LLM 调用"]
    ONE --> CONTRACT["UnifiedObservation V5\nAct + Execution + Delta + Collaboration"]
    FAST --> CONTRACT
    CONTRACT --> ID["WorkIdentityResolver\n唯一身份权限"]
    ID --> AUTH["MutationAuthorization\n唯一共享状态写权限"]
    AUTH --> REDUCER["TaskDelta Reducer\n唯一任务事实权限"]
    REDUCER --> FORM["FormationPolicy\n唯一 Candidate→Task 权限"]
    FORM --> DECIDE["DecisionPolicy\n唯一对外动作权限"]
    DECIDE --> VERDICT["Immutable PolicyVerdict"]
    VERDICT --> EFFECT["Native Effect Executor"]
    EFFECT --> STORE["生命周期适配 + Outbox + AgentTask"]
    STORE --> STREAM["WorkStream 只读统一投影"]
```

## 2. 模块和唯一职责

| 模块 | 唯一职责 | 明确不负责 |
| --- | --- | --- |
| `legacy/intent_v5/cost_router.py` | 根据结构信号选择成本路径和上下文预算 | 判断任务是否成立、决定回复或派发 |
| `legacy/intent_v5/context.py` | 构造有硬上限的相关工作视图 | 发送完整状态、审计历史或 Agent 能力全集 |
| `legacy/intent_v5/prompt.py` | 提示模型逐消息做无策略语义观察 | 权限、状态合并、Agent 推荐、最终文案 |
| `legacy/intent_v5/contracts.py` | 定义一次返回的严格 Schema | 容忍任意字段或合并跨消息语义 |
| `legacy/intent_v5/extractor.py` | Provider 调用、结构解析和证据/引用完整性检查 | 业务语义“纠正”和跨契约重试 |
| `work_identity.py` | 将已有工作引用绑定到唯一运行时 ID | 模糊文本自动选最近任务 |
| `mutation_authorization.py` | 把观察编译成 accepted/competing/rejected 命令，并独立校验 execution commitment | 解析自然语言或改写事实 |
| `task_delta_reducer.py` | 纯函数回放任务事实与冲突 | 决定 GM 是否发言或任务是否派发 |
| `legacy/intent_v5/formation_policy.py` | Candidate 到正式 Task 的唯一裁决 | 授予共享修改权或外部副作用权 |
| `task_readiness.py` | 为通用/研究/日程任务提供唯一类型化可执行性合同 | 形成任务、授权副作用或读取原文 |
| `legacy/intent_v5/decision_policy.py` | 从类型化事实、统一 readiness、授权确认索引和目录引用编译唯一最终动作 | 读取原消息文本、修复 TaskDelta |
| `policy_verdict.py` | 冻结动作、消息、风险门和 revision | 后续二次改判 |
| `native_effect_executor.py` | 唯一副作用提交边界 | 重新进行语义判断 |
| `read_only_assistance.py` | 根据问题类型、发言者和成员能力生成确定性只读帮助 | 创建任务或执行外部副作用 |
| `legacy/intent_v5/work_stream.py` | 将 Goal/Candidate/Task 投影为统一生命周期视图 | 保存第二份可写状态 |

## 3. LLM 输入与 Prompt 设计

稳定缓存前缀按以下顺序发送：

1. 固定 system instructions；
2. 固定 strict JSON Schema / named tool；
3. 动态用户 payload。

动态 payload 只包含：本批消息、最多 3 个相关 Work item、最多 6 条相关/近期消息、精简成员目录和允许的
外部事实。不会发送完整 Candidate/Task/Goal 列表、Agent capabilities、审计历史、路由器诊断或预过滤结果。

当前固定 instructions 为 2,991 字符，JSON Schema 为 10,738 字符，两者合计 13,729 字符；旧双契约固定
前缀约 37,150 字符，静态字符量下降约 63%。`prompt_budget` 会记录固定与动态字符数，Provider usage
继续记录缓存读写量。

Prompt 的四条边界：

- 每个输入消息必须有且只有一个同序 `message_result`，禁止跨消息倒灌证据；
- 一条消息可输出多个独立工作，但同一工作只能有一个 `TaskDelta`；
- 群内普通人问大家的问题必须标为 `human_group + skip`，不能抢答；
- 明确指向群内 Agent 时用 `addressed_agent_ref` 保存目录中的精确 id/name，不再依赖 owner 或原文二次猜测；
- 不要求用户说“创建正式任务”，明确交付请求或执行承诺即可输出 `task_confirmed`，最终是否形成任务由策略编译器决定。
- `formation_signal` 只表示任务规格成熟度；`execution_commitment` 独立区分 `request_only`、提议者承接、
  审批者确认、Agent 交接和取消。批准/交接/取消没有新事实时允许 `field_ops=[]`，但仍必须精确引用工作。

## 4. 校验、失败和重试

V5 校验分三层：

1. Provider strict JSON Schema：字段、枚举、必填项和对象封闭性；
2. Pydantic 结构约束：身份形状、TaskDelta 唯一性和互斥字段；
3. 协议完整性：逐消息覆盖/顺序、当前证据、禁止引用未来消息、Work 引用必须来自 Minimal Work View。

完整批次先按消息局部解析：合法 observation 会立即保留，单条 observation 的类型或协议校验失败不会回滚同批
兄弟消息。系统只对失败消息做一次有界串行协议重试，并附带结构校验反馈；这不是第二套语义契约，也不与
首轮结果做启发式合并。瞬时网络或 Provider 故障仍由 `GM_AGENT_V5_TRANSPORT_RETRY_LIMIT` 控制，
`cross_contract_retry_count` 固定为 0。重试后仍失败的消息进入 `unresolved_message_observations`，保留诊断并
阻止该消息产生副作用。

解析器只允许集中、有限并带审计的传输规范化，例如 JSON 包裹、已知字段别名、误把闭集 `task_kind`
填入 `MessageAct.semantic_kind`、同一 `task_delta_index` 旁的冗余 `work_ref_id`，以及未知 `task_kind`
降为 `general` 并保留原值诊断。它不能新增任务、猜工作 ID、改 owner、决定任务成立或编写回复。

任务族完整性不属于 Schema：例如日程参数既可由 deadline/participants 表达，也可由 constraints 表达。
Schema 保留结构合法的观察；唯一 `task_readiness` 合同决定它能否执行。信息不足时正式 Task/候选仍可保留，
PolicyVerdict 降为建议或澄清，不能先授权再由 StateMerger 驳回，也不能让一条消息回滚整个微批。

V5.2 的 reducer 会保留已存在工作的类型化 `task_kind`，通用增量不得把研究、日程等任务降级为 `general`；
Policy Compiler 必须基于 reducer 后的最新事实重算 readiness，不能使用持久化快照中可能过期的
`is_runnable` / `missing_fields`。明确的单 Agent 或多 Agent 定向交付可形成 scoped handoff：每个子工作独立
绑定精确目录成员、交付物和父工作，不受无关约束增量或未完成父工作阻塞。

## 5. 权限分离

V5 将过去容易混淆的三种权限分开：

- `formation_authority`：当前用户能否把自己提出的明确低风险工作形成新 Task；
- `shared_mutation_authority`：能否修改已经共享的正式任务合同；
- `external_effect_authority`：能否执行高权限、破坏性或外部系统动作。

一个普通成员可以提出并形成自己的明确工作，不代表他能修改别人的任务，也不代表系统可以直接执行高风险动作。
模型输出的 `task_confirmed` 本身不是执行授权。`request_only` 可以形成正式 Task，但不能直接产生 AgentTask；
MutationAuthorization 只有在 `proposer_commitment`、`approver_confirmation` 或 `agent_handoff` 经目录校验后，
才发放普通执行授权。`auto_authorized` 另有一个受限、可审计的群自治通道：目录中的决策者提出多工作复合任务或
多 Agent 统筹任务，且所有工作都通过 readiness 与能力目录校验时，可以进入系统规划；单一交付请求不会使用
这条通道。研究承接建议不产生执行副作用，因此只需要候选规格收敛，不需要伪造执行授权。

Candidate 提升为 Task 后，两者共享 `canonical_work_id`；Candidate 标记为非活跃别名并记录
`canonical_active_record`，Task 记录 `source_candidate_id` 与 `work_record_aliases`。WorkStream 以该 canonical
identity 聚合，避免同一工作在 UI、规划器和评测器中被计为两条活跃任务。

只读问答同样遵循能力边界：如果具备相应专业能力的人类成员已经在回答或排查，GM 不重复发送模板化提醒；只有
无人承接且系统能提供确定性、安全的帮助时才主动回复。这条规则用于避免“为什么失败、缺什么、下一步怎么办”
场景中的抢答和重复介入。

## 6. 可观测与验收

每次结果重点查看：

- `model.semantic_contract_version == "5.2"`；
- `model.provider_call_count`：真实调用次数，Mock 和确定性路径为 0；
- `model.prompt_budget`：固定/动态字符和上下文数量；
- `model.cross_contract_retry_count == 0`；
- `model.serial_fallback_count` 与 `model.unresolved_message_observations`：逐消息协议恢复及最终未恢复项；
- `model.policy_compiler.readsSourceText == false`；
- `model.policy_verdict`：唯一最终动作、revision、风险门和选定 Agent；
- `model.decision_policy_v5.execution_readiness`：每个 TaskDelta 的统一就绪分数、缺失字段和合同；
- `snapshot.workStreams`：统一工作生命周期；
- `snapshot.llmCalls`：Provider 时延、token 和 cache usage。

回滚架构约束测试在 `tests/test_intent_v5_architecture.py`，覆盖 Prompt 预算、上下文上限、微批单调用、
逐消息失败恢复、权限分离、闲聊/群内问题抑制、具体 Agent 引用、授权确认、scoped handoff、类型化 readiness、
安全降级、WorkStream 合并、Task/AgentTask/WorkStream 一一对应，以及确定性零调用路径。

## 7. 回滚边界

V4 只作为短期兼容回滚，不与 V5 同时执行，也不做影子双调用。设置：

```dotenv
GM_AGENT_INTENT_PIPELINE_VERSION=4
```

重启 API 与 Intent Worker 后生效。恢复生产 V6 时删除该变量或设为 `6`。持久化 DTO 仍由生命周期适配层兼容，
所以回滚不要求迁移数据库；新消费者应读取 `workStreams`，不要自己重新拼接 Goal/Candidate/Task。
