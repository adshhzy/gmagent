# V6.9.3 Compact Wire 实验与 DeepSeek 全量测评

日期：2026-08-27

模型：DeepSeek 官方 `deepseek-v4-flash`（关闭思考模式）

黄金合同：现行 Full95 + `post_dispatch_lifecycle` 13 例
结论：**实现完成，但未通过生产发布门禁；生产默认已恢复 V6.9.2 可读稀疏 Wire。**

## 1. 改造目标与边界

目标是在不删除 `basis_summary`、任务能力、用户编排、启动证据和自然语言任务事实的前提下，大幅降低
Provider 输出 Token。改造只发生在 LLM Provider Wire：短键输出经确定性 Codec 立即还原为既有 V6.5
领域对象，数据库、API、Reducer、Compiler、评分器均不改合同。

实现内容：

- `compact_wire_schema.py`：在严格 JSON Schema 上生成短键别名，并给别名保留领域字段描述。
- `semantic_wire_codec_v693.py`：Semantic 短键 Schema、解码与 V6.9.2 领域投影复用。
- `action_wire_codec_v693.py`：Action 短键 Schema 与无损解码；因行为门禁失败，生产默认不启用。
- `semantic_work_ref_v693.py`：把 `link_type + link_id` 合成原子 `work_ref` 枚举，非法类型/ID 组合不可表达。
- `wire_version.py`：V6.9.3 可独立开关，默认 V6.9；旧 V6.5 rich 仍可回退。
- 新增等价性、严格 Schema、原子身份和架构体积测试；完整套件最终为
  `1735 passed, 95 skipped, 7 subtests passed`。

## 2. 三阶段真实实验

### 2.1 单字母键、无 Schema 字段描述

5 例首次冒烟中 DeepSeek 接受了 strict tool Schema，但把 `u`（durability）等短键填成整句消息。
结果 0/5 有效、42/43 消息 unresolved。说明 Provider 的 `strict=true` 不保证语义值满足本地合同，
短键提示仅写在 System Prompt 也不足以稳定绑定字段。

### 2.2 Semantic + Action 全短键

补充 Schema 领域字段描述后结构化能力恢复，但 Full95 仍退化：

| 指标 | V6.9.2 | 全短键 | 变化 |
|---|---:|---:|---:|
| 有效模型运行 | 95/95 | 93/95 | -2 |
| 平均分 | 86.8 | 85.2 | -1.6 |
| 必需机会命中 | 64/67 | 59/65 | 召回 95.52%→90.77% |
| 介入精度 | 90.91% | 83.82% | -7.09pp |
| 意外介入 | 6 | 11 | +5 |
| Action 有界有效率 | 99.44% | 96.24% | -3.20pp |
| Provider 请求 | 1164 | 1208 | +3.78% |
| 输入 Token | 9,026,341 | 9,344,793 | +3.53% |
| 输出 Token | 347,030 | 312,726 | -9.89% |
| 总 Token | 9,373,371 | 9,657,519 | +3.03% |

全面短键虽然减少每个有效响应的字段名 Token，却增加了身份错误、动作重试和串行恢复，最终总 Token 反而上升。

### 2.3 原子 work_ref + 可读 Action（最终候选）

恢复 V6.9 可读 Action Wire，只保留 Semantic 短键，并把工作身份合并成原子枚举。两类
`link_type/id` 交叉错误被消除，但模型仍会选择 `cancel + new`，说明事件和工作引用之间仍存在语义耦合。

| 指标 | V6.8 行为最佳 | V6.9.1 | V6.9.2 基线 | V6.9.3 最终候选 |
|---|---:|---:|---:|---:|
| 有效模型运行 | 95 | 95 | 95 | 92 |
| 平均分 | 87.8 | 87.0 | 86.8 | 85.7 |
| 必需机会命中 | 67/67 | 64/67 | 64/67 | 55/64 |
| 介入精度 | 100% | 93.85% | 90.91% | 88.33% |
| 主动协作 F1 | 100% | 94.68% | 93.16% | 87.12% |
| beneficial 命中 | 3/7 | 2/7 | 1/7 | 1/7 |
| 意外介入 | 0 | 4 | 6 | 7 |
| 有界结构化 | 1115/1117 | 1120/1122 | 1134/1136 | 1090/1095 |
| Action 有界结构化 | 334/336 | 339/341 | 353/355 | 315/319 |
| Provider 请求 | 1205 | 1145 | 1164 | 1129 |
| 输入 Token | 9,650,314 | 9,273,689 | 9,026,341 | 8,709,124 |
| 输出 Token | 609,104 | 389,749 | 347,030 | 297,195 |
| 总 Token | 10,259,418 | 9,663,438 | 9,373,371 | 9,006,319 |
| Cache 命中（Token） | 84.75% | 85.10% | 87.83% | 81.59% |
| Cache miss Token | 1,471,882 | 1,381,721 | 1,098,661 | 1,603,204 |
| P50 / P95 | 4770 / 10780 ms | 3314 / 7582 ms | 2971 / 6727 ms | 2784 / 7559 ms |

相对 V6.9.2：

- 输入 Token `-3.51%`，输出 Token `-14.36%`，总 Token `-3.92%`。
- Provider 请求 `-3.01%`，P50 `-6.29%`；但 P95 `+12.37%`。
- Token 加权缓存命中率 `-6.24pp`，cache miss `+45.93%`。新工具名和动态 Schema 的冷缓存成本抵消了输出节省。
- 若粗略按“输出单价为输入十倍”计算且忽略缓存差异，等价成本下降约 `6.53%`；若按本轮实际
  cache miss 加十倍输出计算，冷启动等价成本反而约 `+0.14%`，没有商业收益。

## 3. 商用代表集

| 子集 | 指标 | V6.9.2 | V6.9.3 最终候选 |
|---|---|---:|---:|
| Fixed27 | 有效/均分 | 27 / 79.5 | 25 / 78.2 |
| Fixed27 | 必需机会/精度 | 20/22 / 84.0% | 18/20 / 85.71% |
| Fixed27 | 输出 Token | 108,002 | 91,313（-15.45%） |
| Real IM19 | 有效/均分 | 19 / 84.3 | 18 / 81.2 |
| Real IM19 | 必需机会/精度 | 19/20 / 100% | 16/19 / 87.5% |
| Real IM19 | 输出 Token | 96,032 | 78,229（-18.54%） |
| Real IM19 | P95 | 6182 ms | 8173 ms（+32.21%） |

95 例逐例比较：50 例得分上升、14 例持平、31 例下降；必需机会新增命中 3 例、丢失 10 例；
意外介入新增 5 例、减少 4 例。收益不是纯随机噪声：真实长群聊的召回和 P95 同时明显退化。

三个无效运行中，`hard_real_im_04_collaborative_whiteboard_v1` 是一次独立 `ConnectError`；其余两例为
`cancel + new` 联合语义冲突。只复跑这三例后，网络案例恢复，
`hard_production_chat_retracted_customer_notice` 也恢复，但
`extreme_production_chat_vendor_ai_onboarding` 再次出现同类合同错误。因此网络抖动影响了原始有效数，
但不能解释全部退化；事件与工作引用的语义关联问题具有可重复性。原始 Full95 分数未用复跑结果覆盖。

典型负向案例包括：

- `hard_real_im_04_collaborative_whiteboard_v1`：-51.8 分并出现运行无效。
- `hard_production_chat_refund_recovery_and_notice`：-31.2 分、少命中一个必需机会。
- `easy_real_im_03_microservice_migration_review`、`medium_real_im_19_next_week_meeting_schedule`：各少命中一个必需机会。
- `hard_real_im_13_father_essay_multiformat_delivery`、`hard_production_chat_access_help`：新增意外介入。

也存在有效正向差异，例如 `medium_interleaved_release_and_pricing` +29.9，
`extreme_production_chat_summit_content_pipeline` +23.3 且多命中一个必需机会；但不足以抵消总体退化。

## 4. 派发后生命周期

| 指标 | V6.9.2 | V6.9.3 最终候选 |
|---|---:|---:|
| 有效运行 | 13/13 | 13/13 |
| 平均分 | 84.3 | 84.2 |
| 生命周期检查 | 119/140（85.0%） | 119/140（85.0%） |
| 必需机会命中 | 5/12 | 5/12 |
| 介入精度 | 100% | 100% |
| Action 有界有效率 | 90.91% | 100% |
| 输入 / 输出 Token | 197,834 / 7,900 | 236,783 / 9,072 |

生命周期结果没有恶化，但也没有改善，且本轮 Token 更高。它证明退化核心不在执行状态投影，而在普通群聊的
Semantic 事实抽取和主动协作判断。

## 5. 深层原因

1. **“Codec 无损”不等于“模型行为无损”。** 对确定性程序而言键名只是编码；对 LLM 而言，
   `event_type`、`formation_signal`、`commitment_evidence` 本身就是 Prompt 的语义锚点。单字母描述改变了注意力分配。
2. **Strict Schema 只缩小形状，不保证跨字段语义。** DeepSeek 仍会违反条件枚举；本地校验必须保留，不能用清洗规则接受冲突结果。
3. **字段名在输出 Token 中的占比被高估。** DeepSeek tokenizer 对常见英文 JSON 键已有较好压缩。短键只带来 14.36% 输出下降，
   远低于按字符数估算的 40%–50%。自然语言值、枚举、重试输出才是主体。
4. **动态 Schema 伤害缓存。** 原子身份枚举随群状态变化；新工具名也使首轮缓存冷启动。输出省下的高价值 Token 被 cache miss 抵消。
5. **行为退化具有上游放大效应。** Semantic 少识别一个服务请求或错误形成一个 Delta，会改变是否调用 Action Arbiter、可用动作 Schema、
   最终任务形成和主动回复，不能只看 JSON 结构化成功率。

## 6. 发布决定与下一步

生产默认保持：

```dotenv
GM_AGENT_SEMANTIC_WIRE_VERSION=6.9
GM_AGENT_ACTION_WIRE_VERSION=6.9
```

V6.9.3 代码保留用于受控 A/B，通过 `GM_AGENT_SEMANTIC_WIRE_VERSION=6.9.3` 显式开启；不得作为当前商用默认。

下一轮若继续追求大幅输出下降，应采用以下顺序：

1. 保留可读的语义骨架字段，尤其 `event_type/work_ref/formation_signal/execution_commitment/commitment_evidence`。
2. 用原子 transition 或小型 Symbol Table 压缩“值”，但先测动态枚举对输入和缓存的净成本；不再全面缩短键名。
3. 优先优化确定性静默/无动作结果和重复技术值，禁止删除任务自然语言事实或 `basis_summary`。
4. 采用 Fixed27 + Real IM19 + lifecycle13 三级门禁；要求 95/95 有效、必需机会至少 64/67、精度至少 90.91%、
   Action 有界至少 99.44%，否则自动保持 V6.9 默认。
5. 同时报告冷缓存与稳态缓存成本。仅输出 Token 下降、但实际 cache-miss 加权成本不降，不视为商业成功。
