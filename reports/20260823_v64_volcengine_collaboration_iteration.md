# V6.4 火山方舟主动协作迭代报告

## 结论

本轮使用火山方舟 `volcengine:deepseek-v4-flash-ga-260731`、关闭思考模式、关闭 mock/fallback，完成了基线复测、失败簇定向复测和两次候选门禁尝试。

核心方向有效：在第一轮固定 9 例 × 3 的候选中，平均分由 70.9 提升到 85.8，主动介入精度由 42.86% 提升到 85.71%，必需机会召回由 57.69% 提升到 88.89%，tokens/LLM call 下降 2.2%。该候选仍有过严语义校验造成的运行无效，不能直接晋级。

修复后 5 个困难失败簇全部成为有效运行，未解决结构错误降为 0；显式双 Agent 白板任务稳定形成单一 `multi_agent_project` 和原子 `user_execution_plan`，云桌面案例升至 75.3，旅行即时服务保持 98。最终固定 9 例 × 3 在开始时被火山方舟 `403 AccountOverdueError` 阻断，27 次均为 0 input/output token，不能作为模型效果分数。

因此本轮代码保留为候选，但在账户充值、重新完成 9×3 和发布集前不宣称达到发布门禁。

## 结构改造

1. **生命周期语义归 LLM**
   - `TaskDelta` 明确为跨消息工作状态变化，不再作为话题、素材或一次性答案容器。
   - `durability` 在 provider Schema 中使用带字段级说明的闭集：`immediate/session/durable/scheduled`。
   - 方案、摘要、比较、会议草案和 Agent 角色设定默认不能因复杂度或名词被持久化。

2. **显式用户编排无损保存**
   - 新增 `handoff_consistency.py`（29 行）。
   - `agent_handoff` 必须携带 `user_defined + preserve_topology` 的 `user_execution_plan`。
   - 同一消息中的多 Agent 编排必须由一个原子 `multi_agent_project` 承载；Agent 身份、并行/依赖、验收和证据不得丢失或写入 owner/participants。
   - 校验失败只拒绝结果并要求 LLM 重出，不在后处理中合并任务。

3. **Candidate 归属与事实延续**
   - LLM 重试先检查 `work_items/active_work_index`；存在语义相同的精确 Candidate/Task 时，使用其 ID 和 `same_work` 更新。
   - 不再把 `task_update + new_intent` 这种矛盾结果简单删除，也不靠词面规则自动绑定。
   - 白板案例由“两个独立任务且 Agent 身份丢失”改善为“一项任务、两个用户指定子节点、一次允许派发”。

4. **校验聚焦真实副作用**
   - 保留：TaskDelta 没有 durable/scheduled act、new_intent 冒充已有更新、one-shot 被标为持久、显式 handoff 丢失授权拓扑等会影响状态/动作的矛盾。
   - 删除过严行为：`task_update` 标签写错但没有 TaskDelta 和动作时，不再反复调用 LLM 直至整条消息失败。
   - 重复诊断阈值从 2 调为 3，但单消息最大恢复次数仍为 3，不扩大无界调用。

5. **动作就绪与供应商运维**
   - 用户已给出合法执行图时，缺少管理型 deadline 不再阻止 `dispatch_execution_graph`；图结构、Agent 身份、授权仍由独立校验器验证。
   - 火山方舟 `AccountOverdueError/overdue balance` 现在统一标为 `account_balance_exhausted`、`quota_blocked=true`、`operator_action_required=true`，避免生产监控误报普通模型失败。

## 架构约束检查

| 模块 | 行数 | 唯一职责 |
|---|---:|---|
| `intent_v6/prompt.py` | 127 | 语义观察合同 |
| `intent_v6/contracts.py` | 203 | provider 结构化 Schema |
| `intent_v6/semantic_consistency.py` | 72 | 生命周期和作者承诺的有限矛盾拒绝 |
| `intent_v6/handoff_consistency.py` | 29 | 显式用户编排无损性 |
| `intent_v6/retry_guidance.py` | 245 | 将结构诊断映射为 LLM 自修复提示 |

Prompt 6,758 字符，Schema 8,155 字符，合计 14,913，小于 15,000 静态合同门禁。`retry_guidance.py` 新增 260 行上限门禁。所有真实运行均记录 `legacy_postprocessors_executed=0`，没有新增关键词改写器、状态修正器或动作覆盖规则。

## 火山方舟评测证据

### 固定 9 例 × 3：基线与第一候选

| 指标 | 基线 r2 | 第一候选 r7 | 变化 |
|---|---:|---:|---:|
| 运行数 | 27 | 27 | - |
| 平均分 | 70.9 | 85.8 | +14.9 |
| 有效模型运行 | 26/27 | 18/27 | -8，未达门禁 |
| 通过数 | 5 | 12 | +7 |
| 主动介入精度 | 42.86% | 85.71% | +42.85pp |
| 必需机会召回 | 57.69% | 88.89% | +31.20pp |
| provider requests / call | 1.7098 | 1.6293 | -4.7% |
| tokens / call | 10,718.8 | 10,479.2 | -2.2% |
| cache hit ratio | 72.22% | 78.97% | +6.75pp |
| P50 / P95 | 4,892 / 11,006 ms | 4,285 / 11,705 ms | P50 改善，P95 回退 |
| 未解决消息 | 1 | 17 | 过严校验导致，已继续修复 |

- 基线：`evaluation_runs_v64_lifecycle9_volc_r2/20260822T231941Z_8955a43e`
- 第一候选：`evaluation_runs_v64_lifecycle9_volc_r7/20260823T001243Z_2d187043`

### 修复后的困难失败簇

任务：`evaluation_runs_v64_volc_targeted_r10/20260823T005508Z_c728093d`

| case | 分数 | 有效 | Task/Candidate | 主动精度 | 必需机会 |
|---|---:|---:|---:|---:|---:|
| 双 Agent 协作白板 | 65.0 | 是 | 1 / 1 | 100% | 75% |
| 云桌面市场与技术调研 | 75.3 | 是 | 1 / 0 | 100% | 100% |
| 北京三日游即时规划 | 98.0 | 是 | 0 / 0 | 100% | 100% |
| 六人资料与独立会议句 | 73.0 | 是 | 1 / 0 | 100% | 100% |
| 下周四场会议 | 53.0 | 是 | 1 / 0 | 0% | 0% |

总体：5/5 有效、0 个未解决消息、平均 72.9、主动精度 60%、必需机会召回 60%。该集合刻意只包含失败簇，不能替代固定发布集。

之后白板候选进一步达到 75.5：单一正式任务、单一 2 节点用户图、无额外 unmatched Candidate，说明 Candidate 精确更新有效。该批任务因仍加载旧重复诊断阈值而提前停止，不作为完整门禁：`evaluation_runs_v64_lifecycle9_volc_r11/20260823T010208Z_f8dd2907`。

### 不应据分数反向压制的黄金歧义

1. `medium_real_im_11` 的第 10 句明确说“下周三下午需要安排一次评审”，但黄金最终要求零正式任务。
2. `medium_real_im_19` 的第 1 句明确说“下周需要安排四场会议”，但黄金把前 11 句全部视为仅供最后一次性草案的上下文。

这与“同一微批中单消息任务和多消息任务并存也必须识别”的商用目标冲突。当前报告保留原黄金，不为提分改文本或答案；后续应单独进行黄金仲裁，明确“提出真实日程需求”和“仅给假设素材”的可观测边界。

### 最终门禁被供应商欠费阻断

- 任务：`evaluation_runs_v64_lifecycle9_volc_r13/20260823T011322Z_e0ea0b9e`
- 返回：HTTP 403，`AccountOverdueError`。
- 27/27 在第一条消息失败；input/output token 均为 0；P50 约 276ms。
- 该批只能记为基础设施阻塞，不得展示为模型 0 分或与历史版本比较。

## 验证

- 最终全量：1,772 tests passed，7 subtests passed。
- 欠费分类与本轮关键模块：172 tests passed。
- thinking disabled：真实调用 usage 中 `reasoning_tokens=0`。
- mock/fallback：全部关闭，fallback calls 为 0。

## 充值后的唯一下一步

1. 先跑 `lifecycle_boundary_9` × 3；必须达到有效运行至少 26/27、主动精度和必需召回均不低于 60%、平均分不低于 70。
2. 单独报告两个存在黄金歧义的日程案例，不把“识别出真实独立任务”简单计为系统过度介入结论。
3. 通过后依次运行 `real_im_19` 和 `commercial_fixed_27`，分别与历史最佳比较，不合并平均分。
4. 若白板字段覆盖仍低，下一项架构工作应是独立的会话事实/Policy Context 合同，而不是继续扩写 TaskDelta 规则或后处理清洗。
