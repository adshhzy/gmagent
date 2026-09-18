# 意图识别版本与证据登记

维护规则：实现、行为合同、模型评测结果分别版本化；候选不自动成为默认。历史报告与冻结金标只读，负向结果不覆盖。模型/供应商/运行日期不同的成绩不冒充严格因果对照。

## 当前开发线（2026-09-16）

工作目录：`D:/dev/MAOS/gmagent-v696-narrow-20260915`。当前开发分支：`codex/v696-independent-entry-i12-20260916`；I1/I1.1原分支及标签保留。

| 版本 | 源码定位 | 文档与证据 | 状态 |
|---|---|---|---|
| V6.9.6 历史行为基线 | `fb1451c1` | [历史比较及来源](../reports/SERVICE_ENTRY_HISTORY_AND_DELTA_20260916.md) | 历史参考，不是当日模型复测 |
| I1阶段 legacy＋PC1 | `ef489d9c`，N1 关闭 | [PC1 与历史差异审计](../reports/SERVICE_ENTRY_HISTORY_AND_DELTA_20260916.md) | 先前旧链对照；I1.1另包含共有安全修复，不等同该源码 |
| N1 窄入口 | 初版 `65c78553`；后续至 `ef489d9c` | [技术合同](v696-narrow-oneshot-n1.md)、[N1.2.3 测评](../reports/NARROW_N123_PROTOCOL_20260915_RESULT.md) | 共享 Observer 输出的既有实验；保留 |
| Shadow P1 | `experiments/service_lane_shadow_v1/`，随 `be650f6a` 保存 | [测评](../reports/SERVICE_LANE_SHADOW_RESULT_20260916.md)、[复核](../reports/SERVICE_LANE_SHADOW_REVIEW_20260916.md) | 真人误接等负向，拒绝晋级；冻结 |
| I1 A/B | `cb92b5d1`，新 `independent_entry/` | [技术合同](v696-independent-entry-i1.md)、[原停门报告](../reports/INDEPENDENT_ENTRY_I1_RESULT_20260916.md)、[完整19例对照](../reports/INDEPENDENT_ENTRY_I1_COMPLETION19_20260916.md) | 控制24/24通过；按用户要求续完19例×2、75消息×2，仍不晋级、默认关闭 |
| I1.1 | 冻结`0187ce1c`；父快照`75e1489f` | [技术合同](v696-independent-entry-i11.md)、[完整测评](../reports/INDEPENDENT_ENTRY_I11_COMPLETION19_20260916.md)、[授权边界](I11_EXECUTION_AUTHORITY_CONTRACT.md)、[运行态一致性](I11_EXECUTION_CONSISTENCY_CONTRACT.md) | 8控制＋19例×2完整完成；4/4短任务正规受理，同8例协作F1 92.31%与当日off一致；仍有生命周期/时延欠账，候选默认off，不部署 |
| I1.2 | 冻结`812172ec`；父快照`19e2cdcc`；候选标签`candidate/independent-entry-i12-20260916` | [技术合同](v696-independent-entry-i12.md)、[完整测评](../reports/INDEPENDENT_ENTRY_I12_COMPLETION_20260916.md) | 完整19＋5＋2双臂共52首轮；重试/验收有改善，主动协作F1降至54.55%、不晋级；默认legacy/off，未部署 |

S1、O1.1、V7 等更早尝试的具体 SHA、职责与测评口径详见[历史方案审计](../reports/SERVICE_ENTRY_HISTORY_AND_DELTA_20260916.md)，不将其失败经验抹去或重新命名为新方案。

## 快照与回退

### 2026-09-18 I14r8 全量交付审查

当前隔离开发分支 `codex/v696-lifecycle-i14r8-20260918`，不是上文9月16日旧分支。
源码冻结 `0a92ae68`，标签 `candidate/lifecycle-i14r8-20260918`；父版 I14r7 `d40be152`，安全标签 `safety/pre-lifecycle-i14r8-20260918`。
128首轮尝试留档，119黄金全量中108完整、102模型有效；同24例局部改善但执行一致性/真实长聊有阻塞，**不晋级**。
推荐V6.9.6 `fb1451c1`仅作保守集成测试，不能据此承诺新的一句话及完整生命周期能力。
[技术说明](v696-lifecycle-i14r8.md)、[全量报告和版本建议](../reports/I14R8_DELIVERY_RECOMMENDATION_20260918.md)、[今后全面评测约定](intent-integration-release-evaluation-policy.md)。本地保存不表示已推送。

- I1.2父快照：`safety/pre-independent-entry-i12-20260916`→`19e2cdcc`；候选`candidate/independent-entry-i12-20260916`→`812172ec`。该行为候选不晋级，`not-promoted/independent-entry-i12-20260916`保留同一源码；生命周期回退开关为`GM_AGENT_LIFECYCLE_CONTRACT_VERSION=legacy`，不会撤销共用工程安全代码。
- 本轮改动前运行时代码：`ef489d9c`。
- 包含此前未跟踪实验、报告、脚本和测试的完整本地安全提交：`be650f6a`。
- 对应本地标签：`safety/pre-independent-entry-i1-20260916`。
- I1 源码冻结标签：`candidate/independent-entry-i1-20260916`，提交 `cb92b5d1`；停门状态另以 `rejected/independent-entry-i1-20260916` 标记，保留原候选标签，不篡改历史。
- I1.1父快照：`safety/pre-independent-entry-i11-20260916`→`75e1489f`；源码候选标签：`candidate/independent-entry-i11-20260916`→`0187ce1c`。本轮off包含新的共有权限和运行态修复，复现原I1需检出原标签。
- 业务开关回退：`GM_AGENT_INDEPENDENT_ENTRY_VERSION=off`，并明确 `GM_AGENT_ONESHOT_ENTRY_VERSION=legacy`。这恢复本轮 legacy＋PC1 对照路径，不恢复历史 V6.9.6 的所有源码。
- 源码回退：在新工作树检出安全标签，不对当前工作区执行强制 reset/checkout，不删除实验记录，不影响其他目录服务。
- Git 标签/提交只表示可重现状态，不代表模型效果达标、GitHub 已同步或已部署。远端交付须另外核对实际 push 结果。

## 每轮证据要求

冻结前登记源码指纹、Prompt/Schema/输入差异、模型参数、案例来源、预算与停门。运行后记录已调用次数、有效样本、首发/追问/主动协作分项、tokens、时延和未测项。源码冻结后若修正影响模型行为，建立新候选与计划，不覆盖已跑结果。

用户于2026-09-16要求诊断测试做完，不因隔离的模型负向过早停止。I1续测器提交`d497458f`只调整评测，不改变`cb92b5d1`业务源码；新计划链接旧证据及剩余预算，复用原3例、补16例，每臂单次。原停止记录不可抹去。实际已完成、语义正确、可部署分别统计；安全隔离或真实费用/环境故障仍需处理，不能为了“跑完”解除安全校验或接通真实执行器。
