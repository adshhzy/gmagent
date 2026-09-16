# I1.3 running notice 补验证：请求、预算与完整性审计

日期：2026-09-17。本报告只审计已封存请求和结果，不发起新的 LLM 调用、不重新挑选结果。业务回复是否合适另见人工语义审读，不能以本报告的协议有效率替代。

## 结论

预注册 3 个案例 × 2 臂的 6 个首轮全部完成，共 12 条消息，无遗漏、重复消息或未处理消息。6/6 最终模型结果有效；41/41 实际 POST 返回 HTTP 200。请求序号严格覆盖 1–41；请求、响应、pending 记录与预算账本一致。实际消耗 299,467 tokens，未超 60 POST / 400,000 tokens 上限，未触发预算阻断。

## 冻结证据

- 计划：`reports/INDEPENDENT_ENTRY_I13_NOTICE_PLAN_20260917.json`；规范化 SHA-256：`8f92b1efdae164f3139e660e0cfac1e4126a2168a3e36482a753955e4230ca4e`。
- 冻结工作区提交：`0df3aa7767b9686ec8cc7d5fa76dd004f537ed96`；runtime manifest SHA-256：`405a5ac0e9f56acb3f1ecac302450a599ee02debeb60e2c968c2fb00be49780b`。
- runtime 相对 `aa65f70283009181235a1783fbf80cf19154ead6` 的文件变化为空；新提交仅加入独立评测器、测试和此前报告。
- bundle 规范化 SHA-256：`3315e7c43ad4c344c90d91405b653f7f10c30456b1f5442d9085ebf7141eb190`。
- A running 提示词 SHA-256：`6f68139a82167d780c67157eb12210304581882876dda286163b076c7cd9e1a6`。
- B running 提示词 SHA-256：`b02866c93f8ba60f55e28b9895c5a5360ffce6728eb32e810e38c5ba806b2e77`。
- 原始证据：`eval_i13_notice_20260917/{I13A_NOTICE,I13B_NOTICE}/c01..c03/`；汇总账本：`eval_i13_notice_20260917/budget.json`。

在集成 B 提示词之前，已于冻结 HEAD 上执行 `profile.validate(plan)` 和六次 `runner.verify(plan, row)`，全部通过。这包括封存工件哈希、前后源码证据、输入身份与消息顺序/唯一性、处理数量、异常标记、实际配置及运行时提示词覆盖哈希检查。后续业务代码集成不是本次已封存调用的一部分。

## 逐首轮完整性

| 案例 | A 消息/预计 | A POST | A 最终有效 | B 消息/预计 | B POST | B 最终有效 |
|---|---:|---:|---|---:|---:|---|
| diagnostic_running_first_notice_sequence | 3/3 | 11 | 是 | 3/3 | 9 | 是 |
| post_dispatch_running_status_query | 1/1 | 3 | 是 | 1/1 | 4 | 是 |
| post_dispatch_failed_explain_and_retry | 2/2 | 7 | 是 | 2/2 | 7 | 是 |
| 合计 | 6/6 | 21 | 3/3 | 6/6 | 20 | 3/3 |

三句 notice 案例从同一原始状态开始，后续两句消费真实前轮状态，并非按预期结果重置状态。该案例是派生诊断，没有冻结黄金语义评分，不能将基础评测器对空合同产生的通过结果算作准确率。另两个案例保留原输入和合同。本报告不新增或修改金标。

## 实际调用和 token

| 指标 | I13A_NOTICE | I13B_NOTICE | 总计 |
|---|---:|---:|---:|
| 真实 POST / HTTP 200 | 21/21 | 20/20 | 41/41 |
| 独立入口调用 | 6 | 6 | 12 |
| Observer 调用 | 6 | 6 | 12 |
| Action Arbiter 调用（含结构修复） | 9 | 8 | 17 |
| 有明确协议/Schema 修复反馈的追加调用 | 3 | 2 | 5 |
| 输入 tokens | 150,039 | 140,496 | 290,535 |
| 输出 tokens | 4,588 | 4,344 | 8,932 |
| 总 tokens | 154,627 | 144,840 | 299,467 |
| 缓存读取 tokens | 136,704 | 126,208 | 262,912 |
| 可观察输入 token 缓存命中率 | 91.11% | 89.83% | 90.49% |
| usage / cache telemetry 覆盖率 | 100%/100% | 100%/100% | 100%/100% |

全部 41 个实际请求均配置 `model=deepseek-v4-flash`、`temperature=0`、`thinking.type=disabled`；服务端全部返回 `model=deepseek-flash`，保留该实际标识，不将它覆盖成请求名。

上述 5 次追加调用均能从真实请求的 `failure_category=protocol_or_schema_invalid` 定位，不笼统将所有额外调用称为网络重试。A 的错误为一次缺少 `execution`、两次 `work_readiness` 应为空；B 为两次 `work_readiness` 应为空。最终有效 6/6 不代表首次结构输出 100% 成功，也不证明所有业务语义或授权决策正确。

账本 `charged_tokens` 和 `reported_total_tokens` 均为 299,467；与 41 条真实响应 usage 逐项累加一致。`blocked_attempts=0`、`stop_reason=null`。剩余额度为 19 POST / 100,533 tokens。保守预算预留不混入实际已报告 token 数。没有隔离账单，因此不报告精确人民币成本。

## 时延（描述性结果）

| 指标 | A | B |
|---|---:|---:|
| 单次 HTTP P50 | 1,475.626 ms | 1,260.483 ms |
| 单次 HTTP P90 | 1,844.009 ms | 1,916.721 ms |
| 单消息完整处理 P50 | 4,455.358 ms | 3,979.699 ms |
| 单消息完整处理 P90 | 6,698.831 ms | 5,498.033 ms |

每臂仅 6 条消息、每案例仅一个首轮，且共享 provider 缓存及非完全受控的请求时间；这些数值不能证明提示词本身造成稳定性能提升。消息耗时是实际 ingest 完成时间，不是 IM 投递或 Agent 执行完成时间。实验未调用真实出站 Relay、Agent 或持久执行器。

## 复核方法

只读读取 sealed plan、每个 `run_receipt.json` 及其哈希引用的证据。对照 `network_audit.jsonl`、`transport_raw_io.jsonl`、`pending_request.jsonl`：每案例三份记录长度相同，每条 sequence 相同，pending 和 network 的请求 SHA 相同，raw 请求体与 pending 请求体一致；跨全部案例 sequence 唯一且完整覆盖 1–41。分别使用现有 `focus.transport_metrics(arm_root)` 汇总 token、缓存和时延，再与独立预算账本及六个 receipt 的物理请求数核对。

本报告是传输与测量完整性结论，非商业就绪认证；不把工作流完成、HTTP 200 或模型最终合法输出直接解释为正确协作行为。
