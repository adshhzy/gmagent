# GM Agent V7 原生意图合同架构

## 1. 目标与原则

V7 用单一原生语义权威替代 V6 中“旧 Delta → 二次合同解释 → 规则修正”的链路。V7.3 由 Native Semantic Observer 同时输出消息行为、工作身份、生命周期信号和任务事实；确定性代码只做机械投影、引用校验、状态归约和副作用授权。

核心原则：

- LLM 直接判断自然语言事实属于 objective、deliverable、requirement、prerequisite、risk 等哪个通道；
- Provider Schema 让互斥语义通过不同字段表达，减少“结构合法但语义冲突”的组合；
- reducer 不读取自然语言，不重分类、合并或补写事实；
- Action Arbiter 独立决定是否参与、回复、建议或执行，不能改写任务事实；
- Validator 只拒绝身份、权限、能力、版本、并发和副作用层面的非法组合；
- V1/V2 旧字段不能回流到 V7 真相源；旧 UI、Planner 和 Dispatcher 只读取单向兼容视图；
- 无法可靠归类的内容进入 `classification_ambiguities`，由 LLM 给出候选通道和最小澄清问题。

## 2. 主处理链

```mermaid
flowchart LR
    M[IM message / micro-batch] --> R[Cost Router + Context Retrieval]
    R --> S[V7.3 Native Semantic Observer LLM]
    S -->|acts + identity + typed fact channels| V[Schema + reference validation]
    S -->|invalid batch item| F[Strict per-message LLM retry]
    F --> V
    V --> D[Pure reducer preview]
    D --> A[Action Arbiter LLM]
    A --> P[Typed affordance scope + finite protocol validation]
    P --> E[Effect Executor]
    E -->|accepted effect only| K[Commit native contract state]
    D --> L[One-way legacy view]
    L --> P
```

V7.3 正常路径仍是两类语义调用：一次 Native Observer，必要时一次 Action Arbiter。它不同于 V6 的本质在于第一阶段已经原生地产生工作身份和任务合同，不再调用独立 Contract Compiler，也不存在旧字段和新合同两个事实权威。批量返回中只有个别消息失败时，系统只对该消息做严格串行 LLM 重试。

## 3. V7.3 Provider 合同

领域事实定义在 `gmagent/domain_contracts/task_contract_v7.py`，Provider 入口定义在 `gmagent/intent_v7/unified_schema.py`。

V7.3 删除了通用 `facts` 和 `supersede_facts` 联合，改成命名通道：

- 标量：`title`、`objective`、`accountable_owner`、`execution_owner`、`deadline`、`priority`；
- 简单集合：`deliverables`、`participants`、`reviewers`、`approvers`、`delivery_recipients`、`inputs`；
- 类型化集合：`scopes {fact, mode}`、`execution_steps {action, order}`；
- 条件通道：`requirements {fact, applies_at}`、`prerequisites {fact, needed_before}`、`risks {fact}`；
- 不确定分类：`classification_ambiguities {fact, candidate_channels, clarification_question}`；
- 删除或替换：旧事实使用 `remove_fact_ids` 精确引用；替换由删除旧 ID 加向对应命名通道写入新事实组成。

Provider 使用适合模型表达的 `fact` / `action` 字段，`unified_contract_projection.py` 再机械映射为领域对象的 `value`。这个投影不判断语义。

生命周期继续由单一 `lifecycle_commitment` 表达。V7.3 同时输出两个只读语义信号：

- `reference_resolution`：当前指代是否唯一、歧义或未解析；
- `human_followup_state`：人类承诺是否尚未开始、正在处理、已完成或已被放弃。

这些信号会进入 Action Arbiter，但本身不是动作命令。

## 4. Prompt 与缓存设计

静态 Prompt 位于 `gmagent/intent_v7/unified_prompt.py`，稳定地放在请求前缀，以提高 Provider prompt-cache 命中。动态输入只包含：

- 当前消息和必要的原始证据消息；
- 相关工作项及其 `current_native_contracts`；
- 群成员目录中的稳定可引用名称。

Prompt 按“职责边界 → 工作身份 → 生命周期 → 命名事实通道 → 分类自检”的顺序组织。它明确禁止输出动作、凭常识补事实或把事实塞入相近但错误的通道。DeepSeek 思考模式关闭。

传输层只允许语法级修复：JSON 标点修复、缺失空通道补默认值、唯一可判断的顶层字段提升，以及移除误复制到已有事件上的空 `parent_work_ref`。它不能选择冲突值、改变生命周期、重分类事实或修改动作。

## 5. Action Arbiter 与主动协作边界

Action Arbiter 是动作语义的唯一权威。V7.3 新增的是生成前的类型化 affordance scope，而不是生成后的规则改写：

- 用户明确 `requested_service=agent_recommendation` 时允许建议 Agent；
- 自主的成熟无人承接建议仅在 `delivery_coverage=uncovered` 时允许；
- `partially_covered` 和 `integration_uncovered` 表示人类仍在协作窗口，Schema 不向模型暴露自主 `suggest_agent_task`；
- 修订调用只能继续收窄首轮 Schema，不能重新引入已被上游禁止的动作；
- `integration_uncovered` 说明精确的下一交付无人收口，历史任务 owner 或叶子贡献者不能被当成该交付的执行覆盖；有权者明确继续/无需等待时，空动作会被协议一致性校验拒绝并交回同一个 Arbiter 有界重试。

实现被拆分为小模块：`action_suggestion_scope.py` 只管理建议动作的可表达条件，`action_executor_facts.py` 只投影执行者事实。旧 V6 路径不受 V7 专用建议门影响。

## 6. Reducer、状态与兼容

`intent_v7/reducer.py` 是纯函数：相同旧状态和操作产生相同 hash。它只实现 set/add/remove，保留 revision、稳定 fact ID、操作 ID 和精简审计信息。

`RuntimeStateStore.native_task_contracts` 是 V7 事实真相源，`native_task_contract_aliases` 绑定临时 intent ref 与正式 candidate/task ref。只有 ActionPlan effect 被接受后才提交预演状态，避免被拒绝动作污染持久状态。

`intent_v7/legacy_view.py` 将原生状态差异单向投影成旧 `TaskFieldOperation`，供现有 Planner、Dispatcher 和 WebUI 过渡使用。该视图不能回灌 V7；分类歧义不会伪装成可执行旧字段。

## 7. 失败语义与观测

统一观察输出无效时：

- 不使用旧 field_ops 或文本规则补全语义；
- 记录首轮无效项，并只对失败消息做串行恢复；
- 恢复仍失败时保留原始消息和诊断，不提交未验证事实；
- Action 协议拒绝后最多执行一次受同一 scoped schema 限制的修订。

关键观测字段包括 `task_contract_state_authority=llm_native_v7`、`semantic_postprocess_mutation_count=0`、`legacy_contract_fallback_used=false`、`unified_provider_call_count`、`serial_fallback_count`、`initial_invalid_message_count`、`recovered_message_count`、`unresolved_message_count`、token/cache 和分阶段时延。`task_contract_compiler_calls=0` 是预期结果，不表示跳过事实理解。

## 8. 版本、回退与阶段结论

- 默认候选：`GM_AGENT_INTENT_PIPELINE_VERSION=7`，发布标识 `7.3`；
- 就地回退：`6` 或 `6.5`；隔离旧版：`5` 或 `4`；
- 集群中的 API 与 worker 必须使用同一版本，切换后全部重启；
- V7.3 工作分支：`codex/v73-typed-native-channels-20260902`；
- 正式行为回退基线仍为 `baseline/v7.1-trigger-batch-20260902`，V6.14 为 `baseline/v6.14-orthogonal-contract-20260901`。

固定 12 例代表集上，V7.3（提交 `fa6b61e` 时的完整运行）达到 12/12 有效、均分 82.0、商用通过率 66.67%、必需机会召回 6/6、有益机会召回 3/3、主动介入精确率 81.82%。相较同集 V7.1，Provider 请求减少 35.83%、输入 token 减少 35.82%、输出 token 减少 25.93%、P50 减少 48.27%。任务事实宏 F1 为 0.4866，仍低于 V7.1 的约 0.6227，requirement/risk 分类质量是下一阶段重点。

随后对当前 HEAD 增加类型化主动协作边界。最终“长期研究建议 + 支付恢复”联合真实模型门禁为 2/2 有效，必需机会 1/1、有益机会 1/1、主动介入精确率 100%，无非预期介入、串行语义回退或未解析消息。由于当前 HEAD 没有再次运行完整 12 例，不能把这个两例结果外推为完整集指标；V7.3 仍是架构阶段候选，而非已替代 V7.1 的正式行为最佳。

## 9. 与 V6.14 同口径比较

V6 的正式架构对照基线为 `baseline/v6.14-orthogonal-contract-20260901`。从其 15 例×2轮保存结果中抽取与 V7.3 完全相同的 12 个 case_id 后，得到 V6.14 24 次、V7.3 12 次有效运行。两者重复数不同，因此总 Token 和总请求不可直接比较，以下使用每案例运行的归一值。

| 指标 | V6.14 | V7.3 固定 12 例 |
|---|---:|---:|
| 平均分 | 82.1 | 82.0 |
| 严格黄金通过率 | 25.00% | 0% |
| 商用通过率 | 70.83% | 66.67% |
| 必需机会召回 | 12/12 | 6/6 |
| 有益机会召回 | 1/6 | 3/3 |
| 主动介入精确率 | 86.67% | 81.82% |
| Provider 请求/案例 | 14.83 | 12.83 |
| 输入 Token/案例 | 135,437 | 104,423 |
| 输出 Token/案例 | 5,307 | 4,440 |
| P50 / P95 | 3,239 / 9,545 ms | 2,869 / 8,409 ms |
| 原生事实 Macro F1 | 41.98% | 48.66% |
| 跨字段语义重叠/任务 | 0.3571 | 0 |

V7.3 相对 V6.14 每例 Provider 请求下降 13.5%、输入 Token 下降 22.9%、输出 Token 下降 16.3%、P50/P95 分别下降 11.4%/11.9%，且完全消除跨字段重叠；但商用通过率下降 4.16pp、严格通过率下降 25pp，requirements F1 从 53.32% 降到 33.85%。所以 V7.3 已在架构、成本、前置条件和有益协作召回上胜出，尚未在整体行为与要求提取上全面超过 V6.14。

完整数据和限制见 `reports/20260902_v73_typed_native_channels_evaluation.md`。
