# 2026-09-15 建群金标审核验证

本轮仅修改评测数据版本、离线夹具、加载/评分工具与文档，未修改任何运行时建群/通用意图模块。旧语料/历史报告/冻结基线不变；未调用真实LLM，未部署重启，不是商用验收。

## 验证

- 修订版本加载、来源哈希、原文/初态保持、旧错误提案不改写、待办追加安全及现有评测器：**164 passed**，`20260915_gold_review_targeted_portable.xml`。包括8条真实SQLite同名待办前态下的replace/ambiguous负例，验证整份持久草稿不变且后续确认仍阻断；另含13条换行符兼容与严格拒绝回归。
- 扩展建群pytest：**281 passed、3 failed**，`20260915_gold_review_related.xml`。三项均为原有失败：旧单轮数量聚合、旧模拟器数量聚合、冻结门禁聚合；没有为本次审计改为xfail/skip。
- 冻结门禁前后JSON逐字段完全相等：core86/99、boundaries91/93、regressions28/28；仍`noRegressions=false`、`allSuitesPassed=false`，两项不支持场景未执行。
- 13套修订版与原版逐套离线比较，46个金标/说明修订、25个离线提案修订。所有基础文件哈希保持。完整证据：`20260915_gold_review_comparison_portable.json`。`--require-clean`预期退出1，不能把审计成功当产品全过。清洁门禁额外要求两侧源码及修订文件评测前后不变，缺失观测不算稳定通过。
- 补充跨平台校验：原字节哈希保留，另固定仅CRLF→LF的哈希，避免Git换行转换导致同事无法加载；正文、BOM、额外空白、孤立CR仍拒绝。最终冻结门禁 `20260915_gold_review_portable_gate.json` 与本轮修订前结果完全一致。换行兼容补丁前后的13套逐项成绩与失败清单一致。

## 离线旧/新结果

| 集合 | 旧金标/夹具 | 修订金标/夹具 |
|---|---:|---:|
| core | 86/99 | 94/99 |
| boundaries | 91/93 | 92/93 |
| consistency | 175/200 | 179/200 |
| followup | 22/38 | 38/38 |
| holdout | 62/65 | 63/65 |
| regressions | 28/28 | 27/28 |
| format recovery | 28/40 | 40/40 |
| semantic guard | 8/24 | 24/24 |
| assignment policy | 24/32 | 32/32 |
| proposal execution | 16/16 | 14/16 |
| operations | 49/50 | 48/50 |
| operations holdout | 14/18 | 15/18 |
| simulator repairs | 7/8 | 8/8 |

这不是代码A/B，更不是LLM前后准确率；原始人工提案与新正确人工提案不同，评分契约也经明确审查改变。语料间存在重叠，禁止把合计轮数当独立语言样本。旧/新完整轨迹都使用各自实际前轮持久状态，不按金标重置。

## 新版金标揭示但未修产品的失分

以下6个轮次从旧评分通过变成修订评分失败，全部保留：

- core_07:3：上轮只改目标却丢掉未执行的上限要求，查询阶段暴露待办缺失（core_07:2亦失败）。
- execution_preserve_explicit_cap:1、execution_legacy_cap_guard:1：冲突已澄清但没有保存明确人数待办。
- reg_07:3：快捷路径下调上限时仍自动清除目标，新契约禁止这种跨字段隐改。
- clear_human_limit、clear_agent_limit：旧clear提案会额外清掉精确目标，而原句只授权取消上限。

其他未修失败包含合法数量/推荐组合被拒、部分人数冲突待办缺失、替换后的移除指令被拒、引用群名/指代/人数范围校验，以及条件句路由待定。它们不得以金标修订名义改为成功。

## 审计中撤回与保留

初版定向测试1失败来自对field_scope_cap_chat原keep提案的错误假设；复核它有显式无效应操作审计后撤回这项不充分的修订，而非改业务代码来满足负例。保留 `20260915_gold_review_targeted.xml` 原失败记录。中间比较报告也保留，本轮最终以 `20260915_gold_review_comparison_portable.json` 和 `20260915_gold_review_targeted_portable.xml` 为准。

三个typed-safety复杂field_constraint待办、条件批准句的反馈形式、first/refresh模式边界与口语“来两个”的标注仍列待评审/评分能力欠账，未使用宽泛action或mutation许可换分。详见[使用说明](../docs/group-formation-gold-review-20260915.md)。

## 交付范围

仅同步本轮审核覆盖层、评测工具、测试、说明及脱敏离线报告至 `codex/group-formation-integration-20260911`。主工作区的通用意图/UI等无关修改不纳入提交。开发候选同步不授权合并、部署或重启；本轮没有真实语言性能结论。
