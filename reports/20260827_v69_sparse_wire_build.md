# V6.9 Sparse Wire 构建报告

## 完成范围

- Semantic Observer 和 Action Arbiter 默认启用 V6.9 稀疏 Provider Wire。
- V6.5 领域合同、Reducer、Compiler、持久化和对外 API 不变。
- 增加 wire-only 回退、动态输出预算、失败重试 Token 累计及调用元数据。
- 将 Semantic Schema、Parser、Projection、Runtime 分离，并用架构测试限制文件体积。
- 保留 `silence_risk / interruption_cost` 作为模型所有的主动协作权衡，不使用规则改动作。

## DeepSeek 官方实测

### 同例 rich/sparse A/B（2 例）

| 指标 | V6.5 rich | V6.9 sparse | 变化 |
|---|---:|---:|---:|
| 总分 | 89.6 | 89.6 | 持平 |
| 输出 Token | 4,742 | 3,167 | -33.2% |
| 输入 Token | 105,336 | 101,404 | -3.7% |
| 首轮/有界结构化成功 | 100% / 100% | 100% / 100% | 持平 |
| P50 | 2,058.5 ms | 1,819.5 ms | -11.6% |
| P95 | 8,466 ms | 4,707 ms | -44.4% |

### 代表性核心场景（6 例）与 V6.8 Full95 同案例切片

| 指标 | V6.8 | V6.9 | 变化 |
|---|---:|---:|---:|
| 平均总分 | 79.0 | 81.5 | +2.5 |
| 输出 Token | 53,087 | 32,755 | -38.3% |
| 输入 Token | 787,651 | 796,129 | +1.1% |
| 全部结构化首轮成功 | 94.2% | 97.8% | +3.6pp |
| 全部结构化有界成功 | 97.7% | 100% | +2.3pp |
| Action 首轮/有界成功 | 84% / 92% | 93.1% / 100% | +9.1pp / +8pp |
| Action 错误 | 2 | 0 | -2 |
| P50 | 4,647 ms | 3,039 ms | -34.6% |
| P95 | 13,238 ms | 7,829 ms | -40.9% |
| 运行时长 | 410.8 s | 234.3 s | -43.0% |

旧版本 usage 未累计被结构校验拒绝的 Provider 输出，V6.9 已修正该口径，因此表中的成本收益不是
由漏记失败请求造成的；旧成本反而仍可能被低估。

主动协作回归三次中，有益建议命中 2/3、过度介入 0/3。该结果支持保留显式沉默风险和打扰成本，
同时也表明有益但非必需建议仍有模型方差，后续应继续通过代表性黄金集监控，而不应增加关键词规则强推。

## 原始运行

- Rich A/B：`evaluation_runs_v69_rich_ab/20260826T195224Z_8d5806a3`
- Sparse A/B：`evaluation_runs_v69_sparse_smoke_r3/20260826T195830Z_2b73ce81`
- V6.9 代表集：`evaluation_runs_v69_sparse_representative7_r2/20260826T200700Z_63897319`
- 主动协作三次回归：`evaluation_runs_v69_sparse_beneficial_r3/20260826T201334Z_c506d756`
