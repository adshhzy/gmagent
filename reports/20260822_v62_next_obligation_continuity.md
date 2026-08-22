# V6.2 下一轮：执行义务连续性实验

日期：2026-08-22

模型：`volcengine:deepseek-v4-flash-ga-260731`（真实调用，mock/fallback 关闭）

候选分支：`codex/v62-coverage-handoff-20260822`

历史最佳：`snapshot/v62-active-calibration-best-20260822`（`828c84e`）

## 结论

本轮解决了一个真实架构缺陷：LLM 已提出持久派发，但协议因当前边界暂未齐全而拒绝后，原执行语义会在下一条消息前丢失。新实现把这种临时拒绝投影为类型化义务，并在同一工作补齐边界后重新向 LLM 暴露合法动作。

修复在权限 403 案例中稳定地把必需派发从漏报变为 `pah_010` 成功派发；动态 Schema 也消除了持久任务误填 `instruction` 引起的无谓复议。代码测试与结构化可靠性均通过。

但两次固定 27 例全量结果均未超过历史最佳，主动介入行为方差仍大，因此本候选**不晋级、不替换历史最佳主线**，仅在隔离分支保留供后续实验。

## 架构改造

### 1. 推理前能力裁剪

`action_schema_scope.py` 根据封闭运行时能力裁剪 JSON Schema：

- 没有 Agent 时不暴露 Agent 派发/建议；
- 没有精确显式 Agent 收件人时不暴露一次性 `invoke_agent`；
- 没有当前 `proceed_now` 或同工作开放义务时不暴露持久执行；
- 持久执行场景把 `instruction` 在 provider Schema 中约束为 `null`。

这属于推理前能力约束，不读取自然语言、不替模型选择动作，也不在输出后改写动作。

### 2. 类型化执行义务

`execution_obligation.py` 只处理 `dispatch_agent`、`decompose_task`、`dispatch_execution_graph` 等封闭动作枚举，并通过 canonical work intent/别名判断当前提案是否兑现同一工作义务。

### 3. 临时拒绝效果投影

`deferred_effects.py` 只保留以下临时边界错误导致的、且原 TaskDelta 为 `proceed_now` 的持久动作：

- `DURABLE_EXECUTION_INSTRUCTION_NOT_ALLOWED`
- `EXECUTION_NOT_READY`
- `AUTONOMOUS_EXECUTION_BOUNDARY_INCOMPLETE`

身份、权限、风险、目标 Agent 不存在等拒绝不会转成开放义务。

### 4. 生命周期闭环

- 被暂缓动作进入 `open_participation_obligations`；
- 下一条同工作消息由 LLM重新判断是否行动；
- 只有匹配且已接受的动作才能关闭义务；
- 建议不能错误关闭待派发义务；
- 取消、撤回或工作终止仍按既有生命周期关闭。

## 代码规模和约束

新增模块保持单一职责：

| 模块 | 行数 | 职责 |
|---|---:|---|
| `action_schema_scope.py` | 80 | 推理前能力裁剪 |
| `execution_obligation.py` | 80 | 同工作执行义务匹配 |
| `deferred_effects.py` | 46 | 临时协议拒绝投影 |

未新增自然语言正则、关键词动作重写或 legacy postprocessor。评测中 `legacy_postprocessors_executed=0`。

## 验证结果

### 自动化测试

- `1753 passed`
- `7 subtests passed`
- 新增覆盖：动态 Schema、持久 instruction、开放义务匹配、临时拒绝投影、建议/派发的义务关闭语义。

### 定向门禁

最终 5 个敏感案例：

- 介入精度：100%
- 必需机会：5/6
- 非预期介入：0
- 权限 403：诊断与最终派发 2/2
- 竞品交错：只在 `irp_005` 建议，`irp_002` 无过早介入

定向运行：`20260822T073944Z_ef7ec949`

### 固定 27 例全量

| 指标 | 历史最佳 | 候选全量 A | 最终候选全量 B |
|---|---:|---:|---:|
| 运行 ID | `20260821T190733Z_23053e18` | `20260822T070913Z_b92beb20` | `20260822T074701Z_8e7aa4a7` |
| 平均分 | 75.7 | 74.3 | 73.9 |
| 主动介入精度 | 95.0% | 84.6% | 87.0% |
| 必需机会召回 | 76.0% (19/25) | 80.0% (20/25) | 72.0% (18/25) |
| 主动介入 F1 | 84.4% | 82.3% | 78.8% |
| 有益机会命中 | 0/5 | 1/6 | 0/6 |
| 非预期介入 | 1 | 4 | 3 |
| 首轮结构化通过率 | 100% | 100% | 100% |
| provider requests / LLM call | 1.7984 | 1.7366 | 1.6749 |
| tokens / LLM call | 11346.4 | 10873.9 | 10650.6 |
| cache hit ratio | 74.05% | 72.45% | 72.80% |
| P50 | 6514 ms | 7459.5 ms | 7365.5 ms |
| P95 | 11899 ms | 12398 ms | 12404 ms |
| failed / fallback calls | 1 / 0 | 0 / 0 | 0 / 0 |

最终全量 B 的三条非预期介入：

1. `arr_009`：阻塞解除后多发一次 `group_sync`；
2. `btu_002`：用 `ask_clarification` 表达安全阻塞，语义合理但不符合黄金动作窗口；
3. `irp_002`：竞品任务仍可能随机过早派发（历史最佳也出现过）。

主要漏报仍集中在共识冲突澄清、跨角色阻塞提醒、交错任务的后续派发和有益 Agent 建议。

## 决策与下一步

本候选不晋级。历史最佳 tag 继续作为生产/后续迭代的回退点。

下一轮应先做行为方差评测，而不是继续加提示：

1. 对 8 个主动协作敏感案例各重复 3 次，区分稳定缺陷与单次采样波动；
2. 将 `ask_clarification` 与 `notify_coordination` 的黄金可接受动作边界重新审计，避免只因表达形态不同判成过度介入；
3. 在独立实验分支上比较“历史最佳 + 仅 Schema instruction 约束”和“历史最佳 + 完整义务连续性”两个最小消融版本；
4. 只有当 3 次均值同时满足 `precision >= 95%`、`required recall >= 80%`、`F1 >= 86%` 且平均分不低于 75.7 时才晋级。
