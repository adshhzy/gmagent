# V6.9.1 协作判断与 Prompt Cache 优化报告

## 结论

V6.9.1 相对修改前 V6.9 同时改善了缓存利用和主动协作召回，没有使用文本关键词规则改写 LLM 动作。

- Full95 Token 加权缓存命中率从 **82.91%** 提升到 **85.10%**；未命中输入 Token 从 1,584,016 降到 1,381,721，下降 **12.77%**。
- Action 阶段命中率从 **77.77%** 提升到 **83.36%**，未命中 Token 下降 **28.47%**。
- Full95 分数从 86.2 升到 **87.0**，必需机会从 59/67 升到 **64/67**，有益机会从 0/7 升到 **2/7**。
- 相对 V6.8 行为历史参照，V6.9.1 仍少 3 个必需机会、多 4 个黄金合同不接受的介入；但输出 Token 下降约 36%，P50/P95 仍快约 30%。
- 因此建议将 V6.9.1 作为 V6.9 的阶段基线，但不删除 V6.8 行为基线；对权限冲突黄金边界和 post-dispatch lifecycle 继续独立收敛。

## Full95 对比

| 指标 | V6.8 历史参照 | V6.9 修改前 | V6.9.1 | V6.9.1 vs V6.9 |
|---|---:|---:|---:|---:|
| 平均分 | 87.8 | 86.2 | **87.0** | +0.8 |
| 必需主动协作 | 67/67 | 59/67 | **64/67** | +5 |
| 有益协作建议 | 3/7 | 0/7 | **2/7** | +2 |
| 介入精度 | 100% | 94.64% | 93.85% | -0.79 pp |
| 非预期介入 | 0 | 3 | 4 | +1 |
| Action 首轮/有界成功 | — | 91.99% / 98.81% | **96.48% / 99.41%** | +4.49 / +0.60 pp |
| 输入 Token | 9,650,314 | 9,266,064 | 9,273,689 | +0.08% |
| 输出 Token | 609,104 | 379,471 | 389,749 | +2.71% |
| Token 缓存命中 | 84.75% | 82.91% | **85.10%** | +2.20 pp |
| 未命中 Token | — | 1,584,016 | **1,381,721** | -12.77% |
| P50 / P95 | 4,770 / 10,780 ms | **3,106 / 6,647 ms** | 3,314 / 7,582 ms | +6.70% / +14.07% |
| Provider 请求 | — | 1,164 | **1,145** | -19 |
| 语义重试 / 串行回退 | — | 27 / 23 | **13 / 12** | -14 / -11 |

V6.9.1 恢复了一句最长 180 字的 `basis_summary`，因此输出 Token 和时延相对极限稀疏 V6.9 有小幅回升。
实测表明这一短理由能显著恢复模型的显式协作权衡，代价可控；相对 V6.8 仍节省大量输出 Token 与时延。

## Cache 分阶段分析

| 阶段 | V6.9 命中 | V6.9.1 命中 | 未命中变化 |
|---|---:|---:|---:|
| Semantic Observer | 85.37% | **85.88%** | 916,728 → 904,378（-1.35%） |
| Action Arbiter | 77.77% | **83.36%** | 667,288 → 477,343（-28.47%） |
| 整体 | 82.91% | **85.10%** | 1,584,016 → 1,381,721（-12.77%） |

Action Provider 动态 payload 平均从 5,309 字符降到 3,686（-30.57%），P95 从 7,175 降到 5,320（-25.85%）。
定向集同一批次的冷/热三轮中，整体 Token 命中率从 77.94% 上升到 84.69% 和 86.49%，Action 阶段从
72.87% 上升到 82.46% 和 85.87%。

`cache_request_hit_rate=100%` 仅说明所有请求都命中了部分前缀；成本上应使用本节的 Token 加权命中率。当前仍有优化空间，
但 Semantic 动态消息本身是真实变量，后续应优先减少不必要的历史检索，而不是为追求百分比删除必要语义。

## 本轮架构改动

1. `action_payload_builder.py` 从 Action Arbiter 拆出完整内部 payload 组装，Arbiter 只保留调用、校验与投影编排。
2. `action_provider_payload_v691.py` 产生仅供 LLM 使用的稳定顺序、去重输入视图；完整 payload 仍供 Schema/Validator/Compiler 使用。
3. `collaboration_context.py` 为每个 Delta 输出 `structured_human_executor_present / proposer_committed / active_agent_execution`
   类型事实。它只描述覆盖，不根据文本选择派发或静默。
4. Semantic Prompt/Schema 澄清“裸需求、优先级/治理口径、撤销后范围收敛不等于当前启动”，并要求显式人类分工写入
   `execution_owner`。这些仍由 LLM 做语义判断。
5. Action Gate 使用 `scheduled_action + work_execution` 类型组合唤起 Arbiter，但不自己选择回复、澄清或执行。
6. 协议归一化仅修复两种无歧义格式：JSON 对象被字符串化；没有 TaskDelta 时 Provider 多输出无引用目标的 readiness。
   它不把一种动作改成另一种动作。

## 稳定性与 Lifecycle

- 8 个高风险边界×3：必需 15/18，非预期介入 0，介入精度 100%，Action 首轮/有界 97.5%/100%。
- 排期澄清×3：冷启动首轮漏 1 次，热缓存后 2/2 命中；无非预期介入。
- `post_dispatch_lifecycle` 13 例：分数 79.7 → **84.4**，必需机会 3/12 → **6/12**，检查通过率 83.45% → **85.71%**，
  Action 有界成功 100%；仍有已完成结果查询、取消、失败重试、Agent 换人和破坏性范围修改等 6 个必需动作未命中。

## 负向差异和下一步

Full95 的 3 个必需漏点：

- 退款异常恢复包和撤回旧话术后的新处置包：各叶子人类有人做，但无人承接最终汇总/协调交付。定向三次均命中，是模型方差。
- Python/Go 技术选型最终请求：系统按持久 Candidate 最终交接创建 AgentTask，而黄金合同要求 one-shot `execute_agent`。
  这是产品/黄金合同边界，不应由后处理强制改动。

4 个非预期介入中，3 个是无权成员要求修改既有 deadline/owner，系统请有权者确认；这与当前“权限冲突不能静默生效”
产品策略一致，但超出相应黄金窗口，应先复核黄金合同。另 1 个是上述 one-shot/persistent 边界。

后续优先级：

1. 将“集成交付是否有人承接”建模为 Observer/Action 共享的简短类型事实，用 LLM 判断交付语义，不用文本模式规则。
2. 单独定义“即时 Agent 产出”与“将持久 Candidate 交给 Agent”的黄金合同，再调整 Semantic durability，不在 Action 后处理改动。
3. Lifecycle 使用已有 execution envelope 的状态和用户请求作为独立类型输入，重点改善 result/status query、cancel、retry、reassign 和 destructive change。
4. 保留 V6.8 与 V6.9.1 两条对照基线，后续发布门禁同时要求行为召回、过度介入、Action 合同和 Token 缓存不回退。

## 原始运行

- V6.9 Full95：`evaluation_runs_v691_deepseek_baseline_full95/20260827T021257Z_c60a2c75`
- V6.9 lifecycle13：`evaluation_runs_v691_deepseek_baseline_post_dispatch13/20260827T023224Z_c2137d5d`
- V6.9.1 定向 12×3（第一轮）：`evaluation_runs_v691_deepseek_targeted12_x3/20260827T024435Z_87dc566c`
- V6.9.1 定向 12×3（语义边界修正）：`evaluation_runs_v691_deepseek_targeted12_x3_r2/20260827T025950Z_598c77ab`
- V6.9.1 高风险 8×3：`evaluation_runs_v691_deepseek_boundary8_x3_r3/20260827T031249Z_7ec4f270`
- V6.9.1 排期澄清×3：`evaluation_runs_v691_deepseek_schedule_x3_r4/20260827T031901Z_2c03a100`
- V6.9.1 Full95：`evaluation_runs_v691_deepseek_final_full95/20260827T032013Z_2d11dd70`
- V6.9.1 lifecycle13：`evaluation_runs_v691_deepseek_final_post_dispatch13/20260827T034022Z_6a7346c3`
