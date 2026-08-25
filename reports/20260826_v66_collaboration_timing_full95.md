# V6.6 协作时机与成本改造 Full95 报告

日期：2026-08-26

模型：DeepSeek 官方 `deepseek:deepseek-v4-flash`，思考模式关闭

评分：v2.10，`auto_authorized`，Mock/fallback 关闭

最终任务：`evaluation_runs_v66_collaboration_timing_r9_final_full95/20260825T160748Z_1909db47`

执行：95 例 × 1 次，案例并发 2、单群消息严格串行

## 结论

V6.6 达成了本阶段的“减少过度介入、降低成本、提高契约恢复率”目标，但没有超过 V6.5 R33 的综合质量与主动协作召回。
它应保存为可回退的精度/成本阶段基线；综合历史最佳继续使用 V6.5 R33。

## 核心对比

| 指标 | V6.5 R33 综合最佳 | V6.6 R4 中间候选 | V6.6 R9 最终 |
|---|---:|---:|---:|
| 有效运行 | 94/95 | 94/95 | **95/95** |
| 有效均分 | **87.7** | 84.7 | 85.7 |
| 有效通过率 | **56.38%** | 45.74% | 46.32% |
| 必需机会 | **62/65（95.38%）** | 56/67（83.58%） | 55/67（82.09%） |
| 有益机会 | **3/7** | 1/6 | 1/7 |
| 对外介入 Precision | 95.24% | 92.73% | **100%** |
| 非预期介入 | 3 | 4 | **0** |
| 重复介入 | 0 | 0 | **0** |
| Action 首轮/有界有效率 | 96.82% / 98.20% | 87.01% / 95.59% | 92.23% / 97.99% |
| 总 token | 11,155,531 | **9,443,862** | 9,839,144 |
| token/调用 | 14,265.4 | **12,076.5** | 12,582.0 |
| cache read ratio | 78.49% | 80.48% | **83.09%** |
| P50 / P95 | 8,541 / 13,080 ms | 4,169 / 10,829 ms | **4,089 / 10,456 ms** |

R9 相对 R33：总 token 和 token/调用均降低 11.80%，P50 降低 52.13%，P95 降低 20.06%，缓存读比例提高 4.60 个百分点；
均分下降 2.0，必需召回下降 13.29 个百分点。R9 的 95/95 有效包括 62 条初始无效 Observation 全部恢复，未恢复数为 0。

## 本轮实现

1. `InteractionProposal.purpose` 区分回答、消歧、授权、协调、风险、能力推荐、执行确认和图预览。
2. `work_readiness.collaboration_state` 显式区分 insufficient、provisional、actionable、human_closing、executing；actionable 表示 GM 动作有价值，不再等同“无人执行”。
3. 新增 typed Action cost gate；普通状态/事实更新不调用 Arbiter，启动、生命周期、阻断、风险、图和协作请求仍保留。
4. 初次 Action 与协议修订共用同一验证栈；重复 active execution 不允许通过 revision 改成重复建议。
5. 删除会强制 LLM 发言的 blocker/conflict Schema 和粗粒度 intervention history；有限层只拒绝字段矛盾，不生成替代动作。
6. 补齐非法 work identity、标量 `add`、根层额外字段等 Observation 定向恢复；合法 ID 由 runtime options 提供，不从标题猜测。
7. `snapshot.llmCalls[]` 新增 Arbiter 调用/跳过原因和 prompt budget，便于诊断成本。

## 有效差异

- 期限冲突与权限漂移案例稳定恢复：最终 2 例 × 2 次门禁达到 4/4 必需机会、100% Precision、0 unexpected。
- `extreme_production_chat_campaign_pivot` 相对 R33 提升 19.3 分；三工作流、四轨事故、真实成员画像、表格采集等也有 5–7 分提升。
- 过度介入从 3 次降为 0，且 29 次 Agent 派发、24 次群消息、2 次建议全部落在黄金允许窗口。
- 结构恢复没有放宽身份或枚举合同：62 条初始错误全部由同一 Observer 有界修复，未恢复为 0。

## 负向差异与失败簇

12 个未完全满足的 required opportunity 包含：

- 4 个歧义案例输出了正确类型的群消息，但澄清覆盖不完整，只得到 partial；
- 4 个 Agent suggestion/revision 案例过度保守，没有形成建议或派发；
- `rim17_012`、`rim08_011`、`rim16_012` 等受最终 Action/Revision 合同失败影响；
- 已解决 allowlist 的协调机会漏失。

R9 仍有 5 个最终 Action 错误、3 个 Action Revision 错误，主要为 `ready start` 未给效果、`actionable` 却为空动作，以及用户图
授权修订仍试图执行。显著回退包括 `easy_real_im_17`（-45.0）、`hard_real_im_01`（-42.3）、两个 Agent revision/suggestion
生成案例（约 -20）以及两个用户定义多 Agent 图确认案例（-14.5 至 -19.9）。这说明下一阶段不应继续扩大静默 Prompt，而应提高
同一 Arbiter 对“既有工作修订、完整用户图确认、建议而非直接执行”的合法动作闭合能力。

## 下一阶段建议

1. 将 Action 结构修复从通用错误字符串升级为小型 typed repair context：保留原决策、冲突字段、合法 action/purpose 组合和被拒 proposal ID；仍由同一 Arbiter 修订，不引入第二语义权威。
2. 为用户图确认与既有 AgentTask revision 建立独立 provider schema variant，使“预览/请授权/更新既有执行”在生成前即可表达，减少 revision 后再次违反 start consistency。
3. 让歧义机会的可观察合同显式包含候选 work refs，评测和运行态都检查澄清是否覆盖全部可信候选，而不是只判断发了群消息。
4. 对 12 个失败机会建立固定回归集，每项至少 3 次；门槛为 required recall ≥ 90%、Precision ≥ 98%、unexpected ≤ 1，再决定是否替代 R33。

上述建议都不要求自然语言正则、规则生成群回复或新增大模块；目标是提高 LLM 可表达性与有界修订成功率。
