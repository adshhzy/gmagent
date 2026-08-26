# V6.8 商用语义归属迭代：DeepSeek 官方 Full95 报告

## 结论

V6.8 在提交 `d7f9f6f` 上完成现行 95 例、评分 v2.13 的真实全量测评。模型为 DeepSeek 官方
`deepseek-v4-flash`，关闭思考，禁止 Mock 和 fallback。结果为 95/95 有效、必需主动协作机会 67/67、介入 Precision 100%、
非预期介入 0。生产模拟任务的语义归属明显改善，但真实剧本集、总成本和时延退化；总体均分、通过率与 final_outcome 失败数没有超过
V6.7。因此本提交保留为 V6.8 行为候选，不替换 `baseline/v6.7-action-repair-20260826`。

## 本轮改造

- 修复工作检索的权威来源：顶层 canonical 状态覆盖创建时兼容事件，避免后续 Delta 已保存、下一轮 Observer 却只能看到旧快照。
- 新增独立 `work_fact_view.py`，有界投影 facts、typed roles 和用户执行图中的 objective、deliverable、Agent、依赖及验收条件；原
  `work_projection.py` 降到 94 行，新模块 101 行，职责没有重新集中到大模块。
- 新增紧凑的工作生命周期对照，按“能否独立承接、审核、阻塞或撤销”区分事故/客户说明、迁移/公告、试点/生产上线或外宣；
  同一多 Agent 父目标的阶段分工仍保持一个 `multi_agent_project`。
- Schema 说明明确 block 是同一方案等待依赖后恢复，具体方案被否决、替代、禁止或作废使用 cancel；GM/能力角色在限定时间内推进
  既有持久工作属于 `work_execution`。
- 评分 v2.13 只接受“黄金明确立即派发导致 Candidate 原子提升为 Task”的状态兼容；建议型任务仍必须等待确认。
- 补齐供应商接入案例中安全负责人的正式决策权。没有修改群聊文本或动作机会窗口。

以上改造没有在 Reducer、Action Arbiter、Compiler 或 Effect Executor 中增加自然语言规则，也没有后处理修改 LLM 的字段值、工作归属、
cancel/block 或动作选择。

## Full95 结果

作业：`evaluation_runs_v68_commercial_outcome_r6_full95/20260826T105506Z_9c0ef0d6`

| 指标 | V6.7（同快照重评 v2.13） | V6.8 | 差异 |
|---|---:|---:|---:|
| 有效运行 | 95/95 | 95/95 | 0 |
| 均分 | 87.8 | 87.8 | 约 0 |
| 通过 | 54/95 | 54/95 | 0 |
| final_outcome < 0.85 | 41 | 41 | 0 |
| 必需协作机会 | 67/67 | 67/67 | 0 |
| 有益协作机会 | 4/7 | 3/7 | -1 |
| 介入 Precision | 97.01% | 100% | +2.99pp |
| 非预期介入 | 2 | 0 | -2 |
| 非预期 Agent 派发 | 0 | 0 | 0 |
| Action 首轮有效率 | 94.14% | 93.45% | -0.69pp |
| Action 有界有效率 | 99.38% | 99.40% | +0.02pp |
| 最终 Action / revision 错误 | 1 / 1 | 2 / 0 | 总数相同 |

## 商用分层结果

| 场景 | 例数 | V6.7 v2.13 | V6.8 | 差异 |
|---|---:|---:|---:|---:|
| diagnostic | 48 | 93.2 | 93.5 | +0.3 |
| curated conversation | 31 | 84.9 | 83.1 | -1.8 |
| production simulation | 16 | 77.0 | 79.8 | +2.8 |
| 非 diagnostic 合计 | 47 | 82.2 | 82.0 | -0.2 |

生产模拟的主要收益集中在发布撤销、供应商受控试点、活动转向、阻断解除和支付恢复：发布撤销 +15.0、供应商接入 +14.6、活动转向
+6.7、blocker resolved +5.8、支付恢复 +4.9。说明新的独立生命周期边界对口语化生产对话有效。

真实剧本集退化主要由两例放大：`hard_real_im_01_screen_v1_project_baseline` 中 Observer 把最终明确 Agent 交接输出为
`task_proposed`，Agent 已派发但 Candidate 未提升为正式 Task，较 V6.7 -38.2；`easy_real_im_17_unread_work_summary_and_reminder`
把状态播报建立为两个 Candidate，较 V6.7 -20.0。其余大多数变化在 ±3.3 分以内。前者暴露 typed
`explicit_agent_handoff` 与 `formation_signal` 仍可自相矛盾，后者暴露“状态播报”与“应持续跟踪工作”的黄金/产品边界尚未收口。

## 成本、缓存与可靠性

| 指标 | V6.7 | V6.8 | 差异 |
|---|---:|---:|---:|
| Provider 请求 | 1,162 | 1,205 | +3.70% |
| 输入 token | 8,998,349 | 9,650,314 | +7.25% |
| 输出 token | 591,496 | 609,104 | +2.98% |
| 总 token | 9,589,845 | 10,259,418 | +6.98% |
| token / LLM 调用 | 12,263 | 13,120 | +6.99% |
| 缓存 token 命中率 | 85.35% | 84.75% | -0.60pp |
| P50 / P95 | 4,616 / 10,535 ms | 4,770 / 10,780 ms | +3.34% / +2.33% |
| 首次无效消息 | 34 | 61 | +27 |
| 串行恢复 | 42 | 65 | +23 |
| 未恢复消息 / fallback / 运行失败 | 0 / 0 / 0 | 0 / 0 / 0 | 0 |

输入增长来自两部分：约 630 字的静态语义边界会出现在每次 Observer 请求中；更丰富且更正确的旁支 Delta 也增加了 Action 调用与结构重试。
Provider 请求增加 43 次，首次无效消息从 34 增至 61，说明主要成本问题不能只靠前缀缓存掩盖。

## 发布判定与下一轮

- 发布判定：不回退本分支提交，但不把它标记为默认基线；生产模拟或严格零误介入场景可继续对照使用。
- 默认回退：仍为 `baseline/v6.7-action-repair-20260826`。
- 下一轮优先级 1：在 Observer 输出合同中校验 `explicit_agent_handoff -> task_confirmed` 的 typed 一致性，驳回并让同一 LLM 重试，
  不由后处理自动改写 formation。
- 优先级 2：明确状态播报边界。只有当前消息真正提出/修改可跟踪工作才建 Delta；“已完成、等待某人确认/验证”的播报不应仅凭字段像任务
  就自动立项，除非已有精确 work lineage 或明确请求 GM 跟踪。这需要先复核 `real_im_17` 黄金产品意图。
- 优先级 3：把新增生命周期边界与原 Prompt 的重复段落做等长替换，并针对 47 个 `contract_validation_error` 的具体路径改善 Provider Schema，
  目标是恢复到 ≤9.6M token、Action 首轮 ≥94%、P50 ≤4.7s。

## 验证

- `python -m pytest -q`：1713 passed，95 skipped，7 subtests passed。
- `git diff --check`：通过。
- DeepSeek 官方真实运行：95/95 有效，零 Mock、零 fallback、零 case runtime error。
- 评分版本：v2.13。
