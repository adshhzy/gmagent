# V6.4 生命周期合同改造与 DeepSeek 官方评测

## 结论

本轮完成了结构改造、黄金标注审计、固定评测 cohort 和全量本地回归，但**不晋级为发布版本**。

首版生命周期合同在 DeepSeek 官方 `deepseek-v4-flash` 上完成了 9 例 × 3 次真实调用。按修正后的 v2.7 黄金合同重评分后，平均分为 64.01，必需协作召回率 31.82%，对外介入精度 37.50%；重复轮均分从 70.07 降到 63.17、58.80，稳定性不满足发布要求。第二版 Prompt 已针对真实失败补强，但复测开始时 DeepSeek 官方返回 HTTP 402 `Insufficient Balance`，9 例均未进入对话，不能作为效果成绩。

因此当前状态是：代码和评测合同保留为待复测候选，历史稳定点仍为 `215eca3`，在账户充值并完成固定门禁前不合并、不部署。

## 改造内容

1. V6 结构化输出正式承载已有的 `MessageAct.durability`，不再让 Prompt 判断生命周期、Schema 却丢弃该字段。
2. 生命周期仍由语义 LLM 决定；校验器只拒绝有限的跨字段矛盾：
   - 有 TaskDelta 却没有 `durable/scheduled` MessageAct；
   - `durable_work/task_update` 被标为即时；
   - `one_shot_action` 被标为持久。
   校验失败进入有界重试，不在后处理中删除 TaskDelta 或改写动作。
3. Action Arbiter 读取不可变的 lifecycle 事实；即时/会话服务只允许回答、一次性 Agent 调用或静默，持久建议/派发只处理 durable/scheduled 工作。
4. 第二版 Prompt 补充三个从真实 19 例发现的通用边界：
   - 先设角色、口径、格式和安全规则，再逐条补资料、最后回答，属于 session/immediate；
   - 成员资料供本轮汇总不等于 Task；明确长期配置/自动化才持久化；
   - 生成会议草案和备选时间不等于写日历，只有明确创建/修改/取消邀请或预订才是 scheduled。
5. Prompt+Schema 总字符数为 14,926，仍低于 15,000 架构门禁；没有新增巨大模块，`semantic_consistency.py` 为 67 行。
6. DeepSeek 402/余额不足现在会被标记为 `account_balance_exhausted`、`quota_blocked=true` 和 `operator_action_required=true`，不再伪装成普通模型失败。

## 黄金集与 cohort 审计

新增 `golden_test/cohorts.json`，固定三层集合：

| cohort | 用途 | 构成 | 是否可替代发布门禁 |
|---|---|---|---|
| `lifecycle_boundary_9` | 快速重复性诊断 | 7 个一次性 Agent 服务 + 2 个持久派发边界，每例 3 次 | 否 |
| `real_im_19` | 真实逐字 IM 门禁 | 19 个 production transcript：7 个一次性 Agent + 12 个持久 Agent 任务 | 否 |
| `commercial_fixed_27` | 历史商用保护集 | 16 production simulation + 11 curated；dev 6 / held_out 11 / regression 10 | 否 |

发布结论必须分别报告 `real_im_19` 与 `commercial_fixed_27`，不能合并平均分，也不能在看到结果后临时换例。两套发布集没有 case 重叠，合计覆盖 46 个不同案例。

黄金审计还修正了 4 个明确 `@zqq_hermes` 却要求 GM `direct_answer` 的合同冲突。它们现在与另外 3 个同类案例一致：要求一次性 `execute_agent`、不创建正式 Task、结果由被点名 Agent 回群。原始作者和消息文本完全未改。直接回答能力仍由 95 例全量集中的其他案例覆盖，不在 19 份逐字剧本中伪造不存在的 GM 收件人。

## 真实评测结果

模型：DeepSeek 官方 `deepseek:deepseek-v4-flash`，thinking disabled，mock/fallback disabled。

### 生命周期 9 例

| 指标 | V6.3 基线（1 次） | V6.4 首版（3 次，重评分） |
|---|---:|---:|
| 运行数 | 9 | 27 |
| 平均分 | 66.52 | 64.01 |
| 有效模型运行 | 8/9 | 22/27 |
| 通过 | 1/9 | 4/27 |
| 对外介入精度 | 42.86% | 37.50% |
| 必需协作召回率 | 37.50% | 31.82% |
| 平均 tokens / LLM call | 10,134.9 | 10,907.0 |
| provider requests / LLM call | 1.587 | 1.695 |

V6.4 三次重复：

| repeat | 均分 | 有效运行 | 介入精度 | 必需召回 |
|---:|---:|---:|---:|---:|
| 1 | 70.07 | 7/9 | 42.86% | 57.14% |
| 2 | 63.17 | 8/9 | 37.50% | 25.00% |
| 3 | 58.80 | 7/9 | 33.33% | 14.29% |

结构化调用本身不是主要失败：347/348 次调用首轮结构有效，348/348 经有界修复后有效。主要问题仍是语义生命周期选择和动作时机，而不是 JSON 格式。

### 第二版复测阻塞

任务 `evaluation_runs_v64_lifecycle9_prompt_r2/20260822T195511Z_732dd37f` 的 9 个 case 都在第一条消息收到 DeepSeek HTTP 402 `Insufficient Balance`。输入/输出 token 均为 0，不能计为 0 分模型表现，也不能与首版比较。

## 主要失败模式

1. 一次性对话的上下文消息仍被标成 durable，导致 7 个 ephemeral 剧本出现不该存在的 Task/Candidate；这也是第二版 Prompt 的直接修复目标。
2. `rim04` 的明确双 Agent 权威交接有时能正确派发、有时退化为低分或模型运行无效，说明持久边界不能只看一次命中。
3. `rim09` 的讨论逐渐成熟案例仍会提前发言或最终漏派发，主动介入时机不稳定。
4. 首版的重复运行出现明显下滑，说明单次均分会夸大实际商用表现；今后 lifecycle 诊断必须保留 3 次重复。
5. 首版 token/call 相比同 cohort V6.3 单轮基线上升约 7.6%，provider request/call 也从 1.587 升至 1.695；第二版虽压缩 Prompt，但必须以真实复测验证总调用链成本。

## 恢复测评后的阶段门

充值后先重跑 `lifecycle_boundary_9` × 3，候选至少满足：

- 有效模型运行不低于 26/27；
- 7 个 ephemeral 案例的 21 次运行均不产生正式 Task/Candidate；
- 必需协作召回率不低于 60%，对外介入精度不低于 60%；
- 两个 durable 边界的 6 次运行至少 5 次命中允许动作；
- 平均分不低于 70，且最差 repeat 不低于 67；
- tokens/call 不高于 V6.3 同 cohort 基线的 105%，provider requests/call 不高于 1.60。

通过后再依次运行 `real_im_19` 和 `commercial_fixed_27`。两者任一项相对历史最佳出现显著负向差异，都不晋级。

## 验证证据

- 本地全量：1,759 tests passed，7 subtests passed。
- 黄金数据：95 cases valid；数据集测试 11 项通过。
- 首版真实任务：`evaluation_runs_v64_lifecycle9_x3/20260822T192413Z_1ba61c6d`。
- 首版按新黄金合同重评分：`evaluation_runs_v64_lifecycle9_x3/20260822T192413Z_1ba61c6d/rescores/2.7.json`，LLM 调用数 0。
- V6.3 真实 19 例按新合同重评分：`evaluation_runs_real_im19_v63_candidate/20260822T173444Z_7926db2c/rescores/2.7.json`，LLM 调用数 0。
