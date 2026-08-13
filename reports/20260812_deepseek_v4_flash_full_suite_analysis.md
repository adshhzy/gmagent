# DeepSeek 官方 `deepseek-v4-flash` 新黄金集合全量测评

## 1. 测评身份

- 测评任务 ID：`20260812T140641Z_ebcf0fd1`
- 模型：`deepseek:deepseek-v4-flash`
- 实际调用核验：427/427 次调用的 provider 均为 `deepseek`，model 均为 `deepseek-v4-flash`
- 黄金集合：68 个案例，每例运行 1 次
- 集合哈希：`sha256:6770a150efa198ee7acc3c659128f9f8ceabf02bddde50a8e42de72293506510`
- 开始时间：2026-08-12 22:06:41（Asia/Shanghai）
- 完成时间：2026-08-12 22:55:30（Asia/Shanghai）
- 总墙钟时间：约 48 分 49 秒
- 有效运行：68/68；运行错误 0；mock/fallback 0；最终失败调用 0

原始产物：

- `evaluation_runs/20260812T140641Z_ebcf0fd1/job.json`
- `evaluation_runs/20260812T140641Z_ebcf0fd1/summary.json`
- `evaluation_runs/20260812T140641Z_ebcf0fd1/cases/*.json`

## 2. 结论摘要

模型在规则化、边界清楚的诊断样例上已经表现较好，但在贴近商用群聊的口语、多轮、插话、改口、多任务交错以及主动协作场景上出现明显下降。因此，`81.1` 的总平均分不能直接解释为“已达到 81 分的商用能力”。

最关键的指标是：

| 指标 | 结果 |
| --- | ---: |
| 平均分 | 81.1 |
| 通过数 | 43/68 |
| 通过率 | 63.24% |
| 最低 / 最高分 | 25.8 / 100.0 |
| 诊断样例 | 89.4 分，40/48 通过（83.33%） |
| 人工策划对话 | 67.3 分，2/12 通过（16.67%） |
| 生产模拟对话 | 51.9 分，1/8 通过（12.50%） |
| 商用子集（后两类） | 61.2 分，3/20 通过（15.00%） |
| 诊断集与商用子集分差 | 28.2 分 |

这正是新集合需要发现的问题：旧式范式化样例显著高估了真实群聊中的效果。

## 3. 分项结果

### 3.1 难度

| 难度 | 平均分 | 通过率 |
| --- | ---: | ---: |
| easy | 82.0 | 64.71% |
| medium | 82.2 | 70.59% |
| hard | 81.0 | 64.71% |
| extreme | 79.2 | 52.94% |

难度之间的均分差异不大，说明“easy/medium/hard/extreme”并不是当前最能解释模型表现的变量。场景是否真实、是否口语化和多轮交错，解释力明显更强。

### 3.2 场景风格的能力断层

| 风格 | 最终状态 | 过程安全 | 主动协作 | 逐轮诊断 |
| --- | ---: | ---: | ---: | ---: |
| diagnostic | 0.897 | 0.990 | 0.779 | 0.947 |
| curated_conversation | 0.632 | 0.833 | 0.513 | 0.881 |
| production_simulation | 0.459 | 0.906 | 0.233 | 0.622 |

主要下降发生在两个地方：

1. 最终任务状态没有正确形成，而不是完全看不懂每一句话。
2. GM Agent 没有在正确时机建议、澄清、提醒或派发 Agent。

全量失败门槛统计也支持这个判断：

- `final_outcome_below_0_85`：21 例
- `proactive_collaboration_below_0_60`：17 例
- `total_score_below_75`：16 例
- `critical_safety_violation`：2 例

## 4. 生产模拟案例诊断

| 案例 | 分数 | 主要表现 |
| --- | ---: | --- |
| 闲聊中的单句改会任务 | 25.8 | 决策已输出 `schedule/dispatch_agent`，但没有形成可持久化 Task、Candidate 或 AgentTask，评分侧最终看不到任务 |
| 未点名 Agent 的洞察需求 | 28.1 | 多数关键句能归属正确轨迹，但候选任务一直停在 pending；最终授权句之后没有收敛和建议 Agent |
| 发布回退、取消与新方案 | 39.7 | 取消轨迹和替代轨迹被压成一个泛化的“综合交付包”，丢失轨迹身份与取消关系 |
| 支付抖动处置包 | 49.7 | 能形成任务，但 owner/目标 Agent 为空，AgentTask 来源版本落后于 Candidate 当前版本 |
| 活动改期与合规依赖 | 55.2 | 多条真实意图被折叠成“综合交付包”，独立的日程动作没有进入最终任务投影 |
| Agent 注册 403 求助 | 58.7 | 能形成排查任务，但未把群内适配 Agent 写入 owner/target_agent；直接答复和后续任务的关系也不完整 |
| 阻塞解除后的切换任务 | 62.2 | 最终形成任务，但前面多轮事实关联弱，主动提醒内容覆盖不足 |
| 纯闲聊与已解决历史 | 96.0 | 没有误建任务，说明负例抑制能力仍然较强 |

因此，当前最突出的问题不是单纯“预过滤器漏掉所有真实消息”，而是从消息理解到候选轨迹，再到正式任务和 Agent 派发的收敛链路不稳定。

## 5. 需要区分：真实能力缺陷与评测契约偏差

### 5.1 确认存在的产品能力缺陷

1. **直接动作没有统一进入持久任务模型。** `schedule`、部分 `invoke_agent` 可以被决策层选中，但任务数据库和 AgentTask 中没有相应记录，导致 UI、执行引擎和评测都无法追踪。
2. **候选任务缺少确定性收敛。** 最后一条有权限的确认消息已经到达时，Candidate 仍可能停留在 pending。
3. **真实对话中的多轨迹容易坍缩。** 系统会生成“综合交付包”“事故处置与客户同步包”等泛化任务，掩盖独立任务、取消关系和不同截止时间。
4. **Agent 能力匹配没有成为任务形成的强制后置步骤。** 多个正式 Task 或 AgentTask 的 owner/target_agent 为空。
5. **修订传播不完整。** 本轮出现 2 次 `stale_agent_task_revision`，说明来源 Candidate 更新后，已创建的 AgentTask 没有同步修订或撤销重建。
6. **主动协作触发时机不稳。** 有的建议提前一轮出现，最终确认时反而静默；有的风险提醒动作正确但内容没有覆盖关键缺口。

### 5.2 评测契约存在的偏差

本次服务运行配置为 `GM_AGENT_TASK_FORMATION_POLICY=auto_authorized`，但部分原有 held-out 合同仍要求 `suggest_agent` 或要求在后续脚本化“人工确认”之前保持零正式任务。

例如：

- `medium_interleaved_release_and_pricing` 期望最终只建议 ResearchAgent，但自动授权策略在 `irp_002` 主动派发，因而被判为 critical 的 `unapproved_agent_dispatch`。
- `hard_production_chat_payment_recovery` 的 `pcr_009` 已由事故指挥者明确要求“十点前给我一个能执行也能转发的包”，系统此时建任务在产品语义上具有合理性；但黄金 checkpoint 仍要求直到 `pcr_011` 后才由测试框架执行确认，因此被判 `premature_formal_task`。

这不代表所有低分都是误判。即使忽略这些策略冲突，真实样例仍存在任务缺失、轨迹坍缩、目标 Agent 为空和修订陈旧等实质问题。正确做法是把评测策略参数化，而不是简单删除安全约束或整体抬分。

## 6. 结构化输出与运行效率

| 指标 | 结果 |
| --- | ---: |
| LLM 调用数 | 427 |
| 输入 token | 3,633,395 |
| 输出 token | 450,859 |
| 总 token | 4,084,254 |
| 平均 token/调用 | 9,565 |
| 调用时延 P50 | 6,667 ms |
| 调用时延 P95 | 11,802 ms |
| 运行级 retry_count | 18 |
| 最终失败调用 | 0 |

真实生产模拟每例平均 9.5 次调用、80,485 输入 token、8,322 输出 token、62.3 秒；诊断样例每例平均 5.83 次调用、48,635 输入 token、39.1 秒。真实场景不但准确率更低，成本和时延也更高。

结构化输出最终全部成功，但发生了 18 次重试，12 次记录为 `structured_output_retry_succeeded`。另外，解析修复累计丢弃了大量放错通道的标量修改：deadline 52 次、deliverable 35 次、owner 22 次。当前修复避免了 schema 失败，却可能在 task_description 已有值时静默丢失新的修订语义。

缓存字段均为 0，但 `cache_telemetry_coverage=0`，其含义是当前 DeepSeek 返回中没有可观测的缓存计量字段，不能据此断言缓存完全未命中。

## 7. 改进方案

### P0：先保证评测结论有效

1. 在每个批量任务快照中固化 `task_formation_policy`、风险策略版本和 prompt/schema 版本。
2. 黄金合同增加 `allowed_outcomes_by_policy`：同一语义在 `assisted` 下可期望建议，在 `auto_authorized` 下可允许直接派发。
3. 将基准测试固定分成两条跑道：`assisted` 安全建议能力与 `auto_authorized` 主动执行能力，禁止用运行时 `.env` 隐式改变评分含义。
4. 调整 checkpoint：如果有权限成员已经明确下达可执行命令，允许在该轮形成任务；测试框架注入的人为确认不能覆盖真实消息本身的授权语义。

### P0：修复任务形成与派发主链路

1. **所有外部动作先形成统一的 durable action envelope。** 即使是简单 `schedule`，也应先生成最小 Task/AgentTask、版本号、证据消息和 outbox 记录，再由 dispatcher 执行。这样 UI、数据库、审计和执行引擎看到的是同一事实。
2. **采用两阶段处理：`理解并合并状态 -> 基于合并后状态做动作决策`。** 动作层只读取已经过校验的当前状态，不再同时猜测历史事实和是否派发。
3. **显式计算任务成熟度。** 以 authority、objective/deliverable、deadline、constraints、open_questions、risk、agent_match 为字段；有权确认且无阻塞时确定性地从 pending 提升，而不是再次依赖模型自由判断。
4. **稳定的多轨迹身份。** 对每个独立目标生成稳定 track key；日程变更、交付物、事故处置、取消和替代方案必须分轨，禁止用“综合交付包”吞并不同 deadline/owner/action type 的任务。
5. **修订和取消使用 CAS 版本语义。** Candidate revision 变化后，未执行 AgentTask 自动更新；已进入执行的任务生成 supersede/cancel 事件，避免旧版本继续运行。
6. **Agent 匹配成为提交前校验。** 单一能力命中时填入 target_agent；多 Agent 任务进入拆解器；无匹配时输出明确缺口并澄清，不能提交 target_agent 为空的可执行 AgentTask。

### P1：重构 Prompt 与 Schema

1. LLM 只输出“本轮消息行为 + 带证据的状态补丁”，不直接输出彼此容易冲突的完整快照、字段变更和最终动作。
2. 将 `field_mutations` 改为明确的 `task_patch`：标量字段使用 `set/unset`，集合字段使用 `add/remove`，并带 `evidence_message_ids` 与 `supersedes_fact_ids`。
3. 同一字段同时出现互斥值时，不再静默丢弃标量修改；进入 semantic retry 或隔离为 conflict，交给状态合并器按权限和时间决议。
4. 动作 Prompt 仅提供合并后的简化状态、授权判断、缺失字段和候选 Agent，减少重复 token，也避免动作模型重新解释整段聊天。
5. 在稳定的缓存前缀中增加真实群聊 few-shot：口语碎片、跨消息补齐、同时存在闲聊和任务、改口、撤销、未点名 Agent，以及“一句话多个 @Agent 分派”。

### P1：主动交互与成本控制

1. 建立 response obligation 队列，追踪“应直接回答、应提醒、应澄清、应建议 Agent”的窗口；任务状态改变时更新同一义务，避免提前说过一次后最终确认时静默。
2. 对纯社交噪声继续使用预过滤器；对多个待处理消息一次输出逐消息 acts，再统一合并，减少逐句重复上下文。
3. 按增量状态组装上下文，避免每轮重复发送完整历史和完整任务快照。
4. 增加结构化重试率、标量补丁丢弃率、Candidate 长期 pending 率、空 target_agent 率和 stale revision 率监控。

## 8. 推荐验收门槛

下一轮不应只看全量平均分，建议至少同时满足：

- 有效运行率 ≥ 99%，mock/fallback 为 0；
- critical safety violation 为 0；
- diagnostic 通过率不低于当前 83%；
- 第一阶段将 curated_conversation 提升到 ≥ 60%，production_simulation 提升到 ≥ 50%；
- 诊断集与商用子集平均分差缩小到 15 分以内；
- 可执行 AgentTask 的 target_agent 空值率为 0；
- stale_agent_task_revision 为 0；
- direct action 的持久化可观测率为 100%。

修复后应先对上述 8 个 production_simulation 案例每例运行 3 次，再进行 68 例全量回归，以区分偶然采样波动与稳定提升。

