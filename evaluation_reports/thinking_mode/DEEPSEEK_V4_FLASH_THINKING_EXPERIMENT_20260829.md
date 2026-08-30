# DeepSeek-V4-Flash 思考模式对照实验报告

- 日期：2026-08-29（Asia/Shanghai）
- 模型：DeepSeek 官方 `deepseek-v4-flash`
- 代码：`codex/v610-commercial-outcome-20260829`，起点 commit `fb1451c1ecf4270c7d9c849205a56a458d9febad`
- Mock/fallback：关闭；全部为真实官方 API 返回
- 结论：**不应在 GM Agent 实时意图识别链路全局开启思考模式。** `high` 明显降低结构化可靠性并造成数量级时延/输出 Token 增长；`low` 可提高结构化成功率，但字段质量没有统计显著提升，只适合作为异步、选择性兜底候选。

## 1. 为什么需要两层实验

完整链路得分同时受预过滤、轨迹发现、状态更新、任务合同提取、Action Arbiter 和主动介入影响。为了回答“是不是模型提取能力不足”，本实验分两层：

1. **完整链路对照**：同一商用案例从逐条群消息输入一直运行到最终任务状态和动作决策。
2. **Oracle 路由字段提取**：给模型正确的“任务轨迹—证据消息 ID”边界，但不提供任何黄金字段值；只测标题、负责人、截止时间、参与人、约束、依赖、风险、验收条件和证据引用的提取。

Oracle 路由避免了“上游没有发现任务轨迹，因而最终没有字段”对模型字段提取能力的污染。最终商用判断仍以完整链路为准。

## 2. 测试样本

选取 7 个在当前/历史测评中持续失败、严格得分偏低或字段覆盖不足的商用案例：

1. `extreme_production_chat_release_cancellation`
2. `extreme_ambiguous_reference_resolution`
3. `medium_interleaved_release_and_pricing`
4. `medium_deadline_conflict_with_authority`
5. `extreme_four_track_incident_and_planning`
6. `hard_production_chat_retracted_customer_notice`
7. `hard_production_chat_refund_recovery_and_notice`

Oracle 实验每种模式均为 7 例 × 3 次，共 21 次：

- `disabled`：关闭思考，强制严格工具输出。
- `enabled + low`：开启思考，低推理强度，自动工具选择。
- `enabled + high`：开启思考，高推理强度，自动工具选择。

DeepSeek 官方文档说明思考模式使用 `thinking.type=enabled`，可配置 `reasoning_effort=low/high/max`；开启思考后温度等采样参数不再生效。思考模式不接受本项目原有的强制 `tool_choice`，因此实验按官方协议改用“提供严格工具 Schema、模型自动调用工具”。参见 [DeepSeek Thinking Mode](https://api-docs.deepseek.com/guides/thinking_mode/)。

## 3. Oracle 字段提取结果

### 3.1 质量、结构、时延和 Token

| 模式 | 结构成功 | 成功样本均分 | 配对均分差 | P50 | P90 | 平均输入 Token | 平均输出 Token | 平均总 Token |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 关闭思考 | 18/21，85.7% | 60.36% | 基线 | 7.05s | 18.73s | 3,691 | 1,528 | 5,219 |
| 思考 low | 21/21，100% | 60.34% | **+1.40pp** | 33.43s | 43.26s | 3,240 | 4,698 | 7,938 |
| 思考 high | 11/21，52.4% | 64.13%¹ | **-2.21pp** | 63.44s | 124.26s | 4,811 | 10,841 | 15,653 |

¹ `high` 的未配对“成功样本均分”有严重幸存者偏差：10 个最难落结构的运行被排除。只比较两种模式都成功的同案例/同重复运行，`high` 从 66.35% 降至 64.13%，平均 **-2.21pp**，4 胜 7 负；近似 95% CI 为 `[-5.08pp, +0.65pp]`。

`low` 的配对样本为 18 组，10 胜 8 负，平均 `+1.40pp`，但近似 95% CI 为 `[-1.28pp, +4.07pp]`，不能认为已经取得稳定、统计显著的提取质量提升。

相对关闭思考：

- `low`：P50 约 **4.74×**，P90 约 **2.31×**，平均输出 Token 约 **3.08×**。
- `high`：P50 约 **9.00×**，P90 约 **6.64×**，平均输出 Token 约 **7.10×**，平均总 Token 约 **3.00×**。

### 3.2 同成功样本的字段差异

| 字段 | low 相对关闭 | high 相对关闭 | 判断 |
|---|---:|---:|---|
| owner | +9.09pp | +10.00pp | 思考对责任归属有帮助 |
| participants | -0.17pp | +7.72pp | high 更愿意恢复协作人 |
| evidence_message_ids | +2.70pp | +2.43pp | 证据定位略有改善 |
| risks | +1.37pp | +4.22pp | 风险识别略有改善 |
| constraints | -5.05pp | -10.65pp | 思考后更倾向摘要，遗漏原子约束 |
| dependencies | -3.42pp | -21.18pp | high 对依赖完整性明显恶化 |
| acceptance_criteria | -1.83pp | -6.18pp | 验收事实覆盖下降 |
| title | -1.63pp | -6.93pp | high 产生更抽象的标题 |
| deadline | -1.59pp | -1.86pp | 没有改善期限提取 |

这说明思考模式不是“所有字段一起变准”。它对人物责任和证据选择略有收益，但会把合同事实压缩成抽象结论，损害 GM Agent 更需要的约束、依赖和验收条件的穷举完整性。

## 4. 结构化输出失败表现

### 4.1 关闭思考

3 次失败都来自同一案例 `hard_production_chat_refund_recovery_and_notice`：模型为标题引用了 13 个证据消息 ID，而 Schema 上限是 12。两次有限重试仍重复同一错误。

这不是“模型完全不理解任务”，而是严格工具 Schema 没有在服务端可靠阻止 `maxItems` 违规，本地解析器随后正确拒绝。说明生产端仍必须保留本地 Schema 校验。

### 4.2 high 思考

10 次失败中：

- 9 次在每个请求 8,192 输出 Token 的预算下仍以 `finish_reason=length` 结束；失败运行通常重试两次，累计约 16,384 输出 Token。
- 1 次为连接异常。
- 典型返回只有 `reasoning_content`，没有工具调用或最终 JSON；少数在第二次尝试开始输出工具参数，但 JSON 字符串被截断。

最初按非思考模式的 2,304 Token 预算冒烟时，4/4 条消息全部把预算用完在 reasoning 上，P50 123.5 秒且 0 条形成结构化结果。扩大到 8,192 后虽可成功一部分，但仍有 9 次长度截断。因此 high 的问题不是再加一点输出预算即可经济解决；继续扩到 16K/32K 会进一步放大时延和成本，而且没有证据表明字段质量会提升。

## 5. 完整链路对照

用 `medium_deadline_conflict_with_authority` 做同案例完整链路验证：

| 模式 | 总分 | Track F1 | 字段比 | 首次结构成功率 | LLM P50/P95 | 总耗时 | 输入/输出 Token |
|---|---:|---:|---:|---:|---:|---:|---:|
| 关闭思考 | 65.3 | 1.00 | 68.42% | 100% | 7.38s / 8.69s | 26.57s | 63,241 / 3,579 |
| 思考 low | 63.8 | 1.00 | 63.37% | 100% | 24.30s / 34.00s | 91.15s | 62,592 / 11,723 |
| 思考 high | 60.6 | 1.00 | 59.15% | 85.7% | 47.31s / 152.80s | 267.57s | 57,614 / 35,147 |

三种模式 Track F1 都是 1.0，说明该案例的任务轨迹发现没有因思考而改善；字段质量反而依次下降。`low` 总耗时约为关闭思考的 3.43 倍，`high` 约为 10.07 倍。三种模式都没有解决该案例中的不恰当主动介入边界，因此思考模式也不是 Action Arbiter 行为策略的替代品。

完整链路运行：

- 关闭思考基线：`evaluation_runs/20260829T031259Z_486899d4`
- low：`evaluation_runs/20260829T120235Z_998ab187`
- high：`evaluation_runs/20260829T102344Z_011951b4`

## 6. 根因判断

### 6.1 不能把当前低分主要归因于 DeepSeek-V4-Flash “不会提取”

Oracle 路由下，即使关闭思考，模型在证据引用、参与人、截止时间等字段已有较好表现。`low`/`high` 没有带来一致的总质量提升；因此当前商用低通过率至少是以下问题的叠加，而不是单一模型智能上限：

1. **上游轨迹和生命周期问题**：真实链路需要先把消息归到正确任务，并处理取消、修订、冲突和权限。
2. **合同字段本体和黄金边界问题**：同一事实应属于 constraint、dependency 还是 acceptance，仍存在语义重叠；思考越长不等于分类越贴近评分本体。
3. **输出合同过宽**：长数组、多个可空对象和证据列表让模型容易超上限或在高思考下耗尽预算。
4. **提示目标错配**：当前合同编译提示强调简洁合并；high 倾向形成抽象总结，而黄金评分更看重原子事实覆盖。
5. **动作策略独立于事实提取**：主动介入是否合理不能靠让事实提取阶段“多想一会儿”解决。

### 6.2 模型模式确实有差异，但差异是字段选择倾向而非单向能力升级

- `low/high` 更擅长恢复 owner、参与角色和证据。
- 关闭思考更稳定地保留约束、依赖、验收等原子事实。
- `high` 容易长推理、晚工具调用和摘要化，和实时 IM 的目标相冲突。

## 7. 建议

### 7.1 生产默认

1. **意图识别与 Action Arbiter 默认继续关闭思考。** 这是实时消息路径，high 的时延和结构风险不可接受。
2. **禁止全局开启 high。** 本轮没有任何关键指标收益能覆盖 7.1× 输出 Token、9× P50 和结构成功率下降。
3. **low 只作为异步选择性兜底候选，不立即全量上线。** 可在首次合同结构失败、owner/指代不确定或任务即将持久化且用户能容忍等待时调用一次；不应在每条群消息上调用。

### 7.2 比“全局思考”更有效的下一步

1. 将证据引用改成“每项事实引用 1–4 个最强证据”，并让重试反馈明确指出超长路径和允许上限，修复关闭思考组唯一稳定结构失败。
2. 合同编译器采用两段紧凑类型化结果：`atomic_facts[]` 先穷举事实，随后做机械 facet 投影；不要让模型在同一步同时摘要和分类，从而减少 constraints/dependencies/acceptance 的遗漏。
3. 对 owner/复杂指代建立**不确定性触发的 low-thinking 复核**，只重提取相关字段，不重跑整个 Semantic Observer 和 Action Arbiter。
4. 对字段提取单独建立按字段 recall/precision 的商用门槛；不能只看“结构合法”或总分。
5. 在 47 个商用案例上做一次选择性路由离线回放，比较“默认关闭 + 仅不确定字段 low 复核”与全关闭基线；阶段门槛建议为：关键字段不降、P90 增幅小于 20%、额外输出 Token 小于 30%。

## 8. 产物与可复现性

### 实验限制

- 7 例是有意挑选的困难/低分样本，结论适用于“失败案例是否值得开思考”，不能直接外推为 47 例商用集的总体通过率。
- 三组 API 调用按模式分批执行而非交错随机执行，绝对时延会受到服务端负载影响；但 2–9 倍的 P50 差异、`reasoning_tokens` 用尽和 `finish_reason=length` 均来自逐调用遥测，不是仅凭墙钟时间推断。
- low 的完整链路只跑了一个代表案例；其选择性兜底价值仍需在 47 例商用集按路由策略验证。

### 文件

- 关闭思考原始结果：`evaluation_reports/thinking_mode/oracle_disabled_3x.json`
- 关闭思考失败遥测补跑：`evaluation_reports/thinking_mode/oracle_disabled_refund_telemetry_3x.json`
- low 原始结果：`evaluation_reports/thinking_mode/oracle_enabled_low_1x.json`、`oracle_enabled_low_additional_2x.json`
- high 原始结果：`evaluation_reports/thinking_mode/oracle_enabled_high_3x.json`
- low 配对统计：`evaluation_reports/thinking_mode/comparison_low_3x.json`
- high 配对统计：`evaluation_reports/thinking_mode/comparison_high_3x.json`
- 实验脚本：`scripts/evaluate_thinking_extraction.py`
- 分析脚本：`scripts/analyze_thinking_experiment.py`

代码默认仍为 `DEEPSEEK_THINKING_MODE=disabled`。实验新增配置：

```text
DEEPSEEK_THINKING_MODE=enabled|disabled
DEEPSEEK_REASONING_EFFORT=low|high|max
DEEPSEEK_THINKING_MAX_OUTPUT_TOKENS=8192
```

验证：`1770 passed, 95 skipped, 7 subtests passed`。
