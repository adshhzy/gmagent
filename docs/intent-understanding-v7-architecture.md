# GM Agent V7 原生意图合同架构

## 1. 目标与架构原则

V7 解决 V6.14 中“LLM 先输出旧字段，V2 再叠加解释，最后由投影/协调规则修正语义”的双重权威问题。任务事实现在由一个专门的 LLM 合同阶段直接输出，确定性代码只做引用校验、显式操作归约和副作用授权。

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
    R --> S[Semantic Observer LLM]
    S -->|message acts, work identity, boundaries| T[Typed trigger + batch schedule]
    T -->|material fact change| C[Native Contract LLM]
    T -->|control-only or safe intermediate update| A
    C -->|typed fact operations| V[Reference + schema validation]
    V --> D[Pure deterministic reducer preview]
    D --> A[Action Arbiter LLM]
    A --> P[Finite protocol validation]
    P --> E[Effect Executor]
    E -->|accepted effect only| K[Commit native contract state]
    D --> L[One-way legacy view]
    L --> P
```

顺序上的关键变化是 Native Contract 位于 Action Arbiter 前。Arbiter 因而能看到事实完整性和 `unresolved`，再决定静默、回答、澄清、建议或执行。人类对即时反馈更敏感的场景仍可由 cost gate 跳过无必要阶段；持久任务则必须先形成可靠合同。

V7.1 在该顺序内增加纯类型化触发门控。已有原生状态时，只有 lifecycle/confirm 信号而没有 `field_ops` 的消息不再调用合同 LLM；没有 V7 状态的迁移任务仍在确认/交接边界完成一次引导编译。微批中，同一稳定 work ref 下、尚未进入正式 Task 生命周期、没有问答或启动信号的中间规格更新，可以延迟到该批最后一条相关消息统一解释。最后一次调用读取批内全部原始消息，语义仍由 LLM 决定；调度器不读取消息文本，也不修改事实类型。

## 3. 原生事实协议

事实类型定义在 `gmagent/domain_contracts/task_contract_v7.py`：

- 核心：`title`、`objective`、可多值 `deliverable`、`deadline`、`priority`；
- 责任：`accountable_owner`、`execution_owner`、`participant`、`reviewer`、`approver`、`delivery_recipient`；
- 工作内容：`scope`、`input`、`execution_step`；
- 条件：`requirement`、`prerequisite`、`risk`；
- 暂不确定：`unresolved`。

所有正文统一使用 `value`，减少模型在 `statement/condition/scenario` 同义字段间产生的结构波动。限定字段仍由类型强制：例如 requirement 必须有 `applies_at`，prerequisite 必须有 `needed_before`，risk 不能携带二者。

操作协议定义在 `task_contract_v7_operations.py`，输出按合法形状分组：

- `scalar_facts`：title/objective/owner/deadline/priority 的唯一同名槽位，结构上不能重复；
- `facts`：集合事实的 discriminated union，无独立动词可与类型冲突；
- `supersede_facts`：必须引用当前精确 `target_fact_id` 并给出新类型事实；
- `remove_facts`：必须引用当前精确事实及撤销证据。

因此“add title”“set risk”、同一轮两个 deadline 以及模型篡改 formation boundary 在 Provider JSON 中均不可构造，而不是由后处理修正。boundary 由上游可信工作观察机械注入，不要求模型复述。

## 4. Prompt 设计

静态 Prompt 位于 `gmagent/intent_v7/prompt.py`，置于请求稳定前缀以支持 Provider prompt cache。动态输入只包含：

- 当前消息和必要的原始证据消息；
- Semantic Observer 已确认的 delta index、work identity 与 formation boundary；
- 相关工作项的 `current_native_contracts`；
- 群成员目录中的稳定可引用名称。

Prompt 使用“权限边界 + 原子事实定义 + 最小对比 + 分类检查 + 固定输出骨架”。它明确禁止读取 V1/V2 兼容字段、输出动作或按常识补事实。DeepSeek 思考模式关闭；最多一次结构化重试。传输层只去除代码围栏/工具包装，不改任何业务字段。

## 5. Reducer、状态与兼容

`intent_v7/reducer.py` 是纯函数：相同旧状态和操作得到相同 hash。它只实现 set/add/supersede/remove，保留 revision、稳定 fact ID、操作 ID 和精简审计信息。

`RuntimeStateStore.native_task_contracts` 是 V7 事实真相源，`native_task_contract_aliases` 绑定临时 intent ref 与正式 candidate/task ref。只有 ActionPlan effect 被接受后才提交预演状态，避免被拒绝动作污染持久状态。

`intent_v7/legacy_view.py` 将原生状态差异单向投影成旧 `TaskFieldOperation`，供现有 Planner、Dispatcher 和 WebUI 过渡使用。该投影不读取旧状态，输出也不能回灌 V7；`unresolved` 不会伪装为可执行旧字段。

## 6. 失败语义与观测

合同输出无效时：

- 不使用 Semantic Observer 的旧 field_ops 作为事实回退；
- 不运行文本清洗规则补全或改类；
- 记录 `task_contract_compiler_error`、结构首轮/有界成功率和 Provider 请求次数；
- 保留原始消息与身份观察，等待重试或后续澄清，不把未验证事实提交为正式合同。

关键观测字段包括 `task_contract_state_authority=llm_native_v7`、`semantic_postprocess_mutation_count=0`、`legacy_contract_fallback_used=false`、reducer replay hash、token/cache 和分阶段时延。

V7.1 额外记录 `native_contract_trigger`、`native_contract_trigger_policy`、`task_contract_compiler_deferred_delta_count`、批返回的 `contract_batch_schedule` 以及 `intentPipelineRelease=7.1`。这样可以区分没有任务事实、纯控制信号、重复边界和批内延迟，不再把“没调用合同 LLM”误判成异常。

## 7. 版本与回退

- 默认：`GM_AGENT_INTENT_PIPELINE_VERSION=7`；
- 就地事故回退：`6` 或 `6.5`，使用 V6.14 行为；
- 旧版隔离回退：`5` 或 `4`；
- 集群内 API 和所有 worker 必须使用同一版本，切换后全部重启。

V7 源码位于独立 Git worktree `gmagent-v7-native` 和分支 `codex/v7-native-intent-20260901`。V6.14 已由分支与 `baseline/v6.14-orthogonal-contract-20260901` 标签保存，不需要混放复制源码来实现回退。
