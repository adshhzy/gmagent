# V6.9.5 行为与调用收敛迭代报告

日期：2026-08-28
模型：DeepSeek 官方 `deepseek-v4-flash`，关闭 mock/fallback
主全量：现行 95 例黄金集，评分器 v2.14
最终运行：`evaluation_runs_v695_deepseek_official_full95_final/20260827T230259Z_e4ba9f4a`

## 结论

V6.9.5 达成了本轮的主要行为目标：在减少无效 Action Arbiter 调用的同时，必需主动协作召回和介入精度都超过 V6.9.1/V6.9.2；新增的 post-dispatch 生命周期能力也通过了独立 13 例测试。

成本目标只部分达成。与 V6.9.2 相比，Action 调用及其 token 明显下降，但 Semantic Observer 为承载交付覆盖、执行后续类型和更清晰的形成边界，输入和输出增加，最终总输入 token 上升 4.3%，总输出 token 上升 0.9%。与 V6.9.1 相比，总输出仍下降 10.2%，P50/P95 分别下降 11.0%/14.0%。

## 本轮实现

### 1. 类型化交付覆盖

- Semantic Observer 输出 `delivery_coverage`：`uncovered`、`partially_covered`、`integration_uncovered`、`fully_covered`。
- Action gate 仅在所有 Delta 都被人类完整覆盖、且不存在显式请求、风险、冲突或执行后续时跳过 Action Arbiter。
- 解决“每个叶子任务都有人做，但最终汇总无人负责”被误判为无需 GM 参与的问题。

### 2. 执行后生命周期

- 新增 `execution_followup`：状态/结果/失败查询、重试、取消、换 Agent、兼容更新、破坏性变更、完成后续作。
- 从持久化 AgentTask 构建有界 `execution_envelope`，只向 Action 暴露可信状态、修订、结果、失败、进度及允许操作。
- 授权取消会停止执行并同步取消关联 AgentTask；重试、换 Agent、破坏性变更使用对应的有限 Action schema。
- 查询类回复只允许引用执行信封，禁止模型猜测运行状态。

### 3. Action 调用收敛

- 用类型化 coverage/follow-up 作为 Action wake-up 条件，不再对大量确定静默的消息调用第二个 LLM。
- 对运行中兼容更新、混合“旧任务继续 + 新任务并行”、显式单次 Agent 服务分别限定 schema。
- 结构化 schema 只限制可执行能力，不用后处理规则改写 LLM 的自然语言判断。

### 4. 形成边界一致性

- 区分“局部范围/格式确认”和“完整工作最终收口”。
- 完整工作被有权者正式确认时可成为 `task_confirmed`，即使尚未要求 GM 立即启动；`formation_signal` 与启动证据保持解耦。
- 正在逐项补充的局部确认仍保持 `task_proposed`，避免中途过早建议或派发。
- 当前消息明确 `@Agent` 并交接既有工作的交付物时，要求 `agent_handoff + explicit_agent_handoff + task_confirmed`。

### 5. 运行中发现并修复的 schema 缺陷

显式单次 Agent 服务会先把 `execution.items.anyOf` 收窄成单个 `invoke_agent` 对象；后续 scope 曾错误地把该对象放入它自己的 `anyOf`，形成循环引用，导致请求序列化报 `Circular reference detected`。修复后相关 7 个长群聊的显式 Agent 执行机会全部恢复。

### 6. 黄金合同修正

`real_im_16_multi_agent_requirements_quality_document` 原先同时要求“无执行权请求者必须先展示计划确认”和“立即静默派发”，合同自相矛盾。现统一为 plan preview + 等待授权者确认，不产生 Agent 副作用。历史快照已使用当前 v2.14 评分器重评分，重评分不调用 LLM。

## 全量成绩

下表中的 V6.8、V6.9.1、V6.9.2、V6.9.3c 均已按当前评分器/黄金哈希重评分；调用与 token 指标仍取各自原始真实运行。

| 指标 | V6.8 历史行为最佳 | V6.9.1 | V6.9.2 | V6.9.3c | V6.9.5 |
|---|---:|---:|---:|---:|---:|
| 平均分 | 87.9 | 87.0 | 86.8 | 85.7 | **87.3** |
| 必需机会 | 67/67 | 64/67 | 64/67 | 55/64 | **65/67** |
| 有益机会 | 3/7 | 2/7 | 1/7 | 1/7 | **2/7** |
| 介入精度 | 100% | 93.85% | 90.91% | 88.33% | **95.31%** |
| 非预期介入 | 0 | 4 | 6 | 7 | **3** |
| Provider 请求 | 1205 | 1145 | 1164 | 1129 | **1109** |
| 输入 token | 9,650,314 | 9,273,689 | 9,026,341 | 8,709,124 | 9,411,716 |
| 输出 token | 609,104 | 389,749 | 347,030 | **297,195** | 350,028 |
| 缓存 token 命中率 | — | 85.10% | 87.83% | 81.59% | **88.64%** |
| P50 | 4770 ms | 3314 ms | 2971 ms | **2784 ms** | 2948 ms |
| P95 | 10780 ms | 7582 ms | 6727 ms | 7559 ms | **6518 ms** |

V6.9.5 相对 V6.9.2：

- 平均分 +0.5；必需机会召回从 95.52% 提升到 97.01%；介入精度 +4.40 个百分点。
- 非预期介入 6 → 3，下降 50%。
- Provider 请求 1164 → 1109，下降 4.7%；P95 下降 3.1%。
- 总输入 token +4.3%，总输出 token +0.9%。

V6.9.5 相对 V6.8 历史行为最佳：

- 平均分仍低 0.6，必需机会少 2 个，非预期介入多 3 个。
- Provider 请求下降 8.0%，输入 token 下降 2.5%，输出 token 下降 42.5%。
- P50/P95 分别下降约 38.2%/39.5%。

## Action / Semantic 分账

| 指标 | V6.9.2 | V6.9.5 | 变化 |
|---|---:|---:|---:|
| Action 调用 | 318 | 268 | -15.7% |
| 最终无对外效果的 Action 调用 | 242 | 194 | -19.8% |
| Action 输入 token | 2,643,094 | 2,395,122 | -9.4% |
| Action 输出 token | 75,753 | 66,549 | -12.1% |
| Semantic 输入 token | 6,383,247 | 7,016,594 | +9.9% |
| Semantic 输出 token | 271,277 | 283,479 | +4.5% |

这证明调用 gate 的方向有效，但 Semantic 合同/提示词增量吃掉了大部分总 token 收益。下一轮不应继续削 Action，而应压缩 Semantic 默认字段和静态说明。

## 结构化可靠性

- 95/95 有效模型运行，0 次运行失败，0 次 mock/fallback。
- 全部结构化调用首次通过率 98.98%，有界恢复后 99.91%。
- Action 首次通过率 96.32%，有界恢复后 99.67%。
- 仍有 1 次 Action 未恢复：`extreme_production_chat_campaign_pivot/pcp_010`。其上游 Semantic 同时错误关联两个工作流，Action 又给出缺少类型化执行覆盖的 `executing` 状态；系统拒绝该不一致输出，没有静默改写。

## post-dispatch 生命周期专项

运行：`evaluation_runs_v695_deepseek_lifecycle13_fixed/20260827T225044Z_a1671da2`

- 13/13 用例通过，均分 95.6。
- 必需机会 12/12；介入精度 100%；非预期介入 0。
- 生命周期检查 136/145，检查通过率 93.79%。
- Action 首次通过率 84.62%，有界恢复后 100%；说明语义行为已达标，但生命周期 Action schema 的首次生成稳定性仍有优化空间。

## 剩余问题

1. **两次必需机会漏检**
   - `hard_production_chat_payment_recovery/pcr_009`：未派发支付恢复交付包。
   - `medium_production_chat_product_export_bug/peb_014`：未派发产品导出诊断。

2. **三次非预期介入**
   - `generated_extreme_03_authorized_dispatch_004`：因目录缺少“架构-秦”而额外澄清；语义上合理，但超出当前黄金允许窗口，需复核黄金边界或使目录缺员诊断进入可接受动作。
   - `hard_production_chat_payment_recovery/pcr_002`：过早派发。
   - `hard_real_im_13_father_essay_multiformat_delivery/rim13_007`：多格式交付尚未收口就提前派发。

3. **工作身份关联仍是主要长群聊瓶颈**
   - `campaign_pivot/pcp_010` 把会员名单和二维码风险同时关联到“销售复盘改期”Candidate 与“快闪活动场地延期”Task。
   - 这类错误会继续污染最终任务状态，不能由 Action 后处理补救；下一轮应改进 Semantic 的候选检索与一次只选一个主工作身份的契约。

4. **商用长对话仍弱于诊断例**
   - diagnostic 均分 92.9，curated conversation 84.4，production simulation 76.0。
   - commercial readiness 均分 81.6，和 diagnostic 的差距为 11.3 分。

## 下一轮建议

1. 将 `execution_followup=none`、`delivery_coverage=not_applicable` 等默认值从 provider wire 中省略，由无损投影补齐；只在适用消息中开放字段。
2. 把 Semantic 静态提示拆成“稳定核心前缀 + schema 自动生成的短语义说明 + 按场景注入的极短边界块”，避免所有 781 次调用重复携带生命周期全量说明。
3. 为工作身份加入 LLM 可选的短候选集：按近期性、显式引用和线程关系检索 2–4 个候选，让模型选择 `new_intent` 或一个原子 `type:id`；校验器只拒绝不存在/多主身份，不按文本规则改写。
4. 对 `pcr_009`、`peb_014`、`rim13_007` 做 3 次重复定向测评，区分提示词泛化问题与单次采样波动，再决定是否改提示。
5. 生命周期 Action 的重试主要来自 `duplicate_work_identity` 和 `invalid_field_operation`；通过更小的适用 schema 消除非法枚举，而不是增加修复规则。

## 验证记录

- 单元/集成/架构测试：`1748 passed, 95 skipped, 7 subtests passed`。
- 形成边界 2 例 × 3 次：必需机会 6/6、介入精度 100%、结构化首次通过率 100%。
- 生命周期 13 例：13/13 通过。
- 正式全量：95/95 有效运行。
