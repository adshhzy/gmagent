# Prompt 隔离实验：独立离线完整性核验

核验对象为本轮 6 份 `PROMPT_ISOLATION_*_PLAN_20260915.json` 及各自的真实请求记录。本审计没有调用 LLM、修改运行时代码、冻结脚本、冻结计划或原始记录。

## 结论

未发现请求混组、计划被改、运行时代码漂移、遗漏已计费请求或对照输入意外变化等严重证据完整性问题。

| 阶段 | 实际 POST | 服务商报告总 token | 预算账本 |
|---|---:|---:|---|
| Observer 因子隔离 | 33 | 291,682 | 已正常关闭 |
| Observer 12 输入验证 | 72 | 623,561 | 已正常关闭 |
| 固定 Arbiter 条件续接 | 6 | 54,641 | 已正常关闭 |
| 原 N1 Arbiter 精确复放 | 3 | 27,250 | 已正常关闭 |
| Arbiter 输入因子隔离 | 18 | 162,513 | 已正常关闭 |
| Arbiter 时机 Prompt 候选 | 16 | 146,767 | 已正常关闭 |
| 合计 | **148** | **1,306,414** | 无漏记 |

各阶段均核验通过：

- 计划内容 SHA-256 与记录值一致；计划列出的脚本 SHA-256 与当前文件一致。
- `gmagent/` 源码 manifest、HEAD 以及每次运行结束的 `provenance_after.json` 与冻结 manifest 一致。HEAD 为 `ef489d9c4c823a27bf18b307c7832404071ebe27`。
- 实验 ID 唯一，执行顺序中的实验/变体均存在，实验/变体/重复编号组合没有重复。
- 原始传输、outcomes、network audit、账本计数与计划请求数完全一致；outcomes 顺序与冻结 execution_order 一致。
- 每个实际传输的完整 request 与该次对应的计划 request 相同。
- 账本 `bundle_sha256` 指向对应计划；全部以 `all_planned_posts_completed` 正常关闭。
- 已登记的源文件摘要均仍匹配；每个可直接对照的原始变体仍等于引用 sequence 的完整请求。

## 对照纯度

- 12 输入验证中，`appendix` 对比 `full_union_new` 仅变化 system content。动态消息、状态、Schema、tool 声明与生成参数均相同。
- 时机候选的 4 个输入中，`timing_priority` 对比 `original` 仅在原 system content 尾部增加同一段通用时机说明，其余请求完全相同。
- Arbiter 输入因子实验保持 Prompt、Schema、tool、生成参数以及其余消息不变；三个单字段变体仅分别修改 relation、confidence、intent_key。`whitespace_only` 的解析后 JSON 值完全相同，仅序列化空白不同；`all_semantics_compact` 只合并这三个字段差异并保留原紧凑序列化。
- authority 第 3 轮的 Observer `old_regular_old` 与捕获的 OFF 请求完全一致，`full_union_new` 与捕获的 N1 请求完全一致。

14 项离线脚本测试已通过（0.44 秒），覆盖固定输入/生成控制、因子边单因素变化、Schema 子结构不变、原 Prompt 前缀保留、不可变源记录、无 Agent 旁路拒绝及计划平衡/独占写入。

## 解释时必须保留的限制

1. `historical_n1`、`exact_historical_action` 以及相关脚本中的 `historical` 指先前捕获的 **N1 authority 请求**，不是历史最佳 V6.9.6 的 Observer 输出或整套历史最佳指标。不得混称“历史最佳复测”。
2. `legacy_first` 同时改变顺序、XML 作用域和“上方/下方”指代；不能将其结果单独归因于 XML 或纯位置变化。工具因子同样是名称/说明的组合，不是名称单因子实验。
3. 12 输入验证仍使用冻结状态，不是连续对话闭环，也不是生产主动协作准确率/F1。强制打开 Arbiter 的条件续接不等于正常运行会调用 Arbiter。
4. 时机候选的 4 个原始源引用没有单独登记源文件摘要；但完整原始请求已经包含在有摘要的冻结计划中，本次又独立验证与引用 sequence 完全一致。这是溯源元数据不够完整，不是请求未冻结。
5. `prepare()` 没有泛用的重复 ID 拒绝逻辑；本轮所有冻结计划的 ID 已独立核实唯一，故没有影响本轮。未来增加选集时仍需校验，避免 `by_id` 覆盖重复项。
6. 完整性通过只证明实验按其声明执行；不证明黄金边界无争议、字段差异本身错误，或小样本观察可以直接推广至商业准确率。
