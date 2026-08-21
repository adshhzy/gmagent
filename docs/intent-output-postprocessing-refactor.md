# GM Agent 意图输出与后处理重构方案

更新日期：2026-08-16

> 状态：本文件保留早期实测证据与问题定位；当前规范、分阶段迁移顺序和验收指标以
> [`intent-understanding-v4-refactor-plan.md`](./intent-understanding-v4-refactor-plan.md) 为唯一权威来源。
> 两份文件出现统计口径差异时，以后者的当前代码 AST 与最新评测数据为准。

## 1. 结论

当前后处理整体上已经过于复杂，但问题不在于“使用了确定性规则”，而在于四种不同职责被放进了同一条可变流水线：

1. JSON/枚举等协议兼容；
2. 自然语言语义的二次修补；
3. 任务身份解析与状态归并；
4. 权限、主动介入、Agent 派发和出站副作用决策。

`GMAgentEngine._apply_intent_result` 当前会触发约 50 次 repair/restore/normalize/enforce/reconcile 类调用，涉及 47 个不同函数；这些函数在 `engine.py` 内合计约 7,892 行。任务身份和里程碑截止时间规则还存在重复执行。该设计能够覆盖大量历史回归案例，但也带来以下问题：

- 同一模型输出经过多轮隐式改写，难以解释“最终结果为什么与模型输出不同”；
- 规则顺序成为隐藏业务语义，调整一个步骤可能影响远处案例；
- 相同规则重复运行以等待前置规则“补出”数据，实际上形成隐式收敛循环；
- 新版 TaskDelta v3 虽已消除重复事实通道，仍被投影回旧版 `IntentResult` 并继续经过大部分兼容修复；
- 协议错误、语义错误和业务策略拒绝混用“修复”概念，监控无法准确区分模型质量与系统策略；
- 失败时有保留原始输出，但此前缺少逐规则的 changed/no-op 证据，无法安全删除过时规则。

确定性模块不能全部移除。权限、幂等、状态冲突、任务身份、主动介入边界和事务副作用必须由后端控制，不能交给 LLM。改造目标是让规则成为小而明确的状态机和策略编译器，而不是自然语言的第二套解释器。

## 2. 当前实测证据

### 2.1 本轮类型边界改造后的增量结果

火山方舟 `deepseek-v4-flash-ga-260731` 在“企业报表导出”14 条真实长群聊上，原先第 5 条消息连续返回
`TaskDelta.link_type=goal` 和“无 ID 的 candidate”，被结构校验中断，仅得到 24.8 分。改造后：

- TaskDelta 输入边界允许表达精确 Goal 归属，但 Goal 不作为 task reducer 的可写对象；
- adapter 将 Goal 引用投影为精确 ContextLink；
- WorkIdentityResolver 沿 `Goal -> Candidate/Task` 的真实 lineage 绑定；
- 缺少 candidate/task ID 不再触发 JSON Schema 重试，而进入可拒绝的身份解析；
- 同一案例 14/14 条消息完整运行，0 次结构失败、0 次结构重试、0 次 mock，得分 85.8；
- 必须介入的 Agent 派发 recall=100%，介入 precision=100%。

在“语音转写式周报”8 条长群聊上，父子 Goal lineage 使口径提问保持为短生命周期查询，同时将回答中的
typed task facts 回写到主工作 Goal；第一轮由 79.7 提升到 84.1。随后增加以下语义完整性保护：

- `task_projection_requirement`：MessageAct 已确认存在 durable/executable 任务语义时，TaskDelta 不得为空；
- 单消息缺失时只允许一次有界语义重试；批量缺失时触发既有严格串行安全回退；
- 重试前后的 provider call、token、latency 和 `semantic_validation` 均保留，不伪装成首次成功；
- material TaskDelta 的人类贡献者按事件 provenance 加入 participants，不从文本中的人名猜测；
- Prompt 明确 deliverable、acceptance criteria、dependency 和 risk 的正交边界。

语义重试案例能够恢复完整任务和正确 Agent 派发，证明“结构有效但必要任务投影为空”必须视为 semantic
contract failure，而不是让后处理器用关键词创建任务。

使用火山方舟 `deepseek-v4-flash-ga-260731` 对四个代表性案例进行回归：

- 口语化周报；
- 截止期冲突；
- Agent 注册权限求助；
- 企业报表导出故障。

本轮平均分为 84.0。所有需要执行的案例均形成了任务，三个商用长群聊案例均创建了 `ready_to_plan` AgentTask，并保存了能力匹配得到的 `suggested_target_agent`。

逐规则审计共覆盖 40 条消息：

- 两个“复合任务里程碑截止期”重复步骤均为 `0/40` 次修改；
- “独立任务身份”前置步骤为 `1/40` 次修改，后置重复步骤为 `0/40`；
- “独立沟通产物身份”两个步骤均为 `0/40`；
- “缺失 TaskEvent 链接恢复”为 `0/40`；
- 统一任务语义归一化为 `10/40` 次修改，主要是截止时间标准化、参与者补全和 reason code 归一。

这说明统一语义归一层仍有明确价值，而部分重复补丁很可能已经被 TaskDelta v3、WorkIdentityResolver 或新的 Goal 投影替代。不过 40 条消息不足以直接删除历史规则，必须在全量黄金集和影子流量中继续采样。

同一轮出现的结构化错误也说明需要严格分层：

- `dependencies` 与协议枚举 `dependency`：无损词表别名，应在 transport canonicalization 层处理；
- `primary_act=inform` 与 `fact_update`：无损言语动作词表映射，应在协议边界处理；
- `TaskDelta.confidence` 缺失：真正的契约缺失，应严格失败并约束重试，不能由业务规则猜测；
- 未寻址 Agent 却输出 `execute_agent`：字段职责设计导致的语义冲突，应通过下一版契约解耦，而不是继续增加修正规则。

## 3. 目标架构

```mermaid
flowchart LR
    A["IM 消息 / 批次"] --> B["预过滤与路由"]
    B --> C["LLM 语义提取"]
    C --> D["协议边界\nJSON + 无损别名"]
    D --> E["WorkIdentityResolver\n精确身份解析"]
    E --> F["TaskDelta Reducer\n纯函数归并与回放"]
    F --> G["Policy Compiler\n权限/风险/介入/Agent 选择"]
    G --> H["Effect Projector\nTask/AgentTask/Relay/Outbox"]
    H --> I["事务存储与异步执行"]
    D -. "无效契约" .-> R["受限重试/严格串行回退"]
    E -. "身份歧义" .-> Q["保留语义并请求确认"]
```

### 3.1 LLM 只输出观察结果和状态增量

LLM 应负责：

- 当前消息包含哪些原子任务事实；
- 事实是新增、替换、删除还是冲突；
- 指向哪个已知 Goal/Candidate/Task；
- 当前消息是否表达协作需要；
- 当前消息中可观察到的直接寻址证据。

LLM 不应负责：

- 最终 `GM action`；
- 是否允许自动执行；
- 作者是否拥有系统权限；
- 最终选择哪个 Agent；
- 写数据库、发消息或提交执行引擎。

TaskDelta v3 已经完成“任务事实只表达一次”和“模型不输出最终 GM action”的第一步。下一版建议将 `execution_decision.action` 也改成证据型结构，例如：

```json
{
  "direct_request_signal": {
    "request_target": "agent|human_group|unspecified",
    "addressing_basis": "explicit_agent_mention|explicit_assistant_request|group_human_question|none",
    "execution_kind": "query|one_shot|durable|scheduled|task_update|none",
    "requested_effect": "read_only|reversible|privileged|external_side_effect|none",
    "evidence_message_ids": ["m-123"],
    "confidence": 0.94
  }
}
```

后端根据这些正交证据计算 `execute_agent/skip`。这样不会再出现 `action=execute_agent`、`request_target=human_group` 等模型内部字段互相打架的问题。

### 3.2 协议边界只做无损处理

允许的处理：

- 去除 Markdown JSON fence；
- 从 tool call 中提取 arguments；
- `dependencies -> dependency` 等一对一词表别名；
- `inform -> fact_update` 等一对一枚举投影；
- 补充由协议本身可唯一推导的字段，例如标量字段的 conflict key。

禁止的处理：

- 根据关键词创建一个模型没有输出的任务；
- 猜测 owner、deadline、scope 或 acceptance criteria；
- 为了通过校验而把 `execute_agent` 静默降为 `skip`；
- 在身份歧义时选择“最像”的候选任务；
- 删除未通过业务策略的原始语义。

错误分为三类并分别统计：

| 类型 | 示例 | 处理 |
|---|---|---|
| transport | fence、字段单复数、合法枚举别名 | 本地无损规范化，不重试 |
| contract | 缺少必填字段、未知枚举、非法结构 | 约束重试一次；仍失败则严格串行回退 |
| semantic/policy | 身份歧义、无权限、风险过高 | 保留语义，后端产生 clarification/hold/reject verdict |

### 3.3 身份解析必须精确且可拒绝

`WorkIdentityResolver` 只使用以下依据：

1. 精确 ID；
2. 当前线程或 reply 链；
3. 标题/语义键的唯一精确命中；
4. 明确的 Goal -> Candidate -> Task lineage。

模型可以在输入契约中使用 `link_type=goal` 表达语义归属。该引用必须是状态摘要中存在的精确 Goal ID；
identity resolver 只沿 Goal 已保存的 `task_refs` 绑定 Candidate/Task。它不会把 Goal ID 写进 Task 主键，
也不会用标题相似度猜测 lineage。没有 lineage 且没有任务形成信号的 Goal 增量继续留在 Goal lane，不会创建
“未命名任务”。

当存在两个同等候选时返回 `ambiguous`，不得用关键词相似度直接提交到其中一个。原始 TaskDelta 进入待解析队列，GM Agent 可向群里提出最小澄清问题，因此“驳回”不等于丢失消息语义。

### 3.4 Reducer 是唯一状态合并器

Reducer 应是纯函数：

```text
NewState, ChangeSet = reduce(PreviousState, CanonicalTaskDelta)
```

必须满足：

- 同一输入回放结果一致；
- 同一 idempotency key 重放不产生重复事实；
- 标量冲突显式保留，不靠最后写入者覆盖；
- 列表事实按 semantic key 去重；
- supersede/remove 有目标事实或冲突组；
- 每个状态字段能追溯到 message id、LLM call id 和 delta id。

Goal 中已积累的事实升级为 durable Task 时，不应让模型重新复述整段历史。建议让 MessageAct fact 带可选的 canonical task field，Task 形成时由 reducer 直接进行无损投影；模型仅补充本轮新增事实。

### 3.5 Policy Compiler 是唯一动作权威

输入为规范化状态、作者权限、群策略、Agent 能力和风险等级；输出为不可变的 `PolicyVerdict`：

```json
{
  "action": "silence|answer|ask_clarification|suggest_agent_task|create_agent_task|update_task",
  "authorized": true,
  "external_action": "none|group_message|private_message|dispatch_agent",
  "reason_codes": [],
  "selected_agent": null,
  "requires_planning": true,
  "risk_gate": "passed"
}
```

对于 v3 调用，数据库与 WebUI 中不再同时显示“model action”和“effective action”两个竞争来源。模型只有 observation，最终 action 只有 policy verdict 一个来源。

### 3.6 副作用投影必须原子、幂等

一次决策中的以下变化应在同一事务或同一 outbox 提交中完成：

- Task/Candidate/Goal 状态；
- AgentTask 创建或更新；
- 任务拆解请求；
- IM Relay 出站消息；
- 审计事件。

建议幂等键：

```text
group_id + message_id + policy_verdict_revision + effect_type
```

若数据库提交成功但 Relay 发送失败，由 outbox 重试；若模型调用成功但事务失败，重放同一 delta，不重新询问模型。

## 4. 后处理精简方案

### 4.1 建立显式规则注册表

每个仍需保留的后处理器必须声明：

```python
PostprocessorSpec(
    name="normalize_task_deadline",
    layer="semantic_projection",
    contract_versions={"2.0"},
    idempotent=True,
    convergence_group=None,
    owner="intent-platform",
    removal_condition="v2 traffic == 0",
)
```

每次运行记录：是否命中、是否修改、修改字段、耗时、来源消息和 normalization code。禁止匿名 lambda 内增加不可审计的业务推断。

### 4.2 v3 白名单，v2 隔离

Native v3 路径只允许：

1. transport canonicalization；
2. contract validation；
3. WorkIdentityResolver；
4. TaskDelta reducer；
5. Policy compiler；
6. effect projector。

现有 `_repair_*`、`_restore_*` 规则默认只进入 `legacy_compatibility` 路径。若某条规则仍对 v3 必需，应将其语义提升为 reducer invariant 或 policy rule，而不是继续以“repair”形式调用。

### 4.3 重复步骤改为显式收敛组

确实依赖链接恢复的身份或截止期处理，可进入最多两轮的 convergence group：

```text
resolve identity -> recover links -> normalize facts
```

第一轮和第二轮都记录状态 hash：

- 第一轮无变化：立即停止；
- 第二轮无变化：正常收敛；
- 第二轮仍变化：标记 non-idempotent defect，不再无限追加规则；
- 同一处理器在相同输入上产生不同结果：测试失败。

### 4.4 删除规则的证据标准

规则满足以下条件后才删除：

- 新版 76 例全量黄金集上连续三轮为 no-op；
- 至少 7 天影子流量为 no-op，或仅命中已经停用的 v2 契约；
- 删除后 reducer replay 100% 一致；
- 真实长群聊分数、任务形成率和主动介入指标无显著下降；
- 没有改变权限/风险/幂等安全测试。

重复规则优先级：

1. 后置 `explicit_independent_work_identity`；
2. 两个 `distinct_communication_artifact_identity` 中的后置步骤；
3. 三轮里程碑 deadline refinement 合并为一个收敛组；
4. 被 WorkIdentityResolver 完全覆盖的标题/关键词身份修复；
5. 仅为旧版重复字段通道服务的 field mutation 修复。

## 5. Prompt 与 Schema 改造

### 5.1 Prompt 保持稳定前缀

固定顺序：

1. 系统职责与信任边界；
2. TaskDelta schema 说明；
3. 身份、生命周期、协作和直接请求规则；
4. 群成员和 Agent 能力；
5. 当前状态摘要；
6. 最近消息；
7. 当前消息。

系统指令、schema 和群成员尽量保持在前部稳定，动态消息放后部，以利于 provider prompt cache。时间戳、动态生成时间和无关元数据不得进入稳定前缀。

### 5.2 字段正交化

- `task_deltas`：只表达状态事实；
- `collaboration_signal`：只表达是否存在需要协作的现象；
- `direct_request_signal`：只表达当前消息的寻址和执行请求证据；
- 后端权限与群策略：决定最终动作；
- Agent 能力解析器：决定建议或分配对象。

Prompt 不再要求模型为了“整体字段一致”修改另外一个投影，而是强调三个投影可以同时独立成立。

### 5.3 少量对照示例

保留覆盖边界的短例子，而不是堆积大量业务关键词：

- 群里普通提问：Goal/Task 可为空，request target 为 human group；
- 明确请助手查询：直接请求证据为 Agent，但不一定形成 durable Task；
- 有权者自然确认完整任务、未指定 Agent：TaskDelta 成立，后端自主选择 Agent；
- 多人聊天中补充约束：只更新既有轨道，不新建任务；
- 两个独立交付物同一句出现：输出两个 delta；
- 身份歧义：保留两个 context link，不猜 link id。

## 6. 迁移步骤

### 阶段 A：可观测化（已开始）

- 保存 `postprocessor_audit` 和 `postprocessor_summary`；
- 区分 `transport_canonicalizations`、`schema_repairs`、`semantic_normalizations`；
- 保存每条流水线的调用、重试和 attempt provenance；
- WebUI/报告展示模型请求数与真实 provider 请求数。

### 阶段 B：v3 状态内核

- MessageAct fact 增加 canonical task field；
- TaskDelta 输入层已支持精确 Goal lineage，WorkIdentityResolver 已支持沿精确 `task_refs` 绑定；
- Goal 子查询已保存 `parent_goal_id`，回答中的 typed task facts 可无损回写主 Goal；
- 已增加 required task projection 语义完整性校验及一次有界重试；
- native v3 直接进入 identity resolver + reducer；
- reducer 产出 ChangeSet，再适配旧 UI DTO；
- 旧 `IntentResult` 仅作为 v2 兼容输入，不再作为核心状态协议。

### 阶段 C：动作与副作用收口

- 用 observation 型 direct request signal 替代模型 action；
- Policy Compiler 成为唯一动作权威；
- Agent 能力选择结果写入 assignment provenance；
- Task、AgentTask、执行图请求和 Relay 使用事务 outbox。

### 阶段 D：规则下线

- 全量采集每条规则 changed/no-op；
- 建立 v2/v3 命中率与删除候选报告；
- 合并重复收敛步骤；
- 移除 v3 路径中的文本关键词修复；
- v2 流量归零后删除 legacy compatibility lane。

## 7. 验收指标

### 协议与可靠性

- 首次 schema 校验通过率不低于 99%；
- 一次受限重试后通过率不低于 99.9%；
- 无损词表别名不得触发 LLM 重试；
- native v3 的静默语义丢弃为 0；
- reducer 同输入回放一致率 100%；
- native v3 的最终动作来源 100% 为 deterministic policy。

### 商用品质

- 76 例全量集平均分不低于 80；
- 严格通过率不低于 50%；
- 真实长群聊子集平均分不低于 80；
- deadline/constraint/dependency 等关键字段召回率不低于 70%；
- 主动介入 precision 不低于 92%；
- 必须介入场景 recall 不低于 85%；
- 闲聊和已解决场景不得因任务关键词而过度介入。

### 复杂度

- native v3 业务路径不调用 legacy `_repair_*`；
- 每条保留规则都有 owner、层级、命中率和移除条件；
- 重复收敛组最多两轮；
- 后处理造成的 changed paths 均可追溯；
- 连续三轮全量 no-op 的兼容规则必须进入删除评审。

## 8. 不建议采用的替代方案

### 让 LLM 直接输出最终合并状态

不建议。它会扩大输出 token，重复历史状态，并使并发、撤回、权限、幂等和冲突解决变得不可控。LLM 应输出 delta，后端 reducer 合并状态。

### 删除所有规则，完全信任 structured output

不建议。Structured output 只保证 JSON 形状，不能保证权限、事实归属、并发顺序和业务风险。应删除的是自然语言二次猜测和重复兼容补丁，不是确定性状态机。

### 继续为每个失败案例增加关键词规则

不建议。新增案例优先用于修正契约职责、Prompt 边界、身份解析或 policy invariant。只有能够被形式化、与自然语言领域无关且有明确安全边界的规则才进入核心系统。
