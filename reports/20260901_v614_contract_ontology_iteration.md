# V6.14 正交任务合同迭代报告

> 后续独立 V2 黄金审校与双轮真实测评已经完成。本文的 legacy 投影诊断不再作为 V2 发布真值；请以 `reports/20260901_v614_independent_contract_gold_report.md` 为准。

日期：2026-09-01  
模型：DeepSeek 官方 `deepseek-v4-flash`，关闭思考  
最终代码分支：`codex/v614-orthogonal-contract-20260901`

## 结论

V6.14 已完成可运行、可回退的正交合同影子实现，但本轮不替换 V6.13 默认链路。运行时默认仍为 `v1`；仅在显式设置 `GM_AGENT_TASK_CONTRACT_VERSION=v2` 时启用 V2。

V2 对“约束与验收重复、同一事实跨字段复制”的问题有效，并显著提升合并后的要求识别；但按现有旧黄金映射计算时，前置条件和风险召回仍回退，严格黄金通过率也未达到 V6.13。因此当前正确决策是保留 V2 作为实验性影子链路，下一轮先完成真正正交的黄金合同审校，再决定启用。

## 实现

- 新本体只保留三类互斥集合：
  - `requirements(statement, applies_at)`：执行、完成或持续要求；
  - `prerequisites(condition, needed_before)`：开始或完成前的外部条件；
  - `risks(scenario)`：尚未发生且可能造成损害的失败情景。
- `scope` 与 `execution_steps` 仍由 Semantic Observer 负责，合同编译器不得复制。
- V2 到旧 API 的映射是纯类型投影：执行/持续要求到 `constraints`，完成要求到 `acceptance_criteria`，前置条件到 `dependencies`。
- 兼容协调只处理 LLM 明确给出的重分类：当 V2 在另一类型中输出与旧值完全相同的文本时，才精确退役旧字段；不做模糊匹配，V2 未覆盖的旧事实原样保留。
- accountable owner 仍限定为人类；participants 和 execution owner 允许使用执行目录中的人或 Agent。
- V1/V2 通过独立运行时开关隔离，调用观测记录 `task_contract_ontology_version`。

一次更强的动态 source-ID Schema 曾在冒烟中验证。它理论上可以强制每个旧事实被消费一次，但 DeepSeek 对动态嵌套工具 Schema 连续返回布局错误。该实验已经从主线删除，没有遗留兼容分支或修复规则。

## 固定 15 例最终影子门禁

V6.13 对照运行：`evaluation_runs_v613_full47_release/20260831T203710Z_b7658ff9`  
V6.14 最终运行：`evaluation_runs_v614_v2_shadow15_final/20260901T100151Z_dc3495c5`

| 指标 | V6.13 V1 | V6.14 V2 | 变化 |
|---|---:|---:|---:|
| 旧评分均分 | 86.13 | 84.01 | -2.12 |
| 严格黄金通过率 | 40.00% | 20.00% | -20.00pp |
| 商用通过率 | 80.00% | 86.67% | +6.67pp |
| requirements precision | 55.44% | 67.69% | +12.25pp |
| requirements recall | 46.70% | 61.30% | +14.60pp |
| requirements F1 | 49.79% | 62.23% | +12.44pp |
| prerequisites F1 | 48.96% | 37.78% | -11.18pp |
| risks F1 | 34.17% | 23.33% | -10.84pp |
| 三类宏平均 F1 | 44.30% | 41.11% | -3.19pp |
| 完全重复事实对 | 5 | 1 | -80.00% |
| 语义跨字段重叠/任务 | 0.6875 | 0.0667 | -90.30% |
| 合同输入 token | 154,899 | 138,281 | -10.73% |
| 合同输出 token | 17,833 | 14,847 | -16.74% |
| 合同调用 P50 | 2,638 ms | 2,494.5 ms | -5.44% |
| V2 合同首次/最终结构有效 | — | 32/32 | 100% |

注意：当前正交诊断把旧 `constraints + acceptance_criteria` 合并为 requirements，把旧 `dependencies` 直接映射为 prerequisites。这个视图仍不完全正交：例如 Hermes→OpenCode→Codex 的内部执行顺序在旧黄金里属于 dependencies，但按 V2 定义应属于 execution steps，而不是 prerequisite。因此 prerequisites 和宏 F1 只能作为保守诊断，不能直接作为 V2 发布真值。

## 负向差异

- `extreme_ambiguous_reference_resolution` 本轮只有 44.5 分，主要是任务轨迹/匹配波动，不能仅归因于合同层；发布结论需要重复运行隔离模型方差。
- 多 Agent 场景修复前出现 2 次 participants 枚举拒绝。修复后两例 4/4 合同调用首次有效，均分 91.4、商用通过 2/2，说明类型边界问题已消除。
- 风险定义比旧黄金更严格。旧黄金中混有已发生问题、输入缺失和实施困难，需要逐条迁移后再评价风险召回。

## 验证

- 全量代码回归：`1800 passed, 95 skipped, 7 subtests passed`。
- V2 定向与架构回归：99 项通过。
- 新增模块全部进入行数门禁；未提高原有大模块上限。
- 本环境未安装 Ruff；已通过 Python `compileall`、JSON 校验和 pytest。
- `golden_test/validate.py` 仍报告三个既有 real-IM 元数据问题，与本轮新增 cohort 无关，未在本轮擅自修改。

## 下一步门禁

1. 对固定 15 例逐事实建立人工审校的 V2 黄金：把内部步骤移回 `execution_steps`，把外部门禁保留为 prerequisites，把已发生问题与不确定风险分开。
2. 在 V2 真值上至少运行 2 次，发布门禁要求：requirements、prerequisites、risks 均不低于 V6.13，跨字段重叠不高于 0.10/任务，合同最终结构有效率 100%。
3. 单独复测极端歧义例，确认任务轨迹波动不是 V2 上下文或调用时延造成。
4. 只有上述门禁同时满足，才把 `GM_AGENT_TASK_CONTRACT_VERSION` 默认值从 `v1` 改为 `v2`；否则继续保持影子模式。
