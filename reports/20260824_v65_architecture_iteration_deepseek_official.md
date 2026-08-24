# V6.5 架构迭代与 DeepSeek 官方测评报告

日期：2026-08-24
模型：`deepseek:deepseek-v4-flash`（官方接口，思考模式关闭）
评分：v2.9，`auto_authorized`，无 Mock 降级

## 结论

V6.5 已完成主线架构构建和旧链物理隔离。可靠性、语义合同恢复和 token 成本明显改善；最终 turn-taking 定向集的主动协作
Precision/Recall 均高于 V6.4 固定集。现阶段仍不能宣称全量质量稳定超越 V6.4：95 例差异审计中曾使用一版过强参与 Prompt，
该版本 Precision 明显回退，已撤回且未进入最终代码。V6.4 Git 标签继续作为可执行回退基线。

## 架构结果

- `SemanticObservation` 只含 MessageAct、TaskDelta、ContextLink 和证据，不携带动作。
- `ActionDecision` 是唯一参与/交互/执行语义权威，不重复输出状态。
- Candidate/Task 状态由 Delta 与 readiness 在 ActionPlan 中只投影一次。
- 有限 Validator 只做身份、权限、能力、风险、拓扑、并发和证据校验，不读取原始自然语言，不把动作改成另一动作。
- Proposal 拒绝只允许同一 Arbiter 一次有界修订；不再有 veto/reviewer/directive 多权威链。
- `agent_handoff`、`user_execution_plan`、角色和本人承接不再被跨字段规则机械绑定。
- 粗粒度“同一 work 只能建议/派发一次”规则移入 `legacy/intent_v64`；生产只保留消息版本、计划和 effect 的精确幂等。
- V6.5 活跃实现位于 `gmagent/intent_v65/`；V6.4 退役代码位于 `gmagent/legacy/intent_v64/`；`intent_v6/` 仅为 import 兼容层。

## 测评对比

### 全量 95 例差异审计

| 指标 | V6.4 R17 | V6.5 差异审计 | 说明 |
|---|---:|---:|---|
| 有效运行 | 93/95 | 93/95 | 持平 |
| 有效运行均分 | 82.2 | 79.0 | -3.2；V6.5 此轮含已撤回的过强参与校准 |
| 必需机会 Recall | 46/66，69.7% | 38/66，57.6% | 过强参与并未带来足够有效命中 |
| 介入 Precision | 88.5% | 61.3% | 明确回退，因此撤回该校准 |
| 非预期介入 | 6 | 24 | 主要是过早 group message / suggestion |
| 首次语义错误 | 42 | 27 | -35.7% |
| 串行恢复 | 53 | 35 | -34.0% |
| 未恢复消息 | 2 | 2 | 持平 |
| token/LLM call | 12,085 | 10,583 | -12.4% |
| P50 / P95 | 5,472 / 9,435 ms | 6,124 / 9,346 ms | P50 +11.9%，P95 -0.9% |

V6.4：`20260823T211435Z_d3bfab08/rescores/2.9.json`。
V6.5 差异审计：`20260824T133714Z_a1ba59f9`。

### 固定 27 例与最终 turn-taking 验证

| 指标 | V6.4 固定 27 | V6.5 固定 27（校准前） | V6.5 最终集中 8 例 |
|---|---:|---:|---:|
| 有效运行 | 24/27 | 27/27 | 8/8 |
| 有效均分 | 75.6 | 71.8 | 71.4 |
| 必需机会 Recall | 13/19，68.4% | 15/23，65.2% | 8/11，72.7% |
| Precision | 84.2% | 62.5% | 88.9% |
| 非预期介入 | 3 | 9 | 1 |
| 未恢复消息 | 1 | 0 | 0 |
| token/LLM call | 12,620 | 9,788 | 10,595 |

最终 8 例专门覆盖固定 27 中的过度介入集中失败：人类已被点名、已经承接、正在追问、首条故障报告、成熟后再建议，以及并列任务派发。
它证明最终 Prompt 已修复已知 turn-taking 回退，但样本量不足以代替下一轮完整 95 例复验。

## 运行记录

- V6.5 首版全量：`evaluation_runs_v65_deepseek_official_full95/20260824T120037Z_92b3928b`
- V6.5 差异审计全量：`evaluation_runs_v65_deepseek_official_full95_final/20260824T133714Z_a1ba59f9`
- V6.5 固定 27：`evaluation_runs_v65_deepseek_official_fixed27_final/20260824T141843Z_b7bf5b59`
- V6.5 最终 turn-taking：`evaluation_runs_v65_deepseek_official_turn_taking_r5/20260824T143406Z_21d8fc08`
- V6.4 全量同口径重评：`evaluation_runs_v64_r17_deepseek_official_full95/20260823T211435Z_d3bfab08/rescores/2.9.json`
- V6.4 固定 27 同口径重评：`evaluation_runs_v64_deepseek_official_fixed27_final/20260823T070605Z_c264dca5/rescores/2.9.json`

## 发布检查

- Python：1637 passed，95 skipped，7 subtests passed。
- JavaScript：`web/v65-observability.js` 语法通过。
- `git diff --check` 通过；只有仓库既有 CRLF 提示，无 whitespace error。
- 生产评测 0 次 Mock fallback。
- 核心模块保持有界：Observer pipeline 238 行、Action pipeline 120 行、Action Arbiter 177 行、协议 Compiler 137 行。

## 下一阶段

1. 用最终 Prompt 再跑 95 例确认 Precision 恢复可泛化，而非只在集中 8 例有效。
2. 将 calendar mutation 的“普通组织者权限”与全局决策权限分开建模，避免普通会议改期被误判无权。
3. 提升最终状态字段覆盖；当前部分低分来自交付物/约束落库不完整，而非动作错误。
4. 继续把 `contract_validation_error` 拆成可审计 Schema 路径，但不新增语义纠正规则。
