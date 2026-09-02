# GM Agent V7 原生意图合同架构

## 1. 目标与架构原则

V7 解决 V6.14 中“LLM 先输出旧字段，V2 再叠加解释，最后由投影/协调规则修正语义”的双重权威问题。V7.1 由独立合同 LLM 输出任务事实；V7.2 候选把工作身份和任务事实合并为一次原生语义观察，确定性代码只做引用校验、显式操作归约和副作用授权。

核心约束：

- LLM 直接决定自然语言事实属于 objective、deliverable、requirement、prerequisite、risk 等哪个类型；
- reducer 不读取自然语言，也不重分类、合并或补写事实；
- Action Arbiter 决定是否参与、回复、建议、创建或执行，但不能改写 V7 事实；
- Validator 只校验身份、权限、能力、版本、并发和副作用合法性；
- V1/V2 旧字段不能参与 V7 状态计算；旧 UI/Planner 只接收单向兼容视图；
- 无法唯一分类的事实由 LLM 输出 `unresolved` 及最小澄清问题，不由后处理猜测。

## 2. 主处理链

```mermaid
flowchart LR
    M[IM message/micro-batch] --> R[Cost Router + Context Retrieval]
    R --> S[V7.2 Native Semantic Observer LLM]
    S -->|message acts + work identity + native facts| V[Schema + reference validation]
    S -->|invalid batch item| F[Strict per-message LLM retry]
    F --> V
    V --> D[Pure deterministic reducer preview]
    D --> A[Action Arbiter LLM]
    A --> P[Finite protocol validation]
    P --> E[Effect Executor]
    E -->|accepted effect only| K[Commit native contract state]
    D --> L[One-way legacy view]
    L --> P
```

V7.2 的关键变化不是简单把“三阶段”压成与 V6 相同的“两阶段”，而是让第一阶段原生地产生工作身份和同证据任务事实；V6 的第一阶段输出旧 Delta，后续还要另一个语义层解释合同。V7.2 不再调用独立 Contract Compiler，身份与事实也不能跨调用错配。Arbiter 仍只负责动作，不能改写事实。

V7.1 的类型化触发与批调度仍保留在可回退基线，但 V7.2 正常链不再需要它决定何时调用第二个事实模型。批量消息由统一 Observer 一次处理；某个返回项失败时只对对应消息做严格串行 LLM 重试，不用旧字段或规则补语义。

## 3. 原生事实协议

事实类型定义在 `gmagent/domain_contracts/task_contract_v7.py`：

- 核心：`title`、`objective`、可多值 `deliverable`、`deadline`、`priority`；
- 责任：`accountable_owner`、`execution_owner`、`participant`、`reviewer`、`approver`、`delivery_recipient`；
- 工作内容：`scope`、`input`、`execution_step`；
- 条件：`requirement`、`prerequisite`、`risk`；
- 暂不确定：`unresolved`。

所有正文统一使用 `value`，减少模型在 `statement/condition/scenario` 同义字段间产生的结构波动。限定字段仍由类型强制：例如 requirement 必须有 `applies_at`，prerequisite 必须有 `needed_before`，risk 不能携带二者。

V7.2 Provider 契约把类型入口进一步收紧：

- `title/objective/accountable_owner/execution_owner/deadline/priority`：合同上的直接唯一槽位；
- `facts`：只容纳 deliverable/participant/reviewer/approver/delivery_recipient/scope/input/execution_step/unresolved；
- `risks/prerequisites/requirements`：三个互斥专属通道；
- `supersede_facts`：必须引用当前精确 `target_fact_id` 并给出新类型事实；
- `remove_facts`：必须引用当前精确事实及撤销证据。

生命周期由单一 `lifecycle_commitment` 枚举表达，例如仅材料更新、仅确认任务、确认并补期限、明确开始、明确 Agent 交接或人类承接。程序只做固定映射，从结构上消除 `task_proposed + agent_handoff` 等非法组合，不读取消息文本。该契约仍受 DeepSeek 对嵌套工具 Schema 的遵循波动影响，详见第 8 节门禁结论。

## 4. Prompt 设计

V7.2 静态 Prompt 位于 `gmagent/intent_v7/unified_prompt.py`，置于请求稳定前缀以支持 Provider prompt cache。动态输入只包含：

- 当前消息和必要的原始证据消息；
- 相关工作项的 `current_native_contracts`；
- 群成员目录中的稳定可引用名称。

Prompt 使用“职责边界 + 工作身份 + 单选生命周期承诺 + 原子事实定义 + 分类检查”。它明确禁止输出动作或按常识补事实。DeepSeek 思考模式关闭；批结果失败后按消息有界重试。传输层只修复 JSON 标点、补空数组或提升误嵌套的顶层通道，不改事实分类、生命周期或动作。

## 5. Reducer、状态与兼容

`intent_v7/reducer.py` 是纯函数：相同旧状态和操作得到相同 hash。它只实现 set/add/supersede/remove，保留 revision、稳定 fact ID、操作 ID 和精简审计信息。

`RuntimeStateStore.native_task_contracts` 是 V7 事实真相源，`native_task_contract_aliases` 绑定临时 intent ref 与正式 candidate/task ref。只有 ActionPlan effect 被接受后才提交预演状态，避免被拒绝动作污染持久状态。

`intent_v7/legacy_view.py` 将原生状态差异单向投影成旧 `TaskFieldOperation`，供现有 Planner、Dispatcher 和 WebUI 过渡使用。该投影不读取旧状态，输出也不能回灌 V7；`unresolved` 不会伪装为可执行旧字段。

## 6. 失败语义与观测

统一观察输出无效时：

- 不使用 Semantic Observer 的旧 field_ops 作为事实回退；
- 不运行文本清洗规则补全或改类；
- 记录首轮无效项、按消息恢复项、未恢复项、Provider 请求次数和传输修复；
- 保留原始消息与身份观察，等待重试或后续澄清，不把未验证事实提交为正式合同。

关键观测字段包括 `task_contract_state_authority=llm_native_v7`、`semantic_postprocess_mutation_count=0`、`legacy_contract_fallback_used=false`、reducer replay hash、token/cache 和分阶段时延。

V7.2 记录 `unified_provider_call_count`、`serial_fallback_count`、`initial_invalid_message_count`、`recovered_message_count`、`unresolved_message_count` 和 `intentPipelineRelease=7.2`。`task_contract_compiler_calls=0` 是预期架构结果，不表示跳过事实理解。

## 7. 版本与回退

- 默认：`GM_AGENT_INTENT_PIPELINE_VERSION=7`；
- 就地事故回退：`6` 或 `6.5`，使用 V6.14 行为；
- 旧版隔离回退：`5` 或 `4`；
- 集群内 API 和所有 worker 必须使用同一版本，切换后全部重启。

V7 源码位于独立 Git worktree `gmagent-v7-native`。当前 V7.2 候选分支为 `codex/v72-unified-native-observer-20260902`；正式行为回退基线仍是 `baseline/v7.1-trigger-batch-20260902`，V6.14 基线为 `baseline/v6.14-orthogonal-contract-20260901`。

## 8. V7.2 阶段门禁结论

V7.2 已实现一次 Native Observer + 按需 Action Arbiter，独立合同编译调用从同四例 V7.1 的 36 次降为 0，Provider 请求从 94 降为 61，输入 token 从 740,798 降为 499,334，P50 从 5,792 ms 降为 3,437 ms。误介入从 1 次降为 0。

但最终四例门禁只有 2/4 模型运行有效，商用通过从 V7.1 的 2/4 降为 1/4；DeepSeek 两次未遵守嵌套事实通道，导致未恢复项。因此 V7.2 当前只作为架构候选保存，不替代 V7.1 行为基线，也未运行全量集。完整报告见 `reports/20260902_v72_unified_native_observer_comparison.md`。
