# V6.7 动作合同修复与 DeepSeek 官方阶段测评

## 结论

V6.7 已完成动作结构修复、精确执行 lineage、派发前 envelope 刷新和目录身份统一。根因复测达成必需机会 10/10、Precision 100%、
意外介入 0。最终 95 例运行在完成 77 例后因 DeepSeek 官方余额耗尽而中断，其余 18 例均为 HTTP 402 `Insufficient Balance`；
因此本报告只给出阶段证据，不把 77/95 结果命名为正式全量成绩，也不创建 baseline tag。

## 变更

- `requested_service` 将信息查询、Agent 推荐、即时 Agent、持久执行、工作修改和协调请求解耦，不直接授权动作。
- Action 重试只携带有限错误码、合法 Delta、动态 Schema 动作集合和单值闭合形状，不回灌失败自然语言，不由规则选择替代动作。
- 动态 Schema 删除本轮不可能合法的执行/交互；单元素 `interaction: [object]` 只做无损 wire 形状归一化。
- 精确 `active_execution_work_refs` 阻止同一 work 重复派发；`refreshable_execution_work_refs` 只允许 dispatcher claim 前的 envelope 静默刷新。
- 显式改点其他 Agent、queued/running 在途执行、执行人真实变化仍进入 Arbiter；Agent ID/展示名只通过可信目录判等。
- 现有负责人只覆盖原 required capabilities；当前 Delta 新增能力时，不再把旧负责人当作新增集成交付的执行覆盖。
- 多 Delta 只要有一个缺少 typed execution coverage，Provider Schema 就不再向所有 Delta 共同开放 `executing`，避免索引间许可泄漏。
- 评分升级到 v2.12，修复合法 `acceptable_actions` 被不匹配 semantic purpose 反向覆盖的评分错误。

## 真实模型结果

模型均为 DeepSeek 官方 `deepseek-v4-flash`，关闭思考，禁止 Mock 和 fallback。

| 运行 | 有效性 | 必需机会 | Precision | 意外介入 | Action 首轮/有界 | 说明 |
|---|---:|---:|---:|---:|---:|---|
| V6.7 R16 根因 6 例 ×2 | 12/12 | 10/10 | 100% | 0 | 94.92% / 96.61% | 最终目录身份修复前仍有 2 个同源 Action 错误 |
| V6.7 R17 单例 | 1/1 | 1/1 | 100% | 0 | 100% / 100% | ID/展示名修复后错误归零 |
| V6.7 R18 95 例提交 | 77/95 | 49/50（有效子集） | 100% | 0 | 96.68% / 98.72% | 18 例因官方 HTTP 402 无效 |

R18 有效子集均分 88.1、有效通过率 61.04%，有益机会 2/5；输入 8,224,816、输出 530,284、总 token 8,755,100，
缓存读命中率 83.35%，P50/P95 为 5,847/9,663 ms。上述 token 和延迟只覆盖余额耗尽前的部分运行，不能与完整 95 例直接做总量比较。

## 与历史基线的可比边界

评分 v2.12 离线重评结果：

| 版本 | 有效 | 均分 | 通过率 | 必需召回 | Precision | 意外介入 |
|---|---:|---:|---:|---:|---:|---:|
| V6.5 R33 综合历史最佳 | 94/95 | 87.4 | 56.84% | 63/65（96.92%） | 95.24% | 3 |
| V6.6 R9 零误介入基线 | 95/95 | 86.0 | 50.53% | 59/67（88.06%） | 100% | 0 |
| V6.7 R10 首次完整运行 | 95/95 | 87.0 | 54.74% | 63/67（94.03%） | 93.75% | 4 |
| V6.7 R18 有效子集 | 77/95 | 88.1 | 61.04% | 49/50（98.00%） | 100% | 0 |

R18 显示“召回恢复且零误介入”的正向趋势，但因 18 个无效案例集中在 medium/真实长群聊，不能据此宣称超越 V6.5。

## 剩余工作

1. 充值 DeepSeek 官方后只补跑 R18 的 18 个 402 案例，再与保存的 77 个有效结果合并重评；不要重跑已成功样本。
2. 重点复核 `extreme_production_chat_release_cancellation`：R18 中旧数据负责人被误判为覆盖新增发布风险集成交付；源码已按能力扩张修正，尚待真实模型验证。
3. 复核 `extreme_ambiguous_reference_resolution/arr_006` 的混合 Delta executing 结构错误；动态 Schema 已收紧，尚待真实模型验证。
4. 只有补齐 95/95、无运行失败且指标不低于阶段门槛后，才创建 `baseline/v6.7-*` 标签。

## 验证

- `python -m pytest -q`：1704 passed，95 skipped，7 subtests passed。
- 未启用 Mock；未执行 fallback；未使用火山方舟（此前已知欠费）。
- R18：`evaluation_runs_v67_action_repair_r18_final_full95/20260825T212915Z_87419988`。
