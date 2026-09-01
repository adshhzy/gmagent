# V6.14 独立正交合同黄金审校与双轮测评

日期：2026-09-01  
模型：DeepSeek 官方 `deepseek-v4-flash`，思考模式关闭  
代码分支：`codex/v614-orthogonal-contract-20260901`

## 结论

已完成 15 例、17 条任务轨迹的独立 V2 合同审校，并用原始消息 ID 为每个事实建立证据。审校后的黄金包含 54 条 requirements、9 条 prerequisites、7 条 risks。`scope` 与 `execution_steps` 由 Observer 负责，不再为了提高合同召回而重复计入 requirements。

V2 暂时不应替换 V1 默认链路。双轮真实测评显示：投影兼容状态的非空事实宏 F1 从 V1 的 42.12% 提升到 46.61%，主要收益来自 prerequisites F1 提升 14.75 个百分点；requirements F1 基本持平，risks F1 下降 5.05 个百分点。V2 原生 canonical 合同宏 F1 只有 43.33%，说明兼容状态的一部分召回来自保留的 V1 旧事实，不能把 46.61% 全部归功于 V2 编译器。

V2 的结构、成本和正交性方向正确：合同最终结构有效率 100%，平均输入 token 下降 9.18%，平均输出 token 下降 18.57%，跨字段语义重叠/任务下降 50%。但风险抽取和原生合同完整度没有达到替换门禁。

## 独立黄金如何审校

黄金文件：`golden_test/contract_ontology_v2_shadow_15.json`

固定规则：

1. `requirements` 只表示执行、完成或持续成立的规范性要求。
2. `prerequisites` 只表示开始或完成前必须满足的外部输入、上游结果或门禁。
3. `risks` 只表示尚未发生、具有不确定性且可能造成损害的失败场景。
4. 已发生的问题、当前事实和已完成修复不能标为 risk。
5. 内部执行顺序属于 `execution_steps`，研究对象、功能范围和切片维度属于 `scope`，均不得在合同集合重复。
6. 每条事实至少引用一个真实存在于原案例的消息 ID；测试会校验案例、轨迹、证据 ID、时点枚举和集合内重复。

典型裁决：

- `Hermes→OpenCode→Codex` 属于用户指定执行图，不是 prerequisite。
- “历史渠道字段缺失”是已发生事实，不是 risk；没有原始消息证据的同名旧黄金事实直接移除。
- 手机功能、AI 市场研究对象和漏斗切片维度归 scope；性能验收、来源要求和交付格式才进入 requirements。
- “区域价格可能不同，若不同需注明”拆成一条 risk 和一条 completion requirement。
- “法务确认后才能外发”只进入 prerequisite，不再复制为 requirement/risk。

## 评分器修正

`scripts/analyze_contract_ontology_ab.py` 新增独立 V2 黄金入口：

```powershell
.venv\Scripts\python.exe scripts\analyze_contract_ontology_ab.py <job-dir> `
  --cohort contract_ontology_v2_shadow_15 `
  --v2-gold golden_test/contract_ontology_v2_shadow_15.json
```

同时修正两个会造成误判的问题：

- 未被旧主评分器匹配的任务轨迹现在也进入合同诊断；剩余轨迹只按标题做诊断配对，无法配对时按缺失或额外输出计分。
- 黄金和输出都为空的 facet 不再混进“有事实 F1”；报告同时保留全轨迹一致率和排除 empty-empty 的 supported 指标。

报告还区分：

- `supported_orthogonal_contract`：最终兼容 API 状态；可能含 V1 遗留事实。
- `native_v2_contract`：投影前最新 V2 canonical 快照；用于观察编译器自身能力。

## 真实双轮运行

运行目录：`evaluation_runs_v614_v2_independent_gold_r2/20260901T114625Z_7942226f`

- 15 例 × 2 次，共 30/30 有效运行。
- 真实 LLM 调用 254 次，provider request 446 次。
- Mock/fallback 0，调用失败 0，案例运行错误 0。
- 合同编译 65 次：首次结构有效 64/65（98.46%），有界修复后 65/65（100%）。
- 整个批次首轮无效消息 16 条，全部通过严格串行回退恢复；无 unresolved message。

## 独立合同指标

下面的 F1 均排除 expected/actual 同时为空的 facet。

| 指标 | V6.13 V1 基线 | V6.14 V2 双轮兼容状态 | 变化 |
|---|---:|---:|---:|
| requirements precision | 52.04% | 53.78% | +1.74pp |
| requirements recall | 89.71% | 85.54% | -4.17pp |
| requirements F1 | 60.86% | 60.87% | +0.01pp |
| prerequisites precision | 27.78% | 44.12% | +16.34pp |
| prerequisites recall | 66.67% | 55.88% | -10.79pp |
| prerequisites F1 | 29.17% | 43.92% | +14.75pp |
| risks precision | 27.27% | 22.22% | -5.05pp |
| risks recall | 63.64% | 44.44% | -19.20pp |
| risks F1 | 27.27% | 22.22% | -5.05pp |
| 三类 supported 宏 F1 | 42.12% | 46.61% | +4.49pp |

V2 原生 canonical（双轮）：

| 指标 | precision | recall | F1 |
|---|---:|---:|---:|
| requirements | 55.53% | 73.92% | 54.01% |
| prerequisites | 47.06% | 50.00% | 45.10% |
| risks | 18.75% | 31.25% | 18.75% |
| 三类宏 F1 |  |  | 43.33% |

原生与兼容状态的差异说明：

- 原生 prerequisites 略好，说明 V2 类型本身比旧 dependencies 更纯。
- 兼容状态 requirements 召回更高，因为保守投影保留了 V1 已有事实。
- V2 未显式重分类或撤销时，错误的 V1 risks 仍会保留；因此兼容状态不是 V2 编译器的纯净成绩。

## 正交性、成本和时延

| 指标 | V6.13 V1 | V6.14 V2 双轮（每任务/调用归一） | 变化 |
|---|---:|---:|---:|
| 跨字段语义重叠/任务 | 0.6471 | 0.3235 | -50.00% |
| 完全重复/任务 | 0.2941 | 0.1471 | -50.00% |
| 合同平均输入 token/调用 | 4,840.6 | 4,396.4 | -9.18% |
| 合同平均输出 token/调用 | 557.3 | 453.8 | -18.57% |
| 合同 P50 | 2,638 ms | 2,593 ms | -1.71% |

V2 上一次单轮只有 0.0588 次跨字段语义重叠/任务，本次双轮平均为 0.3235，说明正交性仍有模型波动。具体残留集中在：法务外发门禁同时残留在 constraints/dependencies/acceptance，退款口径、AI add-on、业务主键去重等相同文本跨旧字段保留。这些不是 V2 Schema 内部重复，而是 V2 投影叠加 V1 状态后的迁移残留。

## 稳定性

- 15 个案例的两轮合同 F1 区间均值为 5.31pp，中位数 2.14pp。
- 12/15 案例两轮差不超过 5pp。
- 最大波动为 `hard_reopen_merged_task_change`（33.34pp）；它在一轮多生成了错误 prerequisite，属于需要固定的状态更新边界。
- 旧主评分波动最大的案例仍包括极端歧义引用和隐式 Agent 建议；这部分不是合同层单独可以解决。

## 主要问题

### 1. risk 召回和时态仍不合格

稳定漏掉的包括区域价格差异、日程冲突、降路由时重复扣款、Playwright 异常等明确风险。错误输出则仍把登录既有缺陷、支付当前现象或已解决分层条件当作风险。Prompt 已经定义“尚未发生+不确定+可能损害”，但 DeepSeek 仍会受旧上下文分类和自然语言时态影响。

### 2. canonical 快照有过度压缩

V2 原生 requirements recall 只有 73.92%。复杂长对话中，编译器会把多个完成条件压成少数高层描述；兼容层依靠 V1 历史事实补回一部分，因此原生合同尚不能独立作为权威状态。

### 3. 保守兼容策略无法清除语义近似旧值

当前只允许精确文本重分类，避免规则误删语义；但模型有时会轻微改写同一事实，导致旧字段无法退出。继续堆模糊清洗规则会重新引入此前要消除的复杂后处理，不能采用。

## 下一步门禁

1. 保持默认 `v1`，V2 继续 shadow；本轮不切默认版本。
2. 下一版建立原生 V2 shadow store：合同 canonical 与 V1 兼容投影分别持久化，评测和 UI 可直接读取原生合同，避免用旧字段反推 V2。
3. 将合同 facts 改成一个 discriminated union 集合，而不是三个可被语义改写后重复的数组；每条事实只有一个 `kind` 和对应类型字段，使单条事实结构上只能属于一个 facet。
4. 风险抽取做一轮小范围 Prompt/Schema 实验，只使用直接证据和显式时态，不增加规则后处理；固定复测上述 7 条风险事实。
5. 发布门禁：原生 requirements/prerequisites/risks F1 均不得低于 V1 独立黄金基线，跨字段重叠不高于 0.10/任务，最终结构有效率 100%，两轮最大关键案例波动不超过 10pp。

## 验证

- 黄金与评分器测试：5 项通过。
- 合同、架构定向回归：38 项通过。
- 全量回归：1,803 项通过、95 项跳过、7 个 subtests 通过。
- 结果明细：`reports/20260901_v614_contract_ontology_independent_gold_final.json`。
- 未修改或提交工作区已有的 Agent Task Center/Web UI 变更。
