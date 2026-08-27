# V6.9.2 Semantic 稀疏输入输出迭代与测评报告

## 结论

V6.9.2 完成了 Semantic Observer 的 Provider 输入去重、Wire 字段瘦身、Prompt 分层和输出预算收紧。
DeepSeek 官方 `deepseek-v4-flash` 的 Full95 真实测评显示，成本与时延目标达成，但主动协作行为没有全面守住 V6.9.1 门禁：

- 输入 Token 从 9,273,689 降至 **9,026,341**（-2.67%）。
- 输出 Token 从 389,749 降至 **347,030**（-10.96%）。
- Token 加权缓存命中率从 85.10% 升至 **87.83%**（+2.73 pp）。
- 缓存未命中 Token 从 1,381,721 降至 **1,098,661**（-20.49%）。
- P50/P95 从 3,314/7,582 ms 降至 **2,971/6,727 ms**（-10.35%/-11.28%）。
- 95/95 均为有效真实模型运行，无 mock、无 Provider 失败；Action 有界结构化成功率 **99.44%**。
- 平均分 **86.8**，必需机会 64/67 与基线持平，但有益机会 1/7、介入精度 90.91%，分别低于 V6.9.1 的 2/7 和 93.85%。

因此该版本作为 **实验候选保存，不提升为发布基线**。V6.9.1 仍是当前直接回退点，V6.8 继续保留为行为历史最佳参照。

## 改造范围

### 1. Semantic Provider 视图

新增 `semantic_provider_payload_v692.py`，只负责传输层压缩，不解释自然语言、不决定动作：

1. 按稳定到易变顺序组装策略、外部事实、成员目录、工作项、工作索引、历史、当前消息和重试反馈。
2. 删除只供内部实现使用的 `skill / contract_version / context_limits`。
3. 去除 `work_items` 与 `active_work_index` 的重复身份。
4. 将同一消息上的 candidate/matched/match reasons 合并为一个 `work_candidates` 数组。
5. 完整 payload 仍留在进程内，Provider 视图不能改变 Schema Scope、身份校验和领域投影。

### 2. Semantic Wire

- 顶层删除重复的 `schema_version`。
- 用批内 `message_index` 代替长 `message_id`，解析后从权威输入映射回真实 ID。
- `field_ops` 由五个字段缩为 `field / operation / value`；技术字段由确定性投影器补齐。
- 保留任务事实、关系、话语行为、父子工作、用户编排和必要历史证据的语义决定权。

DeepSeek strict tool Schema 会拒绝“对象声明了 properties、required 却未覆盖全部字段”的 Schema，表现为 HTTP 400。
初版 optional 空字段方案因此被撤销，当前 Schema 继续要求所有声明字段，避免以结构化可靠性换取少量输出 Token。

### 3. Prompt 与预算

- 公共语义政策与 V6.5/V6.9 输出协议分离，避免 V6.9 通过“rich Prompt + 稀疏附录”产生冲突指令。
- `structured_retry_feedback / identity_repair_context` 仅在确有重试时追加到 Prompt，正常调用不再常驻修复说明。
- Semantic 单消息默认上限由 3,200 降到 2,304；Action 单 Delta 默认上限由 1,536 降到 1,408，并降低多消息增长率和总上限。
- 元数据同时记录 Provider 动态 payload 字符数与内部完整 payload 字符数，便于区分传输成本和内部合同规模。

## Full95 对比

| 指标 | V6.8 历史行为参照 | V6.9.1 发布基线 | V6.9.2 候选 | V6.9.2 vs V6.9.1 |
|---|---:|---:|---:|---:|
| 平均分 | **87.8** | 87.0 | 86.8 | -0.2 |
| 必需主动协作 | **67/67** | 64/67 | 64/67 | 持平 |
| 有益协作建议 | **3/7** | 2/7 | 1/7 | -1 |
| 介入精度 | **100%** | 93.85% | 90.91% | -2.94 pp |
| 非预期介入 | 0 | 4 | 6 | +2 |
| Action 首轮/有界成功 | — | 96.48% / 99.41% | **96.90% / 99.44%** | +0.42 / +0.03 pp |
| 输入 Token | 9,650,314 | 9,273,689 | **9,026,341** | -2.67% |
| 输出 Token | 609,104 | 389,749 | **347,030** | -10.96% |
| Token 缓存命中 | 84.75% | 85.10% | **87.83%** | +2.73 pp |
| 缓存未命中 Token | — | 1,381,721 | **1,098,661** | -20.49% |
| P50 / P95 | 4,770 / 10,780 ms | 3,314 / 7,582 ms | **2,971 / 6,727 ms** | -10.35% / -11.28% |
| Provider 请求 | — | 1,145 | 1,164 | +19 |
| 语义重试 / 串行回退 | — | 13 / 12 | **12 / 18** | -1 / +6 |

结构化层面共有 1,136 次调用，首轮成功 1,125 次（99.03%），有界成功 1,134 次（99.82%）；
Semantic 781 次、Action 355 次。Semantic 的 16 条初始无效消息全部恢复且没有 unresolved message；Action 仍有 2 次
decision error，因此有界成功不是 100%。

## 主动协作回归

6 次非预期介入集中在 3 个真实长群聊：

- `extreme_production_chat_summit_content_pipeline`：需求仍在人类协商时提前建议 Agent，并在未批准窗口派发任务。
- `hard_production_chat_refund_recovery_and_notice`：退款团队已承接范围收敛时额外发出风险提醒。
- `hard_real_im_16_multi_agent_requirements_quality_document`：既定多 Agent 分阶段工作中又提出执行计划。

这表明稳定前缀和字段去重没有破坏基础任务识别，但对“人类正在承接、此刻应等待”的长上下文边界仍存在模型方差；
下一轮不应添加文本关键词后处理，而应恢复一项简短、由 Semantic Observer 判断的 typed handoff/coverage 事实，供 Action Arbiter 使用。

## Post-dispatch lifecycle13

| 指标 | V6.9.1 | V6.9.2 |
|---|---:|---:|
| 平均分 | 84.4 | 84.3 |
| 必需机会 | 6/12 | 5/12 |
| 非预期介入 | 1 | **0** |
| 介入精度 | 85.71% | **100%** |
| 生命周期检查 | 120/140（85.71%） | 119/140（85.00%） |
| Action 首轮/有界 | 75% / 100% | **81.82% / 90.91%** |

V6.9.2 消除了 lifecycle 子集的错误介入，但漏掉已完成结果查询、失败解释与重试、运行中改派、破坏性范围修改和授权取消；
其中失败解释与重试包含两个连续必需机会。一次 Action 合同错误导致 P95 长尾至 42.6 秒，说明 lifecycle envelope 仍应独立优化，
不能仅依靠进一步缩短 Prompt。

## 发布门禁

| 门禁 | 要求 | V6.9.2 | 结果 |
|---|---:|---:|---|
| Full95 平均分 | ≥ 87.0 | 86.8 | 失败 |
| 必需主动协作 | ≥ 64/67 | 64/67 | 通过 |
| 有益协作建议 | ≥ 2/7 | 1/7 | 失败 |
| 介入精度 | ≥ 93.85% | 90.91% | 失败 |
| Action 有界成功 | ≥ 99.4% | 99.44% | 通过 |
| Lifecycle 必需机会 | ≥ 6/12 | 5/12 | 失败 |
| 有效真实模型运行 | 95/95 | 95/95 | 通过 |

## 下一轮建议

1. 保留 V6.9.2 的 Provider 输入布局、message index、Prompt 分层与预算收紧；这些改动已证实降低成本和时延。
2. 对 Full95 的 3 个长群聊和 lifecycle 的 5 类漏点建立小型重复测评，区分确定性缺失与模型方差。
3. 在 Semantic 合同中增加一个短枚举的 `human_handoff_state` 或等价 typed fact，由 LLM 判断“无人承接 / 人类处理中 / 已完整承接”；
   Action 只消费该事实，不用关键词规则推断。
4. 将 lifecycle execution envelope 作为独立 Provider 上下文段，明确 `status / last_result / failure / owner / mutable_operations / authorization`，
   避免从普通 work item 文本中反推执行状态。
5. 下一候选必须同时通过 Full95、真实长群聊和 lifecycle 三组门禁，才允许替代 V6.9.1。

另一个已知边界是 `target_fact_ids` 当前由投影补为空数组。现有黄金运行没有依赖精确 fact-id 的局部删除，但未来若支持同一集合字段内
按事实 ID 删除，必须新增一个仅在 remove 时启用的 typed revision 字段，不能继续用空数组代替语义目标。

## 验证与原始运行

- 自动化测试：`1729 passed, 95 skipped, 7 subtests passed`。
- V6.9.1 Full95：`evaluation_runs_v691_deepseek_final_full95/20260827T032013Z_2d11dd70`
- V6.9.1 lifecycle13：`evaluation_runs_v691_deepseek_final_post_dispatch13/20260827T034022Z_6a7346c3`
- V6.9.2 初始定向 8：`evaluation_runs/20260827T053506Z_4d6bb0ff`
- V6.9.2 中间 Full95：`evaluation_runs/20260827T054144Z_fada8b28`
- V6.9.2 最终定向 10：`evaluation_runs/20260827T063435Z_825ac297`
- V6.9.2 最终 Full95：`evaluation_runs/20260827T064248Z_0c9899c6`
- V6.9.2 lifecycle13：`evaluation_runs/20260827T073620Z_80384d63`
- 生产 fail-closed 环境检查：`evaluation_runs/20260827T053331Z_d0574e6b`。该运行未向 Provider 发请求，原因是启动进程未加载外部 `.env`；
  其后以 production、mock/fallback 均关闭的正确环境重启并完成上述真实评测，不计入成绩。
