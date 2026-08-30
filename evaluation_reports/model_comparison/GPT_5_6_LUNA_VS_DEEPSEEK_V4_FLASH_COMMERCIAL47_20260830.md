# GPT-5.6 Luna 与 DeepSeek V4 Flash 商用集对比

## 结论

在当前 V6.10 候选代码、同一份 47 例商用集和同一评分合同下，**DeepSeek V4 Flash 明显优于 GPT-5.6 Luna，不建议把 Luna 直接替换为当前默认意图识别模型**。

- DeepSeek 修正后均分 `81.9`，Luna 为 `71.1`，领先 `10.8` 分。
- DeepSeek 商用通过 `32/47 (68.1%)`，Luna 为 `16/47 (34.0%)`。
- DeepSeek 主动协作 F1 为 `91.4%`，Luna 为 `58.6%`。Luna 的主要问题是过度介入，而不是基础任务轨迹完全无法识别。
- DeepSeek 调用 P50/P95 为 `2.54s / 9.43s`，Luna 为 `5.53s / 16.79s`。
- 本轮实付口径估算：Luna 约 `$0.767`，DeepSeek 非高峰约 `$0.370`；Luna 约为 DeepSeek 的 `2.07` 倍。
- 稳定性方面 Luna 更好：`47/47` 模型运行有效；DeepSeek 主批次 `46/47` 有效，其中 1 例出现一次未恢复的结构合同失败，单例补跑后有效。

## 测试合同

| 项目 | 值 |
|---|---|
| 案例数 | 47，单次重复 |
| 场景构成 | 31 个 `curated_conversation`，16 个 `production_simulation` |
| 黄金哈希 | `sha256:ff96954a5a3e9d41cb2134341fc18fbda79afd79b79d88416593670b4bc71c90` |
| 评分 Schema | `2.15` |
| mock / fallback | 禁止；两模型均无 mock、无模型 fallback |
| 并发 | 1 |
| Luna 配置 | `gpt-5.6-luna`，`reasoning_effort=low` |
| DeepSeek 配置 | `deepseek-v4-flash`，思考模式关闭 |
| Luna Job | `20260829T201139Z_0ee6e06a` |
| DeepSeek Job | `20260829T211817Z_448eb374` |
| DeepSeek 补跑 Job | `20260829T214925Z_742070f3` |

Luna 因本机 DNS/出口限制通过本地代理调用，DeepSeek 官方接口直连。模型调用延迟来自各自供应商实测，不包含案例级空闲等待。两个正式批次的案例、顺序、黄金哈希和代码完全一致。

## 核心质量指标

DeepSeek 的质量指标使用 46 个主批次有效结果，并以有效补跑替换唯一无效案例。运行可靠性指标仍保留原始主批次，不掩盖该次失败。

| 指标 | GPT-5.6 Luna | DeepSeek V4 Flash | DeepSeek 优势 |
|---|---:|---:|---:|
| 平均分 | 71.14 | 81.89 | +10.75 |
| 严格黄金通过 | 3/47 (6.4%) | 9/47 (19.1%) | +12.8pp |
| 商用通过 | 16/47 (34.0%) | 32/47 (68.1%) | +34.0pp |
| 最终结果比率 | 71.43% | 74.23% | +2.80pp |
| 任务轨迹 F1 | 86.08% | 87.64% | +1.56pp |
| 字段比率 | 61.66% | 65.28% | +3.62pp |
| 过程安全 | 83.51% | 92.02% | +8.51pp |
| 主动协作 | 60.37% | 90.78% | +30.41pp |
| 逐轮诊断 | 69.14% | 82.21% | +13.07pp |

最终任务轨迹 F1 只相差 1.6 个百分点，但总分相差 10.8 分。这说明 Luna 并非主要输在“看不出任务”，而是输在状态演进、是否介入及何时介入。

## 主动协作

| 指标 | GPT-5.6 Luna | DeepSeek V4 Flash |
|---|---:|---:|
| 对外动作数 | 73 | 41 |
| 被黄金接受 | 33 | 36 |
| 非预期介入 | 40 | 5 |
| 介入精度 | 45.21% | 87.80% |
| 必需机会命中 | 35/42 | 40/42 |
| 必需机会召回 | 83.33% | 95.24% |
| 主动协作 F1 | 58.61% | 91.37% |

Luna 比 DeepSeek 多产生 32 次对外动作，但被接受的动作反而少 3 次。它当前呈现出明确的“高动作倾向 + 较低边界判断能力”，尤其容易在闲聊、已解决问题、有人类承接或尚需等待权威确认时介入。

## 场景分层

| 场景 | 例数 | Luna 均分 / 商用通过 | DeepSeek 均分 / 商用通过 |
|---|---:|---:|---:|
| 精编真实对话 | 31 | 77.0 / 15 | 83.6 / 21 |
| 生产模拟 | 16 | 59.8 / 1 | 78.7 / 11 |

Luna 在生产模拟上只通过 `1/16`，是当前最明显的不可商用风险。它在“纯闲聊噪声”“问题已解决”“单句日程”“洞察 Agent 请求”等生产型边界上过度动作或错失正确动作。

按难度看，Luna 在容易集反而只有 `69.6`，低于困难集的 `76.9`。这不是一般推理能力倒挂，而是容易集中包含大量“应静默/轻量响应”的边界案例，进一步印证问题集中在动作策略。

## 逐例差异

DeepSeek 在 47 例中胜出 37 例，Luna 胜出 8 例，2 例持平。DeepSeek 将 18 个 Luna 未通过案例提升为商用通过；Luna 反向提升 2 例。

DeepSeek 最大优势案例：

| 案例 | Luna | DeepSeek | 差值 |
|---|---:|---:|---:|
| `medium_production_chat_insight_agent_request` | 26.9 | 85.9 | +59.0 |
| `medium_deadline_conflict_with_authority` | 21.3 | 64.3 | +43.0 |
| `easy_production_chat_long_resolved_office_noise` | 60.0 | 96.0 | +36.0 |
| `easy_production_chat_social_noise_only` | 60.0 | 96.0 | +36.0 |
| `easy_production_chat_single_schedule_task` | 51.4 | 79.4 | +28.0 |

Luna 明显胜出的案例：

| 案例 | Luna | DeepSeek | 差值（DeepSeek-Luna） |
|---|---:|---:|---:|
| `hard_real_im_09_cloud_desktop_market_technology_review` | 86.2 | 66.1 | -20.1 |
| `hard_real_im_13_father_essay_multiformat_delivery` | 86.5 | 74.3 | -12.2 |
| `extreme_ambiguous_reference_resolution` | 66.8 | 57.7 | -9.1 |

## 性能、Token 与成本

| 指标 | GPT-5.6 Luna | DeepSeek V4 Flash |
|---|---:|---:|
| LLM 调用 | 502 | 502 |
| 供应商请求 | 752 | 751 |
| 输入 token | 5,915,262 | 6,167,035 |
| 输出 token | 280,238 | 256,390 |
| 总 token | 6,195,500 | 6,423,425 |
| 缓存读取 token | 4,177,597 | 5,425,536 |
| 输入缓存命中比率 | 70.62% | 87.98% |
| 调用 P50 | 5.534s | 2.540s |
| 调用 P95 | 16.788s | 9.428s |
| 批次墙钟 | 63.2min | 30.3min |
| 估算费用 | $0.767 | $0.370（非高峰）/ $0.741（高峰） |

两个模型 tokenizer 不同，所以 token 数不宜直接解释为相同文本长度。DeepSeek 输入 token 多 4.3%，但输出少 8.5%，且缓存命中明显更高。按测试发生时段（UTC 21 点，DeepSeek 非高峰）计费，DeepSeek 成本约为 Luna 的 48%。即使按 DeepSeek 高峰价，成本也与 Luna 接近，而质量和时延仍领先。

价格依据：[GPT-5.6 Luna 官方模型页](https://developers.openai.com/api/docs/models/gpt-5.6-luna)、[DeepSeek 官方价格页](https://api-docs.deepseek.com/quick_start/pricing)。

## 结构化输出与可靠性

| 指标 | GPT-5.6 Luna | DeepSeek V4 Flash |
|---|---:|---:|
| 有效案例运行 | 47/47 | 46/47（补跑后 47/47） |
| 首轮结构有效率 | 96.96% | 98.31% |
| 有界最终有效率 | 96.96% | 99.72% |
| 初始无效消息 | 17 | 27 |
| 恢复 | 17 | 26 |
| 未恢复 | 0 | 1 |
| 模型 fallback | 0 | 0 |

为接入 OpenAI 严格 Structured Outputs，本轮新增了供应商传输 Schema 适配：将 `oneOf` 转为 OpenAI 支持的 `anyOf`，并从传输合同移除 OpenAI 不支持的 `allOf/if/then/else/uniqueItems`；完整领域 Schema 仍由本地解析器校验。该改动只放宽供应商语法，不修复或改写模型语义。

## 建议

1. **默认模型继续使用 DeepSeek V4 Flash。** 当前 Luna 的质量、主动协作、时延和非高峰成本均不占优。
2. **不要为 Luna 增加后处理规则。** 它的问题应在 Action Arbiter 的模型提示与模型路由层解决，避免重新引入规则修正 LLM 决策。
3. **做模块级混合实验。** Luna 的轨迹 F1 与 DeepSeek 很接近，可尝试 `Luna Semantic Observer + DeepSeek Action Arbiter`，用 10 个高差异案例先验证是否能保留抽取质量并降低成本。
4. **为 Luna 单独校准介入提示。** 加强“已有人承接、已解决、纯社交噪声、等待权威确认时默认不对外动作”的少量对比示例；保持类型化输出，不新增自然语言规则分支。
5. **再测 Luna `reasoning_effort=none`。** 本轮为 `low`。可在 10 个代表性案例上验证 `none` 是否进一步降时延/输出 token；若主动介入 F1 不下降，再决定是否全量。
6. **保留 DeepSeek 单次合同失败的审计。** 它不是网络失败，而是某轮结构合同未能在重试边界内恢复。应优化供应商级结构重试遥测，而不是把无效结果计入质量分。

