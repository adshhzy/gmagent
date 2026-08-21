# GM Agent 意图理解 v4 与后处理收敛方案

更新时间：2026-08-16

## 1. 结论

当前系统的后处理已经过于复杂。问题不是“后端用了确定性规则”，而是协议兼容、自然语言补写、任务身份解析、状态归并、权限判断、主动介入、Agent 派发和副作用投影被串在同一条可变流水线中。

按当前代码 AST 统计，`GMAgentEngine._apply_intent_result` 直接调用 45 次
`repair/restore/normalize/enforce/reconcile/resolve/project` 类步骤，涉及 42 个不同函数；这些函数在
`engine.py` 中合计约 7,415 行。最大的三个步骤分别约为：

- `_normalize_agent_task_action`：915 行；
- `_enforce_collaboration_action`：572 行；
- `_normalize_task_event_semantics`：537 行。

目前只有 9 个步骤进入统一的 `postprocessor_audit` 包装，其余大部分步骤缺少一致的 changed/no-op、修改路径、耗时和规则版本记录。因此，不应继续给每个失败样例增加新的字符串清洗函数；应把核心路径重构成“模型观察 → 协议边界 → 精确身份 → 纯 reducer → 确定性策略 → 原子副作用”。

确定性后端不能删除。权限、幂等、消息撤回、并发顺序、任务身份、状态冲突、主动介入边界和真实外部副作用不能交给 LLM。需要删除的是“用规则再次解释自然语言”和“多个兼容函数反复改写同一字段”。

## 2. 当前复杂度的主要来源

### 2.1 v3 输出仍被投影回 v2

TaskDelta v3 已经减少了重复字段，但当前仍先通过 `intent_delta_to_legacy` 转回 `IntentResult`，再进入大量 v2 修复逻辑。这使 native v3 并没有成为真正的内部协议，只是一个新的模型输入壳。

目标是让 v4 直接进入 `WorkIdentityResolver + TaskDeltaReducer`。旧 `IntentResult` 只作为 v2 兼容入口，不能继续作为核心状态协议。

### 2.2 “transport canonicalization”承担了不属于传输层的职责

当前 transport 层除一对一枚举别名外，还包含：

- 从 ContextLink 补 TaskDelta 的 ID；
- 把 `commit_update` 改为 `require_confirmation`；
- 把标量 `add` 改为 `set`；
- 修正 execution decision 的 addressing basis。

其中第一项属于身份解析，第二和第四项属于生命周期或策略，只有闭集枚举别名属于 transport。v4 必须按职责搬迁，避免“修复日志”掩盖真实的模型输出和策略决策。

### 2.3 模型同时输出事实和动作结论

模型输出 `task_deltas` 的同时还输出 `execution_decision`。这会出现“事实认为是明确任务，但 action=skip”或“request_target=human_group，但 action=execute_agent”之类的字段冲突。后端只能再增加一致性修正。

v4 中模型只输出可观察证据，不输出最终 GM action。最终 action 只能来自 Policy Compiler。

### 2.4 字段类型过于通用

当前 `TaskFieldOperation.value` 主要是字符串，导致 deadline、过程里程碑、priority、验收指标和普通约束之间容易串位。例如“今天要出报告”被规范成当天 `00:00` 后，“今天 18:00 前”曾被误判为冲突。

v4 应改为按字段区分的判别联合类型，尤其为时间增加 `kind` 和 `precision`。

### 2.5 语法修复与语义修复混杂

旧 v2 兼容路径仍包含较长的正则 JSON 修复。它可以提高兼容 provider 的表面成功率，但会降低失败可解释性，也有误改自由文本的风险。

native v3/v4 只允许以下无损处理：

- 去除完整 Markdown fence；
- 提取指定 tool call 的 arguments；
- 闭集枚举的一对一别名；
- 当且仅当多个 JSON 片段中只有一个完整候选通过全部 schema 时，选择该候选；
- 协议可唯一推导的保守默认值，且必须记录 canonicalization code。

不能平衡括号、猜测缺失业务字段、用关键词创建模型未输出的任务，也不能在两个合法结果间自动选一个。

### 2.6 全量样本说明部分规则已经失去价值

在 2026-08-16 的 76 例火山方舟全量运行中，现有统一审计覆盖了 499 次消息级后处理。9 个已纳入
审计的步骤中：

| 后处理步骤 | 修改次数 / 执行次数 | 结论 |
|---|---:|---|
| `typed_message_fact_projection` | 66 / 499 | 仍承担 typed fact 到旧事件的兼容投影；v4 应由 reducer 取代 |
| `normalize_task_event_semantics` | 258 / 499 | 命中过高，说明它已成为语义重写中心，必须拆分 |
| `explicit_independent_work_identity_before_link_recovery` | 42 / 499 | 当前仍有价值，但应迁入 WorkIdentityResolver |
| `distinct_communication_artifact_before_link_recovery` | 2 / 499 | 低频兼容规则，进入删除候选观察期 |
| `missing_task_event_links` | 0 / 499 | 已被精确身份解析覆盖，优先进入删除评审 |
| 三个 link-recovery 后置重复步骤 | 0 / 499 | 已无实际修改，优先删除而非继续保留隐式收敛循环 |
| `composite_task_milestone_deadlines_after_semantic_normalization` | 1 / 499 | 极低频但有语义价值，应改成 typed temporal reducer invariant |

这组数据只覆盖了 42 个相关函数中的 9 个，因此当前最先要做的不是立刻大删代码，而是把剩余步骤全部
纳入同一审计。只有这样才能区分“安全状态机”“有价值的兼容投影”和“已经过时的二次自然语言解释”。

此外，静态扫描发现相关函数内仍有约 146 次 `re.*` 调用，分布在 32 个函数中；其中
`_enforce_collaboration_action` 单个函数仍有 18 次正则调用。这是后处理已经承担第二套 NLU 的直接证据。

## 3. 目标架构

```mermaid
flowchart LR
    A["IM 消息与撤回事件"] --> B["群内顺序队列与批次窗口"]
    B --> C["预过滤与路由"]
    C --> D["LLM Observation v4"]
    D --> E["Transport Decoder"]
    E --> F["Contract Validator"]
    F --> G["WorkIdentityResolver"]
    G --> H["TaskDeltaReducer"]
    H --> I["Policy Compiler"]
    I --> J["Effect Projector / Outbox"]
    J --> K["Task / AgentTask / Relay / Planner"]
    F -. "一次受限重试" .-> D
    F -. "仍失败" .-> L["Unresolved Observation Inbox"]
    G -. "身份歧义" .-> L
    L --> M["严格串行重放或最小澄清"]
```

模块职责如下：

1. `Transport Decoder`：只解决 JSON 和闭集词表问题，不改任务语义。
2. `Contract Validator`：验证字段类型、必需证据和每消息输出完整性。
3. `WorkIdentityResolver`：只根据精确 ID、reply/thread、唯一标题键和 Goal lineage 绑定任务；可拒绝歧义。
4. `TaskDeltaReducer`：纯函数合并状态，保留冲突、来源和撤回 tombstone。
5. `Policy Compiler`：根据权限、风险、群策略、协作义务和 Agent 能力输出唯一动作。
6. `Effect Projector`：以幂等 outbox 原子投影 Task、AgentTask、任务拆解请求和 IM Relay。

## 4. LLM 输出契约 v4

建议顶层结构：

```json
{
  "schema_version": "4.0",
  "message_observations": [
    {
      "message_id": "m-123",
      "task_deltas": [],
      "collaboration_observations": [],
      "direct_request_signals": [],
      "unresolved_references": []
    }
  ]
}
```

即使多条消息一次调用，也必须逐消息返回 observation，不能只输出一个合并结论。共享上下文只用于消歧，不能丢失消息级证据和顺序。

### 4.1 TaskDelta

每个 delta 包含：

- `delta_id`：本次输出内唯一；
- `message_id` 和 `evidence_spans`；
- `event_type`：create/update/cancel/block/unblock/approve；
- `identity_ref`：new、goal ID、candidate ID 或 task ID；
- `work_relation`：`same_work` / `child_work` / `independent_work`，`child_work` 必须带 `parent_ref`；
- `formation_signal`：none/proposed/confirmed；
- `field_ops`：判别联合类型；
- `reason_codes`：闭集诊断码。

不再输出最终 action，不要求模型输出合并后的完整任务，也不让模型猜数据库 ID。

`work_relation` 解决现有协议的一个根本缺口：“我先写客户通知”既可能是事故恢复任务的
子交付，也可能是可独立审批和取消的工作流。v3 只能在“更新父任务”与“新建顶层 Candidate”之间
二选一，容易造成多建或错并。v4 由模型报告关系观察，Identity Resolver 校验 `parent_ref` 和独立生命周期
证据，Reducer 再决定存成父任务字段、子工作项或独立任务；禁止事后用标题关键词强行合并。

### 4.2 类型化 FieldOp

重点类型：

```json
{
  "field": "deadline",
  "operation": "set",
  "value": {
    "raw": "今天 18:00 前",
    "normalized": "2026-07-16T18:00:00+08:00",
    "kind": "task_deadline",
    "precision": "minute",
    "timezone": "Asia/Shanghai"
  },
  "evidence_message_ids": ["m-123"]
}
```

时间 `kind` 至少区分 task_deadline、milestone、input_handoff、reminder；`precision` 至少区分 date、hour、minute。priority 使用严格枚举；participant/owner 使用 EntityRef；数值指标使用 metric 类型，不再塞入普通字符串 priority。

### 4.3 DirectRequestSignal

模型只观察当前消息是否直接请求 GM/Agent：

```json
{
  "request_target": "agent|human_group|unspecified",
  "addressing_basis": "explicit_agent_mention|explicit_assistant_request|group_human_question|none",
  "execution_kind": "query|one_shot|durable|scheduled|task_update|none",
  "requested_effect": "read_only|reversible|privileged|external_side_effect|none",
  "evidence_message_ids": ["m-123"]
}
```

后端再结合作者权限、群策略和风险决定 answer、silence、suggest、dispatch 或 clarification。

### 4.4 置信度

模型自报 confidence 不能作为执行授权。建议从 v4 核心动作判断中移除；如保留，只作为诊断遥测。真正的决策强度由证据类型计算，例如：精确 @Agent、明确祈使、负责人确认、reply/thread、授权角色、可逆性和风险等级。

## 5. Prompt 设计

稳定前缀顺序：

1. 角色和信任边界；
2. v4 schema 与字段本体；
3. 任务身份、生命周期、协作和直接请求规则；
4. 少量边界对照例；
5. 群成员与 Agent 能力；
6. 当前状态摘要；
7. 最近消息；
8. 本批消息。

Prompt 必须明确：

- 一个交付物/目标/负责人/截止时间组合对应一个 task delta；同句多个独立任务必须分别输出；
- 多条消息批处理时逐消息归属，不得只给批次总结果；
- “顺带、另外、还有一个”通常是新身份信号，但只有可交付事实时才建 delta；
- 群里向人提问不等于请求 GM 回答；
- 已解决、撤回、否定和历史叙述不能触发新的主动介入；
- deadline 与 milestone 正交；验收指标、约束和 priority 正交；
- 不知道精确目标时输出 unresolved reference，不猜 ID；
- 不输出最终 GM action，不根据“应该执行”自行越权。

少量 few-shot 应覆盖：闲聊夹杂任务、多个 @Agent、单句查询、两条独立任务交错、负责人自然确认、截止时间细化、过程里程碑、撤回消息、群内向人提问、必须提醒的阻塞和应保持沉默的已解决状态。

## 6. 校验、重试与失败保留

校验分层：

| 层 | 检查 | 处理 |
|---|---|---|
| transport | JSON、tool arguments、唯一完整候选、闭集别名 | 无损规范化；不重试或一次重试 |
| contract | schema、逐消息覆盖、证据 ID、字段联合类型 | 一次带精确错误的受限重试 |
| referential | ID 存在、reply/thread、Goal lineage、唯一身份 | 绑定、保留 unresolved 或最小澄清 |
| reducer | 幂等、状态迁移、冲突组、撤回 tombstone | 明确 accepted/rejected/conflicted verdict |
| policy | 权限、风险、主动介入、Agent 能力 | 唯一 PolicyVerdict |

重试只允许一次，且反馈具体路径，例如 `task_deltas[0].field_ops[2].value must be TemporalValue`。不得把整个历史 prompt 改写成另一套临时 prompt。

第二次仍失败时，必须持久化 `UnresolvedObservation`：原消息、批次 ID、原始输出哈希、provider attempts、错误层级、可解析片段和重放状态。批处理先严格串行重放；仍失败则进入人工/自动诊断队列。消息不能因 validator 驳回而静默消失。

## 7. Reducer 与 State Merger 的边界

State Merger 只处理结构化 delta，不理解自然语言：

```text
NewState, ChangeSet, Verdict = reduce(PreviousState, CanonicalDelta)
```

必须保证：

- 同一输入回放结果 100% 一致；
- `(group_id, message_id, delta_id)` 幂等；
- 标量冲突显式保留，不按调用顺序覆盖；
- 集合事实按 semantic key 去重；
- 每个 current fact 可追溯 message/call/delta；
- 消息撤回生成 tombstone 并重放受影响工作轨迹；
- 乐观并发冲突重放 reducer，不重新调用 LLM。

LLM 不应直接输出合并后的完整状态，因为那会重复大量历史 token，并使并发、撤回、权限、审计和幂等无法可靠控制。

## 8. Policy Compiler 与主动介入

PolicyVerdict 是唯一动作来源：

```json
{
  "action": "silence|answer|ask_clarification|suggest_agent_task|create_agent_task|update_task",
  "external_action": "none|group_message|private_message|suggest_agent|dispatch_agent",
  "authorized": true,
  "selected_agent": null,
  "requires_planning": false,
  "risk_gate": "passed",
  "reason_codes": []
}
```

建议建立优先级明确的策略表：

1. 安全、权限和不可逆副作用 gate；
2. 撤回、取消和已解决抑制；
3. 必须介入的 blocker、依赖破坏、无人负责且临近截止；
4. 明确直接请求；
5. 可形成 AgentTask 的建议或派发；
6. 普通任务状态更新；
7. 群内向人提问和无新增价值场景保持沉默。

每个 outward action 必须关联一个 intervention obligation 或 explicit request。没有来源的 outward action 默认禁止，从机制上提高介入 precision，而不是事后用关键词压回 silence。

## 9. 现有后处理的去留原则

必须保留并模块化：

- 精确 WorkIdentity；
- reducer 状态迁移、事实冲突和幂等；
- 作者权限、风险和副作用 gate；
- 主动介入 obligation ledger；
- Agent 能力匹配；
- outbox、重试和 dead-letter；
- 撤回、乱序和并发处理。

应移出核心路径：

- 用自然语言关键词恢复模型未输出的 TaskEvent；
- 多轮 title/语义相似度猜目标；
- 同一 deadline/milestone 修复重复执行；
- 根据 model action 修正另一个 model action 字段；
- native v3 先转 v2 再修复；
- 正则补 JSON 括号、逗号和根对象结构。

可以暂留在 `legacy_compatibility`：

- v2 字段别名；
- 已知旧 provider 的 null/empty 表达；
- 有明确停用条件且审计可见的旧 schema 兼容。

## 10. 迁移计划

### 阶段 0：冻结与可观测化（1 周）

- 将全部 42 个相关函数纳入统一审计，而不只覆盖当前 9 个；
- 记录 input/output hash、changed paths、耗时、规则版本、contract version；
- 统计 76 例、影子流量中的 changed/no-op 和规则组合；
- 禁止新增匿名 repair 函数，新规则必须声明 owner、层级和移除条件。

### 阶段 1：v4 契约影子运行（1～2 周）

- 增加 Observation v4、判别联合 FieldOp、TemporalValue 和 DirectRequestSignal；
- 与 v3 同次请求不可行时做小比例双跑，比较 delta，不产生副作用；
- 引入唯一完整 JSON 选择和 UnresolvedObservation 持久化；
- 保留严格串行 fallback。

### 阶段 2：直接 reducer 路径（1～2 周）

- v4 不再投影为 `IntentResult`；
- WorkIdentityResolver 返回 resolved/ambiguous/unresolved；
- TaskDeltaReducer 直接产出 ChangeSet；
- 完成 replay、撤回、乱序和并发属性测试。

### 阶段 3：Policy Compiler 唯一动作权威（1 周）

- 移除模型最终 action；
- direct request、collaboration observation、权限和 obligation 编译为 verdict；
- WebUI 同时展示 observation、identity verdict、reducer verdict 和 policy verdict；
- Task/AgentTask/Relay 统一走事务 outbox。

### 阶段 4：清理旧规则（持续）

- 连续三轮全量黄金集和至少 7 天影子流量 no-op 的规则进入删除评审；
- 删除前后做 reducer replay、权限、安全、介入和真实长群聊回归；
- v2 流量归零后删除 legacy lane 和正则 JSON 语法修复。

### 代码级切换清单

| 边界 | 当前承载 | 目标改造 | 禁止继续放入的逻辑 |
|---|---|---|---|
| Provider transport | `structured_output_normalizer.py`、各 provider client | 只保留 tool arguments、唯一合法 JSON、闭集别名及审计码 | 任务创建、动作降级、身份猜测 |
| Contract | `task_delta_contract.py`、`structured_retry.py` | Observation v4 判别联合类型；错误路径驱动一次重试 | 用默认值掩盖缺失 evidence/confidence/identity |
| Identity | `work_identity.py` | 统一返回 resolved/ambiguous/unresolved，支持精确 Goal lineage | title 模糊匹配后直接提交 |
| State | `task_delta_reducer.py`、`state_merger.py` | v4 直接 reduce；旧 merger 只接 v2 compatibility | 正则读取原消息后补 TaskEvent |
| Policy | 当前 `engine.py` 多个 `_enforce_*` | 新建单一 Policy Compiler，输入 typed state/permission/risk/obligation | 再次解释任务事实、修改 reducer 输入 |
| Effect | `core_service.py`、outbox/dispatcher/relay | 一个 verdict 原子投影 Task、AgentTask、Planner、Relay | 在 UI 或 worker 内旁路创建任务 |
| Failure inbox | processing job + 新 `UnresolvedObservation` | 失败消息、输出哈希、错误层和重放状态独立持久化 | validator 失败后只写日志或回滚内存 |

切换期间采用双车道而不是在同一函数里继续堆 `if schema_version`：

```text
v4 -> decoder -> v4 validator -> identity -> reducer -> policy -> effects
v2/v3 legacy -> compatibility adapter -> 旧 IntentResult 链（只读兼容期）
```

影子期同时计算两条路径的 `ChangeSet` 和 `PolicyVerdict`，但只有旧路径产生副作用；达到验收阈值后按群组
灰度切换。回退只改变 effect authority，不需要重新调用 LLM，也不覆盖已经保存的 observation。

### 规则治理与删除门槛

每个现存后处理器都要登记以下元数据：`layer`、`contract_versions`、`owner`、`idempotent`、
`changed_paths`、`removal_condition`。新增规则必须满足两项约束：

1. 能用 typed input 写成纯函数或状态机，不读自由文本；
2. 有对应失败案例、性质测试和明确删除条件。

若仍需读取自由文本，只能属于 LLM 前的低风险路由提示或 v2 compatibility，不能进入 v4 reducer/policy。
规则删除按“全量集连续三轮 no-op + 7 天影子 no-op + 安全/权限回归不变”执行；不以单次分数提升作为
永久保留某个关键词规则的依据。

## 11. 验收指标

- 首次 schema 通过率 ≥ 99%；一次重试后 ≥ 99.9%；
- 静默语义丢失为 0；reducer replay 一致率 100%；
- native v4 最终 action 100% 来自 deterministic policy；
- 76 例平均分 ≥ 80，严格通过率 ≥ 50%；
- 真实长群聊平均分 ≥ 80；
- deadline/constraint/dependency 召回 ≥ 70%；
- 主动介入 precision ≥ 92%，必须介入 recall ≥ 85%；
- native v4 核心路径不调用 legacy `_repair_*`；
- 收敛组最多两轮，每个 changed path 都可审计。

## 12. 本轮已完成的收敛验证

本轮首先修复了三类契约可靠性问题：

- provider 拼接多个 JSON 值时，仅接受唯一通过完整 schema 的候选；多个合法候选继续 fail-closed；
- `TaskDelta.confidence` 在 typed model 中保持必填。此前默认 `0` 会让 Schema 表面成功、随后被 merger 忽略
  整个 delta，形成静默语义丢失；native decoder 现在只对“其他 TaskDelta 字段均完整”这一可唯一识别的
  情形注入带审计码的保守值 `0.75`，只保留 Candidate、低于自动提交阈值 `0.8`；
- 非 `new_intent` 的 Candidate/Task 引用必须有精确 `link_id`；可由唯一 ContextLink 推导时在身份边界投影，
  否则失败重试而不是伪装成新任务；
- 同一日期的 `00:00` 日期精度占位值可由后续精确时刻细化，不再错误产生截止时间冲突。

随后使用火山方舟 `deepseek-v4-flash-ga-260731` 对 6 个身份、长群聊、截止期和主动介入高风险案例
迭代验证。严格契约暴露了一个更前置的问题：部分新事故与诊断请求只进入 MessageAct，TaskDelta 模型根本
没有被调用。相应修正包括：

- 持久 `task_update` 即使 provider 错给 `operation=none` 也升级到任务通道；
- 持久 `diagnostic_request + new_goal` 升级到任务通道；
- 带 typed task field 的 session one-shot 进入 TaskDelta，以支持多轨迹消歧；即使 MessageAct 整体漏抽取，
  多活跃轨迹下的“那个/这个再加……”仍由路由 guard 送入任务意图通道；
- 未标注 `actorType` 的旧群成员目录默认视为人类，修复负责人存在但策略看不见的问题；
- 人类普通提案、取消/缩小高副作用方案不再自动触发 GM 授权追问；
- 下游影响必须由精确 ContextLink、依赖或 typed `downstream_dependency_impact` 证明，不能只因为同句同时
  出现“取消”和“更新”就主动提醒；
- native contract 明确 `collaboration.kind=none` 且没有 block event 时，验收文本里的“每个阻塞项”不再被
  旧正则二次解释为真实阻塞；
- 删除 `_enforce_collaboration_action` 中重复的外部通知取消解释分支：前置精确下游影响编译器未确认影响时，
  取消只更新状态，不再通过标题/文本正则制造提醒。

第二轮 6 例结果相对前一轮：

| 指标 | 修正前 | 修正后 |
|---|---:|---:|
| 平均分 | 60.8 | 69.8 |
| 商用样例均分 | 53.8 | 68.6 |
| 诊断与商用差距 | 41.7 | 7.5 |
| 必须介入满足数 | 6 / 9 | 8 / 9 |
| 主动介入 precision | 54.5% | 72.7% |
| Agent 派发 precision | 100% | 100% |

后续把“群内普通问询”“blocker 验收文本”“多轨迹 one-shot”收敛到共享判定后，再跑 3 个直接受影响
案例，结果为：3/3 完整、0 model failure、平均分 78.3；主动介入 precision=100%，required opportunity
recall=100%，Agent 派发 precision=100%。其中多轨迹消歧案例为 95.8。

该结果说明路由与策略边界修正有效，但也证明当前 v3 + legacy 后处理仍未达到商用验收线，不能把局部规则
命中包装成“改造完成”。剩余主要失分已从主动介入转向长群聊最终字段与身份归并，现已启动 76 例全量
复测，以全量结果决定下一步进入 v4 direct reducer，还是继续保留 v3 兼容路径。

### 12.1 76 例全量基线与字段缺口

火山方舟 `deepseek-v4-flash-ga-260731` 全量任务
`20260815T224444Z_b2362a6b` 完成 76/76，0 次 model failure、0 次 mock：

| 指标 | 结果 | 验收线 | 状态 |
|---|---:|---:|---|
| 全量平均分 | 86.8 | ≥ 80 | 通过 |
| 严格通过率 | 56.58%（43/76） | ≥ 50% | 通过 |
| 商用样例均分 | 78.7 | ≥ 80 | 未通过 |
| 主动介入 precision | 91.67%（44/48） | ≥ 92% | 接近、未通过 |
| 必须介入 recall | 71.67%（43/60） | ≥ 85% | 未通过 |
| 模型运行成功率 | 100%（76/76） | 首轮/重试口径另计 | 通过运行可靠性线 |

字段匹配共覆盖 142 条已匹配轨迹。平均字段相似/覆盖分：deadline 77.7%、owner 88.6%、
constraints 45.3%、dependencies 59.0%、acceptance criteria 62.6%。若按单字段得分 ≥ 0.7 计为命中，
deadline 为 95.1%，constraints 仅 41.6%，dependencies 54.2%，acceptance criteria 50.0%。因此下一阶段
的重点不是继续提高标题和截止时间，而是保持约束、依赖、验收三类正交事实，并解决长群聊的跨消息累积。

诊断样例均分 91.5，而 curated conversation 为 75.5、production simulation 为 81.1；商用集合严格通过率
仅 17.86%。这说明范式化短例已经不能代表真实商用表现，后续灰度与回归必须以长群聊为主门槛。

### 12.2 后处理反转模型正确语义的直接证据

`extreme_ambiguous_reference_resolution` 中，模型 native v3 已正确输出：

- `link_type=new_intent`；
- title=`付费转化漏斗分析`；
- reducer replay 无冲突。

旧兼容链随后修改了 10 个路径，把它重新绑定到“新用户激活漏斗”，再制造 deadline conflict 并错误发言。
这不是模型能力不足，而是多个后处理器缺少单一身份权威。修正后，`WorkIdentityResolver` 的
`preserved_explicit_new_work` verdict 作为身份边界传给后续步骤，模糊 continuation 不得反转；该案例错误
介入消失，真正模糊的第 5 条消息仍能正确澄清，得分由 46.8 提升到 70.1。

同一轮还将“负责人明确确认正式任务”作为 typed authority + formation verdict 处理，不再靠是否出现“开始执行”
字样决定能否覆盖旧候选值；`generated_easy_acknowledgement_noise` 由错误澄清恢复为全程静默，得分 93.1。

### 12.3 定向迭代结果与仍未完成项

最新 4 例定向任务 `20260815T231044Z_d230a59e` 完成 4/4，均分 82.5、0 failure；主动介入
precision=100%，required opportunity recall=5/6。具体改善：

- “明确交付物但同时缺 owner/deadline”由 typed TaskEvent 编译为澄清义务，案例 72.3 → 91.9；
- Prompt 要求不因说话人不是旧 owner 而丢弃明确候选 deadline，截止冲突案例 75.8 → 95.6；
- 独立任务身份不再被 legacy continuation 反转；
- 过程审批时点在 Prompt 中明确为 dependency + constraint + milestone，而不是总 deadline。

仍未满足的一个机会是长群聊中的“法务审批”主动提醒。但当前消息本身已经说“16:30 先给法务过”，
强制 GM 重复这句话与“没有新增协作价值时保持沉默”冲突。该项应先复核黄金契约：若审批义务已经被人类明确
承接，ledger 应标记为 satisfied-without-outward；若仍要求 GM 发言，必须给出可观察的未闭环证据，不能新增
“看到法务就回复”的关键词规则。

此外，全量测评曾因 Windows 下 dashboard 并发读取 `job.json` 时的短暂 sharing violation 中断；原子发布
现已加入有界指数退避重试，并有回归测试，观察者不再能够终止被观察的测评。

最近一次完整单元与回归测试结果：1043 passed，另有 7 个 subtests passed。

### 12.4 协议矛盾与 Goal 晋升的实模型验证

2026-08-16 使用火山方舟 `deepseek-v4-flash-ga-260731` 对供应商接入和退款恢复两段真实长群聊
定向复测时，首先暴露出 Prompt 与 Schema 的直接矛盾：Prompt 要求产生 `required_capabilities`，
但 TaskDelta `field_ops` 并没有该字段。同时，模型把多个交付物分成多个 `deliverable` 操作时，
旧校验器会丢弃整段会话。已作如下收敛：

- v3 Prompt 明确禁止把 `required_capabilities` 写入 TaskDelta，能力路由交给后端；
- 多个有值 `deliverable` 在 transport boundary 合并为一个复合交付物，字面值、evidence、
  target fact 和 reason 全部保留；
- title/owner/deadline 等其他标量仍视为真实冲突，继续失败并定向重试，禁止自动拼接；
- Candidate 取消以 typed `event_type=cancel + task_rejected + verified authority` 为唯一生命周期依据，
  不再同时强制冗余 `explicit_cancellation` reason code。

修复后定向任务 `20260816T004553Z_9e7f2e4e` 中，供应商长群聊 18/18 轮完整处理，
0 retry、0 failure、0 mock，三条工作轨迹全部命中，“生产上线提案”和“对外宣传提案”未再
错并到受控试点主任务；得分 84.5，主动介入 precision/required recall 均为 100%。

退款长群聊则证明“语义已保留”不等于“已形成可执行任务”：16 轮范围、幂等键、三份数据核对、
dry-run、客户口径和时间要求都在 Goal 中，但“就这样推进”未产生 Goal→Candidate 晋升，因此
第一轮仅 48.4 分且没有派发。现在契约要求：有权者以 `explicit_decision + authorized_decision +
consensus_reached` 提交 durable Goal 时，必须 `formation_signal=task_confirmed`。后端只以该类型信号
晋升，并从 Goal 投影已积累的 typed task facts，不再从原文重新抽取。修复后任务
`20260816T005610Z_8d8e1308` 得分 75.0，2/2 黄金轨迹命中，必须介入命中 1/1，
派发 precision=100%，0 failure、0 mock。

### 12.5 当前最需要删减的复杂性

本轮证据进一步确认，不应继续在 v3 兼容链上增加 NLP 清洗函数。当前的主要剩余问题是：

1. **子交付与独立任务无类型边界**：“客服先写定向说明”被建成第二个顶层 Candidate，
   最终又被自动派发；它应先表达为 `child_work(parent_ref=refund_recovery)` 或父任务的 milestone。
2. **字段职责仍不稳定**：当前退款任务范围、步骤和约束较完整，但 dependency、risk、
   acceptance 仍偏低；不应事后把步骤关键词重分类，而应使用判别联合字段和 cross-field validator。
3. **人类 owner 与 Agent executor 混同**：`owner` 应表示总责，一个人承诺写某个子产物只能记为
   participant/child executor；Policy Compiler 还必须防止已有明确人类执行者的子任务被默认再派 Agent。
4. **规则权威重叠**：模型、identity repair、state merger 和 autonomy policy 仍可改变同一任务的身份/形成状态。
   v4 必须坚持每种语义一个 owner：关系归 Identity，状态归 Reducer，动作归 Policy。

下一阶段的正确优先级是：先引入 `work_relation/parent_ref`、完成 v4 direct reducer 影子对比，再删除
兼容链中读取自由文本的 `_repair_*`。不应在当前错建子任务案例上增加“客户通知必须合并”
这类业务特例正则。

### 12.6 `work_relation`、责任角色与真实模型反证

2026-08-16 已把 `work_relation= same_work | child_work | independent_work` 和精确
`parent_link_type/parent_link_id` 接入 TaskDelta、TaskEvent、WorkIdentityResolver、Candidate/Task、
AgentTask 以及执行图规划输入。关系采用一个明确的生命周期语义：

- `child_work` / `independent_work` 只在 `create + new_intent` 时声明对象谱系；
- 一旦已有精确 Goal/Candidate/Task ID，本次增量就是 `same_work`，对象创建时的谱系由 reducer 保留；
- child work 不产生第二个顶层 AgentTask，由父任务的 `child_work_items` 进入执行图；
- 找不到精确父 ID 时 fail closed，不做标题模糊绑定。

同时，Task 状态开始分离 `accountable_owner`（人类总责）和 `execution_owner`（Agent 执行归属）。旧
`owner` 仅作为兼容投影保留；能力解析不得覆盖已存在的人类责任事实。历史黄金集仍只有一个 `owner` 字段，
评分层会在两个显式角色中选择与旧期待相符的角色，但不改运行状态。

退款恢复长群聊连续实模型运行给出了几类重要反证：

| 运行 | 结果 | 暴露问题 | 处理 |
|---|---:|---|---|
| `20260816T011743Z_c545c80a` | 78.8，有效 | 第二个顶层客服任务消失，但客服子交付的 owner/deadline 覆盖父任务 | 增加 child relation、根字段覆盖不变量与责任角色分离 |
| `20260816T012309Z_2b230930` | 62.9，无效 | 取消一个既有独立提案时，模型仍写 `independent_work`，校验连续失败 | 精确旧 ID 在 transport 边界唯一归一为 `same_work` 并记录审计码 |
| `20260816T012740Z_e1fbf38b` | 42.9，有效 | 最终重试保留所有 FieldOp 证据，却清空 delta 证据，reducer 因缺证据拒绝 | delta 证据无损取 FieldOp 证据并集；禁止静默丢弃 |
| `20260816T013840Z_f82f7c56` | 64.6，无效 | Goal `commit_update` 晋升约束误伤 Goal 取消 | 取消/阻塞/审批终态与 durable Task 晋升分开校验 |
| `20260816T014248Z_0cf47f2d` | 81.6，有效 | 16 次调用全部成功且无重试；仍缺少结构化 dependency、完整验收和责任角色的黄金对齐 | 下一阶段改字段类型与 Prompt 判别，不再增加文本重分类器 |

这些结果说明“Schema 更严格”本身并不等于可靠：约束的语义边界如果定义错，会把正确模型输出变成系统性
失败。每一条新不变量都必须满足“可由 typed 字段唯一推导、不读取自由文本、带审计码、存在反例测试”。
当前完整测试为 `1082 passed + 7 subtests`。

### 12.7 后处理复杂度的最终判断与收敛目标

后处理确实过于复杂，但不能用“让 LLM 直接输出最终状态”替代。应保留的后处理只有四类：

1. **无损协议规范化**：tool arguments、唯一合法 JSON、闭集别名、可唯一推导的证据并集；
2. **引用与状态不变量**：精确 ID、parent 存在性、幂等、撤回、冲突、生命周期；
3. **确定性策略**：权限、风险、是否发言、是否建议/派发；
4. **副作用一致性**：Task/AgentTask/Planner/Relay 的事务 outbox 与去重。

应删除的是第五类：读取原始自然语言、再猜一次模型可能想表达什么的 repair/restore 函数。具体收敛顺序：

- 先让 native v4 observation 直接进入 `WorkIdentityResolver -> TaskDeltaReducer`，不再投影回 v2；
- 把 owner、dependency、deadline 改成 typed value：责任角色区分 human accountable / Agent executor，
  dependency 带 responsible entity/status，时间区分 task deadline / child deadline / milestone；
- Policy Compiler 只读 reducer ChangeSet 和 obligation ledger，不读原消息关键词；
- legacy lane 的每个自然语言修复器登记命中率、changed paths 和停用条件；连续三轮全量及 7 天影子流量
  no-op 后删除；
- 任何 schema/reducer 拒绝都写入 UnresolvedObservation Inbox，批量模式转严格串行重放，不能回退成
  “空任务 + 继续处理”。

目标不是零规则，而是“一个字段一个语义所有者、一个状态转换一个 reducer、一个外部动作一个 policy
verdict”。达到这个目标后，模型负责理解自然语言，代码负责证明状态和副作用正确，两者不再互相覆盖。

## 13. 后处理复杂度审计与可执行改造方案

### 13.1 当前复杂度不是主观感受

2026-08-16 的代码静态审计结果如下：

- `engine.py` 约 16,697 行，`state_merger.py` 约 9,859 行；
- Python 主路径中有 37 个 `_repair_*`、13 个 `_restore_*`、31 个 `_normalize_*`；仅 `engine.py`
  就包含 48 个 `repair/restore/normalize/enforce/resolve/compile/canonical` 类函数；
- 从 `model_output` 到 `merge_intent` 的单轮路径串联三十余个投影、恢复、链接、语义归类与策略步骤；
- 在退款恢复 16 轮真实模型运行 `20260816T014248Z_0cf47f2d` 中，当前已纳入审计的 144 个注册步骤里，
  72 个实际运行、72 个因无事件或前置 no-op 跳过；72 个实际运行步骤只有 3 个改变结果，69 个 no-op，
  已观测 no-op 比例为 95.8%。真正发生修改的只有 `normalize_task_event_semantics` 两次和
  `composite_task_milestone_deadlines_after_semantic_normalization` 一次。

这还不是全部复杂度，因为目前并非每个 legacy helper 都经过统一审计包装。更关键的问题是 native typed
事件在进入 Identity Resolver 前后各有一次 checkpoint restore：很多 legacy 修复器先改写事件，随后又被
checkpoint 恢复。它们不仅多数不产生最终价值，还可能通过 `meta`、协作信号或中间诊断留下旁路影响。

### 13.2 哪些后处理过度，哪些不能删除

可按是否读取自由文本、是否改变语义分为四象限：

| 类别 | 示例 | 结论 |
|---|---|---|
| 纯协议、无损 | 唯一 JSON 值选择、枚举别名、FieldOp 证据并集 | 保留在 decoder boundary |
| typed 状态不变量 | 精确 ID、parent 存在、revision、幂等、冲突与权限 | 保留，集中到 reducer/validator |
| typed 策略 | 是否发言、是否建议/派发、风险门禁、outbox 去重 | 保留，集中到 Policy Compiler |
| 读取原文后二次猜语义 | `_repair_*identity*`、`_restore_*track*`、里程碑/依赖关键词重分类 | native v4 删除，仅在 legacy lane 限期兼容 |

因此不能让 LLM 直接输出并覆盖最终状态。LLM 适合生成 observation/delta，不适合承担并发控制、消息撤回、
权限、幂等、副作用 exactly-once 和历史重放。正确的精简不是“无后处理”，而是把后处理从第二个 NLP 系统
缩成确定性的协议验证、事件归并和策略编译。

### 13.3 目标调用链

```text
Message Envelope
  -> deterministic prefilter/router（只决定是否调用、上下文预算和安全 lane）
  -> LLM Structured Observation v4
  -> Protocol Decoder（只做无损 canonicalization）
  -> Cross-field Validator（只读 typed fields）
  -> Work Identity Resolver（唯一身份权威）
  -> Task Delta Reducer（唯一状态转换权威）
  -> ChangeSet + Obligation Ledger
  -> Policy Compiler（唯一动作权威）
  -> Transactional Outbox（IM 回复、AgentTask、Planner、Dispatcher）
```

这个链条中，LLM 不输出最终任务状态、不决定数据库提交结果，也不直接决定副作用；它只回答“本轮观察到了
哪些原子事实、属于哪项工作、证据是什么、是否出现协作需求”。Reducer 从旧状态和 delta 计算新状态，所有
动作都可重放、可审计。

### 13.4 v4 输出契约应继续拆分

当前 TaskDelta 已经比“大而全最终 JSON”更合理，但 dependency、deadline、责任角色仍过于扁平。下一版建议：

```json
{
  "observations": [{
    "observation_id": "message-id/local-index",
    "work_ref": {
      "relation": "same_work|child_work|independent_work",
      "link_type": "goal|candidate|task|new_intent",
      "link_id": "exact-runtime-id-or-null",
      "parent_ref": null
    },
    "lifecycle": {
      "event": "create|update|cancel|block|complete|approve",
      "formation": "none|task_proposed|task_confirmed|task_rejected"
    },
    "facts": [{
      "field": "dependency",
      "op": "add",
      "value": {
        "kind": "approval|input|upstream_result|temporal_gate",
        "description": "定向通知外发前通过法务审核",
        "responsible_entity": "法务-陈老师",
        "status": "pending",
        "required_before": "customer_notice"
      },
      "evidence_message_ids": ["rrn_015"]
    }]
  }],
  "collaboration_signal": {"kind": "none"},
  "execution_request": {"kind": "none"}
}
```

同时做三项正交化：

1. `deadline` 改成 `{kind: task_deadline|milestone|not_before, at/text, applies_to}`，杜绝把客户同步时点覆盖总截止；
2. 责任分成 `accountable_owner`、`human_executor`、`agent_executor`、`participant`，不再让一个 `owner`
   同时表示总责、经办人和 Agent 路由；
3. dependency 带类型、状态、责任方和作用对象；constraint 只表达不可违反的边界，acceptance 只表达最终
   可验证结果。跨字段 validator 只检查 typed 关系，不根据关键词把字符串搬来搬去。

### 13.5 Schema 失败和语义冲突的处理方式

建议采用明确的五级路径：

1. provider 原生 structured output/tool calling；
2. 本地完整 schema 校验；
3. 失败时只把 JSON Pointer、错误码、允许值和原响应摘要作为 retry feedback，重试一次；
4. 仍失败则把原消息、上下文版本、原响应和错误写入 `UnresolvedObservation Inbox`；
5. 批处理模式按该群严格串行重放；生产模式不 mock、不生成空任务、不静默吞语义。

允许自动 canonicalize 的条件必须同时满足“唯一、无损、可逆、带审计码”。例如精确旧 ID 对应的
`independent_work` 可唯一归一成“对已有独立对象的 same_work 更新”；两个不同 deadline 则绝不能自动拼接，
必须重试或形成冲突候选。

### 13.6 六个迁移阶段

#### 阶段 A：完成可观测性，不改变行为

- 把所有 postprocessor 纳入统一 wrapper，记录 input/output hash、changed paths、耗时、触发原因和规则版本；
- 报告按 processor 给出 hit/no-op/reverted-by-checkpoint/score correlation；
- 新规则若没有 fixture、性质测试、owner 和 removal condition，CI 禁止合并。

退出条件：100% 后处理步骤可观测；能回答“某字段被谁改过、为何改、之后是否又被覆盖”。

#### 阶段 B：native typed lane 旁路 legacy NLP 修复

- 用 feature flag 建 `native_v4_direct`：decoder 后直接进入 identity/validator/reducer；
- legacy v2/v3 adapter 仍走旧链，保证回滚；
- 同一真实流量做 shadow replay，只比较 ChangeSet、obligation 和最终 action，不产生双副作用。

退出条件：连续三轮 76 例与 7 天影子流量中，无安全回归，reducer replay 100%。

#### 阶段 C：字段类型升级

- 上线 typed deadline/dependency/responsibility；数据库以新字段为权威，旧字段只读投影；
- Prompt 增加判别式最小对照，不继续堆业务关键词；
- 黄金集同时校验事实召回和字段归属，避免“内容存在但都塞 constraints”也得高分。

退出条件：deadline/constraint/dependency 召回均 ≥70%，责任角色无覆盖回归。

#### 阶段 D：Policy Compiler 独立

- 模型只输出 collaboration signal，不输出最终 action；
- Policy 只读 ChangeSet、权限目录、风险等级、obligation ledger、近期待办和去重 fingerprint；
- “已经有人承接”直接关闭义务，避免 GM 重复提醒；未承接且阻塞才发言。

退出条件：主动介入 precision ≥92%，必须介入 recall ≥85%，native action 100% 可由 policy replay。

#### 阶段 E：删除 legacy 规则

- 先删除被 checkpoint 100% 回滚的步骤，再删连续三轮全量 + 7 天影子 no-op 的自由文本 repair；
- 每批最多删除一个语义域，例如 identity、deadline、collaboration，避免无法归因；
- 删除前后固定比较模型原始输出、ChangeSet、最终状态和外部动作四层，而不只比较总分。

退出条件：native 主路径没有 `_repair_*`/`_restore_*` 自由文本函数，engine 仅负责编排组件。

#### 阶段 F：拆分巨型模块

- `engine.py` 只保留 orchestration；
- `decoder.py`、`identity.py`、`reducer.py`、`policy.py`、`outbox.py` 各自有闭合输入输出；
- `state_merger.py` 收敛为 reducer + projection，不再读取原始消息作语义判断。

退出条件：组件可独立性质测试；同一事件重放 N 次状态一致；撤回/乱序/并发有确定结果。

### 13.7 当前最优先的具体工作

按收益和风险排序，接下来不应继续添加业务清洗函数，而应：

1. 先把尚未统一审计的 legacy helper 全部纳入 postprocessor registry；
2. 增加 `native_v4_direct` 影子 lane，并统计 legacy 修改中有多少被 checkpoint 恢复；
3. 率先把 dependency 与责任角色改成 typed value，因为最新 81.6 分运行中，范围、约束和总截止已经保留，
   主要缺口正是 `dependencies=[]`、验收过窄及旧黄金 `owner` 与新责任角色不一致；
4. 用退款恢复、供应商接入、发布审批、数据延迟四类长群聊做定向门禁，再跑 76 例全量；
5. 达到商用长群聊 ≥80、主动介入两项门槛后，才开始成批删除 identity/deadline 文本修复器。

本次 81.6 分运行同时证明：16/16 模型调用成功、0 retry、0 failure、0 mock，主动介入 precision=100%，
且只形成一个顶层 AgentTask；因此当前主要矛盾已不再是“模型不能结构化返回”，而是数据契约仍不足以稳定表达
复杂责任、依赖和验收，以及 legacy 后处理的语义权威重叠。

### 13.8 方案审计后立即完成的两项 reducer 修正

随后用供应商接入长群聊做反向验证，连续运行暴露了两项不能交给 LLM confidence 或文本修复器的问题：

1. 安全负责人否决“周五直接上生产”时，旧权限目录只承认全局 decision maker，导致正确的
   `task_rejected` 保持 pending。现在 scoped control owner 只对 cancel/block/approval 等 typed 控制终态
   生效，不获得创建任意任务的全局权限；安全、法务、隐私与合规角色均走这一受限路径。
2. Candidate 终态原先要求模型自报 `confidence >= 0.9`。合法结构化响应缺失 confidence 时会被协议边界
   审计性地补为 0.75，即使目录权限、精确 ID 和 task_rejected 都成立也无法关闭。现在目录验证的权限不再
   依赖模型自评分；只有旧 compatibility lane 才要求 explicit cancellation + 高置信兜底。
3. TaskDelta 能精确引用 Goal，但 legacy TaskEvent 不支持 Goal link；旧 adapter 会把它降成 new_intent，
   出现“新建一个被拒绝候选、原提案仍存活”。现在 Goal 已有唯一持久 `task_refs` 时，adapter 按精确 ID
   投影到 Candidate/Task；若没有唯一 lineage，则留在 Goal reducer，绝不按标题或原文猜目标。

最终火山方舟复测 `20260816T021049Z_c2eceb52` 为 83.4 分：3/3 黄金轨迹全部命中、无多余轨迹，
两个越权提案均关闭，只保留 1 个主 Task 和 1 个 AgentTask；主动介入 precision=100%、required recall=100%。
此前因上述两类断层的两轮仅为 71.8 和 70.6。该对比证明 typed lineage 与确定性权限校验比增加业务关键词
规则更稳定。最新完整回归为 `1084 passed + 7 subtests`。

## 14. 当前基线、缺口与下一轮执行清单

### 14.1 不能只看总分

火山方舟全量运行 `20260816T021541Z_b7317f8f` 的 76 例结果如下：

| 指标 | 当前值 | 目标 | 判断 |
|---|---:|---:|---|
| 全量平均分 | 84.1 | ≥80 | 表面达标，但被 diagnostic 高分抬高 |
| 严格通过率 | 55.26% | ≥50% | 已达最低线，但真实场景未达标 |
| diagnostic 平均分 | 91.9 | - | 结构明确的范式化任务已经较稳定 |
| 商用场景平均分 | 70.1 | ≥80 | 当前最主要的语义缺口 |
| production simulation 平均分 | 68.9 | ≥80 | 口语化、跨轮归属和角色/依赖仍弱 |
| 主动介入 precision | 86.05% | ≥92% | 过度发群消息仍明显 |
| 必须介入 recall | 69.23% | ≥85% | blocker、歧义和未承接任务仍有漏报 |
| Agent 派发 precision | 100% | ≥92% | 不是当前主要矛盾 |
| Agent 建议 precision | 100% | ≥92% | 不是当前主要矛盾 |
| 群消息 precision | 73.91% | ≥92% | 应优先改 Policy/Obligation，而非任务抽取 |
| 有效模型运行 | 70/76 | ≥99.9%（重试后） | 并发 3 混入 provider 失败，不能作为纯语义基线 |

该轮共有 522 次 LLM 调用、24 次重试、6 次调用失败、5 次 fallback 和 1 个 case runtime error。随后把这 6 个
异常案例改为并发 1 顺序复测 `20260816T024355Z_4e692ab1`，6/6 均为有效模型运行，0 failure、0 fallback、
0 runtime error，只发生 2 次受限重试，平均分 84.3。这说明最新 schema/reducer 修正已经解决相关系统错误，
同时也说明“语义质量基线”和“provider 并发容量测试”必须拆开：前者并发 1，后者单独逐级压测，不能把限流误算成
模型理解失败。

### 14.2 后处理的最终边界

当前后处理过于复杂，但应按职责收敛，而不是整体移除：

| 处理类型 | 是否保留 | 唯一归属模块 | 禁止事项 |
|---|---|---|---|
| JSON/tool arguments/闭集枚举别名 | 保留 | Protocol Decoder | 不补业务事实、不改 action |
| Schema 与跨字段 typed invariant | 保留 | Contract Validator | 不读原始文本猜答案 |
| Goal/Candidate/Task/parent 精确绑定 | 保留 | WorkIdentityResolver | 不按标题相似度静默选目标 |
| 生命周期、冲突、撤回、幂等、重放 | 保留 | TaskDeltaReducer | 不决定是否向群里发言 |
| 权限、风险、介入、Agent 选择 | 保留 | Policy Compiler | 不回写或篡改事实语义 |
| Task/AgentTask/Planner/Relay 一致性 | 保留 | Transactional Outbox | 不在内存里先发消息再补状态 |
| 根据关键词补任务、owner、deadline、依赖 | native lane 删除 | 仅限 legacy compatibility | 不得进入 v4 主链 |
| 多个 repair/restore 反复改同一字段 | 删除/合并 | 字段唯一语义所有者 | 不允许靠执行顺序形成隐式语义 |

判断一个后处理能否进入 native 主路径，只问四个问题：

1. 它是否只读取 typed 字段而不读取自由文本；
2. 对同一输入是否唯一、无损、可逆；
3. 是否有稳定的 reason code、changed paths 和性质测试；
4. 删除它会不会破坏权限、幂等、撤回、冲突或副作用一致性。

前三项不满足且第四项也为否的函数，应归入 legacy 删除队列。不能再用“某个测试例会失败”作为永久保留自然语言
修复器的理由；应先判断该例缺的是协议表达能力、Prompt 判别能力、reducer invariant，还是黄金预期本身不合理。

### 14.3 模块级改造任务

#### P0：停止继续增加二次 NLU

- 为所有读取原始消息的 repair/restore/normalize 函数登记 `semantic_domain`、`owner`、`contract_versions`、
  `changed_paths`、`removal_condition`；没有登记的新规则不允许进入主链。
- 扩展现有 `postprocessor_audit`，记录 `reverted_by_checkpoint` 和最终字段所有者，不能只记录某一步“曾经修改”。
- 为 API/WebUI 增加“原始模型 observation → canonical delta → reducer verdict → policy verdict → outbox effect”五段追踪，
  用户能看到字段在哪一层被拒绝或改变。

#### P1：让 native v4 直接进入 reducer

- 新建 `native_v4_direct` feature flag；`TaskDelta` 不再先 `intent_delta_to_legacy()` 再经过 v2 修复链。
- legacy provider/schema 仍由 adapter 隔离，线上可按群/租户回滚；native 与 legacy 影子执行时只让主链产生副作用。
- 影子差异按 `identity binding`、`facts`、`lifecycle`、`obligations`、`policy action` 五层统计，禁止只比较总分。

#### P1：把高损字段改成判别联合类型

- `deadline`：区分 `task_deadline`、`milestone`、`not_before`、`reminder`，保留 raw、normalized、precision、timezone、applies_to。
- `responsibility`：区分 `accountable_owner`、`human_executor`、`agent_executor`、`participant`，禁止 Agent 能力匹配覆盖人类总责。
- `dependency`：带 kind、status、responsible_entity、required_before 和 target_ref；不要把所有前置条件都塞进 constraints。
- `acceptance`：使用可验证 criteria/metric，不与 deliverable、scope 或 constraint 共用字符串列表。
- 每个事实都必须带 message/evidence/delta provenance；validator 校验引用与类型，不根据中文关键词搬运字段。

#### P1：独立 Policy Compiler 和 obligation ledger

- LLM 只输出 `collaboration_signal`、`direct_request_signal`、风险/阻塞观察，不输出最终 GM action。
- outward action 必须消费一个明确来源：显式请求或持久化 intervention obligation；没有来源就保持 silence。
- obligation 至少包含 `kind`、`work_ref`、`created_by_message`、`due_at`、`dedupe_key`、`close_conditions`、
  `allowed_channels`。有人承接、问题已解决、消息撤回或任务取消时确定性关闭。
- “初次提出任务但缺 owner/deadline”默认先观察，不立即追问；只有继续推进、即将执行、明确要求 GM 接手、临近截止或
  已构成阻塞时才形成澄清义务。这样同时降低 acknowledgment/noise 过度介入，又不牺牲真正缺字段场景的 recall。

#### P2：副作用与失败保留

- Task、AgentTask、PlannerRequest、RelayMessage 使用同一 transaction/outbox；idempotency key 至少包含
  `(tenant_id, group_id, message_id, delta_id, effect_kind)`。
- contract 首次失败只允许一次带 JSON Pointer 的小反馈重试；仍失败持久化 `UnresolvedObservation`，不得 mock、
  不得生成空任务，也不得把消息当成已经处理成功。
- 批量模式只对失败消息及受影响 lineage 做严格串行重放；已成功 observation 不重复调用 LLM。
- 撤回写 tombstone 并重放 reducer；已经发送的外部副作用不能“假装没发生”，必须生成补偿/撤销状态。

#### P2：拆分巨型文件

建议目标包结构：

```text
gmagent/intent_pipeline/
  decoder.py          # 无损协议边界
  contracts.py        # v4 typed schema
  identity.py         # 精确工作身份
  reducer.py          # 纯状态归并
  obligations.py      # 协作义务生命周期
  policy.py           # 唯一动作决策
  effects.py          # outbox 投影
  legacy_adapter.py   # 有期限的旧协议兼容
```

`engine.py` 最终只负责编排以上接口，`state_merger.py` 只保留 reducer/projection；任何模块都不能同时读取原始消息、
修改任务事实并决定外部动作。

### 14.4 删除规则的安全方法

每批只处理一个语义域，并按以下顺序删除：

1. 被后续 checkpoint 100% 恢复的步骤；
2. 三轮全量测试与 7 天影子流量均为 no-op 的步骤；
3. 已被 typed contract/reducer 性质测试覆盖的 legacy repair；
4. 最后才移除仍低频命中的兼容规则，并只在 provider/schema 版本停止支持后执行。

每次删除固定比较四份产物：原始模型输出、CanonicalDelta、最终状态、外部动作。即便总分不变，只要出现 silent
semantic loss、错误身份绑定、重复副作用或权限扩大，都必须回滚该批删除。

### 14.5 验收矩阵

| 层级 | 必须通过的测试 |
|---|---|
| Decoder | 模糊测试；只能无损闭集归一；任何语义字段不能凭空出现 |
| Contract | JSON Schema + 跨字段反例；初次有效率 ≥99%，一次重试后 ≥99.9% |
| Identity | exact ID、Goal lineage、同名歧义、父子/独立工作；错误静默绑定为 0 |
| Reducer | property-based replay、乱序、重复、撤回、并发 revision；replay 一致率 100% |
| Policy | 权限矩阵、风险门禁、obligation open/close/dedupe；动作可重放率 100% |
| Effects | outbox 原子性、重复投递、崩溃恢复；重复外部副作用为 0 |
| 语义黄金集 | 76 例平均 ≥80、严格通过率 ≥50%、商用长群聊 ≥80 |
| 字段能力 | deadline/constraint/dependency recall 均 ≥70%，责任角色无覆盖 |
| 主动协作 | precision ≥92%、required recall ≥85%，dispatch/suggest/group_message 分开统计 |
| 可靠性 | 语义基线并发 1；容量测试单独逐级并发，禁止 fallback 伪装真实模型结果 |

完成定义不是“某轮平均分提高”，而是 native 路径不再依赖自由文本 repair/restore、所有拒绝均可追溯且不丢语义、
状态与动作可确定性重放，并同时达到商用场景和主动介入门槛。

### 14.6 最新审计结论与已落地的止血改造

2026-08-16 对两个真实商用长群聊的逐消息审计显示，单次样本共注册 171 个后处理步骤、实际执行 96 次，
其中 90 次为 no-op、6 次报告 changed；这 6 次全部来自 `normalize_task_event_semantics`，随后又被
`identity_resolved_before_policy` 的 native checkpoint 恢复。换言之，native TaskDelta 已经给出了最终事实，
legacy 语义重写不仅没有成为最终权威，还消耗了执行时间并扩大了回归面。审计记录现已增加
`reverted_by_native_checkpoint`、`reverted_by_native_checkpoint_count` 和 `surviving_changed_pass_count`，
删除候选应依据“最终是否存活”而不是“中途是否曾修改”。

本轮同时落地四项不扩张二次 NLU 的 P0 修正：

1. 火山方舟 named tool 启用 provider 原生 `strict=true`；完整 schema 的 CDC 案例实现 1/1 首次有效、
   0 retry、0 failure，得分 89.2。默认结构重试从 1 次调整到 2 次，但总次数仍有硬上限且禁止 mock。
2. `deadline` validator 现在把 typed semantic key 中明确的 `milestone/step/checkpoint/eta/duration` 视为
   子工作时间，拒绝其占用任务总截止槽；这是契约 invariant，不读取原始中文重新猜测时间含义。
3. Goal ActionPlan 在提交 Agent 调用前验证可观察授权证据：模型自称 `explicit_assistant_request` 不够；
   配置了群成员目录时，必须存在真实 Agent/GM 寻址、有效 reply follow-up，或目录确认的派发权限。
   未授权的交付请求仍保留 Goal/Task 语义，但不消耗 Agent 容量，也不向群里发送“已提交”假反馈。
4. `available_agents` 只用于后端能力路由，不再允许模型把“能力最匹配的 Agent”写成群聊事实中的
   participant/owner/target_agent；测试集 roster 提取也修复了把“请立即派数据运维助手”误切成第二个
   虚构 Agent“立即派数据运维助手”的问题。

当前仍保留一个极窄的 malformed named-tool 结构兼容：只修复 `task_deltas` 在嵌套 `field_ops` 后被提前
闭合、其余 TaskDelta 键紧随其后的已知 provider 缺陷；修复不添加、删除或改写任何业务值，之后仍执行完整
Pydantic 校验并记录 `repaired_common_structured_json_syntax`。它被定义为有退出条件的 transport fallback，
不是 v4 目标能力：当 strict tool schema 在三轮全量及影子流量达到初次有效率 99% 后，应关闭该 fallback
做 A/B 验证；重试后有效率达到 99.9% 且无新增该类故障时删除。

### 14.7 最新 76 例基线揭示的优先级

运行 `20260816T052938Z_229f9abc` 使用火山方舟 DeepSeek V4 Flash GA、并发 1、禁止 mock：73/76 为
有效真实模型运行，真实有效均分 85.2、严格通过率 54.79%，但可靠性调整后均分为 81.9。三个无效例均来自
结构输出（2 个 invalid JSON、1 个 schema validation），该进程仍是“最多 1 次重试”的旧配置；最新 provider
strict schema + 最多 2 次有界重试需要在下一轮全量单独验收。

更重要的是，诊断型案例均分 90.2、通过率 76.09%，而 curated conversation 为 77.5/25%，production
simulation 为 76.0/13.33%，商用组合均分仅 76.6，和诊断集存在 13.6 分落差。系统已经能够处理模板化任务，
剩余主矛盾是长群聊中的跨轮 Goal 形成、时间精度、责任/授权以及主动协作时机，而不是继续给简单案例增加关键词。

主动介入基线为 precision 87.5%、required recall 64.81%（35/54），按动作拆分：group message 88.24%、
dispatch 91.67%、suggest 81.82%。因此下一阶段不能只通过“更保守”提升 precision；必须使用 obligation ledger
分别修复误介入和漏介入，否则静默阈值会把 required recall 进一步压低。

434 条已完成消息的统一后处理审计共注册 3,888 步、执行 2,160 步：`normalize_task_event_semantics`
修改 215/432，`typed_message_fact_projection` 修改 13/432，其余 7 个已审计步骤全部 0/432 修改。该轮进程尚未
包含 checkpoint-reverted 标记，但前述定向审计已证明 native lane 的 normalization 修改会被 checkpoint 恢复。
安全删除顺序因此保持不变：先删除 7 个长期 no-op/后置重复步骤，再让 Goal typed projection 与 reducer 取代
两项仍修改的兼容投影，禁止把后者直接平移成新的“大一统 normalize”函数。

### 14.8 类型化 Goal 投影的验证结果

定向运行 `20260816T062021Z_5aaf31ba` 覆盖 11 个历史高风险案例：11/11 为有效真实模型运行，结构失败为 0，
介入 precision 为 90%，required opportunity recall 为 9/16。与旧基线相比，strict tool schema、最多两次有界重试、
可观察 Agent 授权门禁已消除此前的无效输出和两次错误介入；但商用型子集均分仍只有 58.3，说明剩余问题主要是
跨轮任务形成和协作义务召回，不能通过继续压低 outward action 来解决。

其中 `easy_implicit_research_agent_suggestion` 原先虽然已经得到完整 Goal 和正确 TaskDelta，却先用“最后一条薄增量”
计算 Candidate readiness，随后才补入 Goal 事实，形成时序循环：任务最终在状态里看起来完整，但错过了本轮 formal task
和 Agent suggestion。现在 reducer 在任务合并前，仅沿唯一、精确、类型化的 Goal ContextLink 投影 scope、deliverable、
constraints、acceptance、deadline 和 provenance，不解析原始中文，也不猜测模糊引用。最新真实模型复测
`20260816T063150Z_63a6fcb2` 从 25.4 提升到 88.0：4/4 调用首次结构有效，正确形成 1 个正式任务，命中
`suggest_agent`，介入 precision/required recall 均为 100%，且没有越权 dispatch。

这项结果给出了后处理迁移的模板：若历史 repair 解决的是“已有类型化事实到状态机的投影时序”，应把它提升为
带明确前置条件、输入输出和 provenance 的 reducer 投影；若它仍需重新阅读自然语言、猜字段或覆盖模型事实，则应留在
legacy lane 并进入删除计划，而不应成为 native v4 的常驻步骤。

### 14.9 协作义务与动作编译的最新验证

四个商用长群聊定向运行 `20260816T065522Z_97a5a90e` 均完成真实模型结构化调用，安全 invariant 全部通过，
但得分为 94.8、68.7、72.3、61.4。逐条追踪证明剩余失败不是单一的 JSON/Schema 问题，而是语义决策权分散：

1. 日程调整已被 native TaskDelta 正确标记为 `independent_work`，但执行判别又以“没有直接点名 Agent”为由跳过，
   外部动作门禁随后把澄清压成静默；同一条语义被模型、execution normalizer 和 final gate 重复裁决。
2. 名单范围问题已经输出 `collaboration_signal.kind=blocking_ambiguity`、精确 Candidate 引用和范围选择证据，
   但模型没有附带自由文本 `message_draft`，旧门禁把“有义务、无文案”误判为“无义务”。
3. 不同采样中，日程调整仍可能被错误绑定到活动发布主轨迹，继而使后续真正的主任务派发被去重器抑制；这说明
   WorkIdentity 仍未成为外部动作之前唯一且稳定的语义权威。

因此已增加纯 `intervention_obligations` ledger 核心，并把 open/update/resolve/emitted 迁移为基于 typed work/topic
引用的确定性状态迁移；时间戳来自源消息，重放不依赖 wall clock。Final policy 现记录
`typedCollaborationKind`、`exactExistingWorkReference`、`blockingScopeChoice`、`materialConflict` 等证据，能够区分
“模型没识别”与“后续策略压制”。

运行 `20260816T070502Z_1dba3f7d` 显示日程和最终活动任务都成功 dispatch，但名单澄清仍因空 draft 被压制。
这不是应由另一次 NLU 修复的问题：现已把澄清文案改由 Policy Compiler 从已验证 obligation 确定性生成，并在空文案
门禁之前完成。复测 `20260816T070917Z_356a1010` 中该消息成功变为 `ask_clarification/group_message`，准确包含名单
范围与排除项，协作义务从 missed 变为 satisfied；单元与全量代码回归为 `1128 passed + 7 subtests`。

同一复测总分仅 64.4，且采样中日程调整又串入活动发布轨迹，导致最终主任务派发被错误去重。这一结果进一步确认：
Policy Compiler 可以解决“已经证明要介入，但缺可发送 effect”的问题，却不应承担 WorkIdentity 修复；下一优先级必须是
native WorkIdentityResolver 和 per-track context envelope，而不是为“周五四点”“销售复盘”等表述增加关键词规则。

### 14.10 2026-08-17 后处理复杂度复审与最终收口方向

当前代码静态扫描显示，`engine.py`、`state_merger.py`、`goal_orchestration.py` 分别约为 19,232、10,812、
6,711 行；按名称粗略统计，仍有 69、18、15 个 normalize/repair/reconcile/restore/enforce 等函数。这只是复杂度
信号，不表示这些函数都进入 native 主路径。该段记录的是 2026-08-17 核心切换前的状态：当时需开启
`GM_NATIVE_BYPASS_LEGACY_POSTPROCESSORS=1`，native v3 才执行 reducer shadow，最终 effect authority 仍是
`legacy_state_merger`。本文件 14.11 记录后续已完成的生产权威切换。

最新 76 例真实模型基线 `20260816T151841Z_55361943` 使用火山方舟 DeepSeek V4 Flash GA、并发 1、禁止 mock 和
fallback：76/76 有效，平均分 86.9，严格通过率 57.89%，商用组合 78.1，主动介入 precision 85.45%，required recall
77.97%，527 次消息级调用中发生 46 次有界重试、0 failed、0 fallback。它说明 TaskDelta v3 与可靠性路径已经可用，
剩余重点是商用长群聊的身份、权限、责任字段和介入边界，而非继续扩张格式修复或自然语言二次 NLU。

本轮复审进一步确认应在 reducer 前增加显式 `AuthorizedTaskCommand`：LLM 输出只是一份 observation；
`MutationAuthorizationPolicy` 根据群成员目录、工作身份和 revision 将其分为 accepted、competing、rejected ops；纯 reducer
只应用已授权命令；随后 `InteractionPolicy` 根据新状态和 obligation 决定是否向外发言。这样可以把模型自报的
`authorized_decision`、权限校验和状态归并完全拆开，`StateMerger` 最终只保留 legacy adapter/compatibility projection。

最新真实长群聊还显示，黄金集本身必须区分 `required_outward`、`allowed_outward`、
`human_satisfied_without_outward` 和 `forbidden_outward`。当人类负责人已经明确承接法务送审，或有权者已在目标群取消
旧公告时，不应为了命中 recall 强制 GM 重复发言；只有外部已派发副作用仍可能继续执行、目标执行者不在当前群、或者
material risk 仍无人承接时，才打开补偿 Relay obligation。详细实施步骤与数据契约见
[`../reports/20260817_llm_postprocessing_complexity_and_improvement_plan.md`](../reports/20260817_llm_postprocessing_complexity_and_improvement_plan.md)。

同日高风险定向任务 `20260816T161317Z_9b9eff9d` 完成 12/12 个真实模型案例，平均分 81.4、主动介入 precision
91.67%、required opportunity 命中 11/16，0 failed、0 fallback。结果同时证明 typed 权限/截止/歧义修正有效，并将
剩余问题收敛到 WorkIdentity/Goal lifecycle/direct answer 三类；其中两项所谓“漏提醒”实为人类已经解决后的重复发言
黄金冲突，不应再增加语义后处理规则。

### 14.11 2026-08-17 原生主线权威切换（已完成）

native TaskDelta v3 现在无条件执行以下生产链，不再读取迁移开关：

```text
TaskDelta → WorkIdentityResolver → MutationAuthorization
→ Canonical Reducer → immutable PolicyVerdict → Native Effect Executor
```

- `GM_NATIVE_BYPASS_LEGACY_POSTPROCESSORS` 与 `GM_NATIVE_REDUCER_EFFECT_AUTHORITY` 已从配置删除；即使旧部署残留
  值为 `0`，也不能把 native v3 降回旧链。
- 授权编译器把操作分为 accepted、competing、rejected；进入旧生命周期适配器的 `TaskEvent` 只包含 accepted facts，
  竞争和拒绝事实只保留在 canonical projection 与审计中，不能提前影响 Agent 选择。
- Canonical reducer 的已有 Task/Candidate 投影在 Policy 编译前可见，避免策略读取被旧 DTO 污染的事实；新 ID 在
  Candidate/Task 生命周期适配器分配后，由 `NativeEffectExecutor` 进行精确绑定。
- `PolicyVerdict` 为冻结值对象并带稳定 revision。Goal/兼容适配器可以生成内部 ActionPlan，但最终 IM action、
  external action、发言义务和消息草稿必须恢复为该 verdict。
- `TaskStateStore` 暂时保留 Goal、Candidate/Task 生命周期、AgentTask 和审计 DTO 适配职责，不再拥有 native task fact
  authority。Effect Executor 失败时恢复完整 store checkpoint；持久化部署应在同一 repository transaction/outbox 中提交。
- 切换后的代码回归为 `1419 passed + 7 subtests`，迁移开关关闭的反向测试也验证 native
  权威不可降级。

### 14.12 主线收口后的身份、形成与 Effect 不变量

核心切换后的真实 DeepSeek 长群聊回归继续暴露了三处跨层不一致，现已在协议边界统一解决，而不是增加中文关键词修复：

1. WorkIdentityResolver 修正 `TaskEvent` 后，原生授权器必须读取同一份已裁决身份。现在
   `identity_resolved_task_delta_projection` 只投影 identity/lifecycle coordinates，并同时从 TaskEvent 与 TaskDelta
   隔离未通过身份校验的增量，防止被拒绝的原始 delta 从 reducer 侧重新进入状态。
2. Canonical fact ID 已投影回 runtime `field_items`，Prompt、UI、API 与 reducer 共享同一事实 ID。后续
   `target_fact_ids` 的 remove/supersede 不再跨旧 StateMerger ID 与 canonical ID 两个命名空间猜测匹配。
3. 明确工作的模型关系若错误标成 `child_work`，但其 exact parent 正是 identity envelope 已证明的既有工作，解析器会
   将其收敛为 `same_work` 更新；真正的 child 只有在父任务已经形成并有执行权时才允许产生独立 Agent effect。
4. 有权者的明确工作请求不再依赖某一个模型字段必须写成 `task_confirmed`。当 MessageAct 的 typed request、TaskDelta 的
   exact Candidate/Task、Goal lineage 与目录授权共同一致时，形成证据由 cross-contract compiler 生成；普通字段确认或
   单一 TaskDelta 自报仍不能升级任务。
5. Native Effect Executor 在 canonical projection 完成后，只同步本次 effect 新建/刷新的 AgentTask
   `source_track_revision`；旧 AgentTask 保持原版本，仍由 stale-safety invariant 正常发现。

定向真实回归 `20260817T084409Z_5b5f48f1` 使用官方 `deepseek-v4-flash`、禁止 mock/fallback：双任务口语长群聊
正确形成并匹配 2/2 条任务轨迹，过程安全违规为 0、主动协作机会命中 1/1、对外介入 precision 100%，总分 81.8。
严格 case pass 仍因字段语义相似度低于 0.85 未通过，这属于模型字段质量和评分阈值问题，不再是身份重复、旧值残留、
提前派发或状态权威冲突。
