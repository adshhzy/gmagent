# 建群金标审计与修订版使用说明（2026-09-15）

## 结论与授权边界

用户本轮明确要求检查并修正错误金标。本轮审查当前 participant 连续交互、操作解析和成员编辑共17套公开合成数据：13套新增版本化覆盖层，4套保留原件并记录审计意见。修订46个轮次/案例的评分契约或预期说明，另独立修订25个离线正向模型提案。两类目标有重叠，不能合称71个独立错误或产品修复。

本轮不修改运行时建群逻辑、提示词、通用意图、模型配置、服务或端口。不调用真实LLM。旧数据集、旧报告及 `nonregression_baseline_20260911.json` 保持原字节；默认旧CLI入口保持历史语义。新版本必须显式选择，不能把新分数与历史分数直接排行。

### 修订原则

1. 依据用户原句、完整初始状态、真实前轮约束以及GF-06/22/23，不能依据当前模型答案倒推金标。
2. 默认推荐大小与legacy/explicit硬上限不同；旧数据缺少来源不得改写成default。
3. 模型给出的动作/字段不能由后端补齐。目标超过硬上限、降低上限与旧目标冲突，缺少完整提案时只能原子拒绝/澄清。
4. 被拒的明确要求需要来源可证的非执行待办；澄清不等于允许业务修改。后续改名、查询和改另一个字段不得无故清掉待办。
5. “如果选某人会怎样”是只读解释，不是选择身份，也不是普通无关话题。
6. 取消上限不表示取消精确目标；恢复暂停允许必要生命周期更新，不允许顺带建群/改名单。

## 如何使用修订版

修订文件采用 `participant-gold-revision/1`，不是独立复制的另一套语料。包含原文件名、SHA-256、新版本、审查依据、每项完整before/after。加载器只在内存中合成新版本；不改写原文件，不重置任何真实前轮状态。

跨平台交付保留原始 `baseSha256` 字节哈希，并额外固定 `baseLfSha256`：仅将CRLF转换为LF后计算，不去BOM、不裁剪空白、不重排JSON。原始哈希不匹配时，仅允许这个显式LF哈希匹配；提供LF哈希时即使原始哈希已匹配也必须验证它。旧版未提供LF哈希则仍严格要求原始字节匹配。缺失/非法原始哈希、非法LF哈希或任何非换行内容变化均拒绝。加载不会改写源文件；报告分别保存原始固定哈希、当前实读哈希和匹配方式，单次回放前后仍要求逐字节完全不变。该兼容仅覆盖Git跨平台换行转换，不扩展金标修改权限。

```powershell
# 当前审核后的核心集：离线真实状态机/SQLite回放
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_core_20260915_reviewed_v1.json --output reports/my-reviewed-core.json

# 13套旧/新金标与手工提案并报；有失败/不支持场景即exit 1
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_gold_review.py --require-clean --output reports/my-gold-review.json

# 历史冻结门禁依旧必跑，不接受新基线
.\.venv\Scripts\python.exe -X utf8 scripts/check_group_formation_regressions.py --output reports/my-frozen-gate.json
```

输出文件使用新名字；批量审计器禁止覆盖已有报告或向数据集目录写报告。不加 `--require-clean` 时退出0仅表示审计完成，非产品通过；报告仍保留逐项失败。

原实时评测CLI同样可以显式指定修订版 `--cases`；需要另行授权真实模型测评。本次没有真实语言准确率结果。给同事集成时，分发覆盖层必须同时分发所引用的原文件，哈希不符会拒绝加载。

## 修订范围

| 基础数据集 | 金标/预期说明修订 | 正向离线提案修订 |
|---|---:|---:|
| core | 10 | 1 |
| boundaries | 1 | 0 |
| consistency v2 | 11 | 1 |
| followup semantics | 1 | 10 |
| holdout | 3 | 0 |
| regressions 20260911 | 1 | 0 |
| participant operations | 6 | 1 |
| participant operations holdout | 2 | 0 |
| participant simulator repairs | 1 | 0 |
| semantic guard | 5 | 5 |
| format recovery | 3 | 3 |
| assignment policy | 0 | 4 |
| proposal execution | 2 | 0 |

每项具体旧值、新值、原文来源和原因见 `group_formation_eval/*_20260915_reviewed_v1.json`。其中下游金标只反映正确前轮的应有效果；回放运行仍消费实际状态，失败不会按金标重置。

### 正确业务金标与错误手工提案分开

旧部分正向夹具注入空unrelated、反向replace、把暂停理由写成query、把身份答案写成replace，却要求后台改成成功动作。修订版将这些正向夹具写为人工核对的完整正确提案；旧提案保存在 `fixtureCorrections.before`，并由 `test_original_corrected_fixture_never_gets_backend_semantic_repair` 逐项测试其不被后台改写。

用途夹具使用原金标定义的规范提取值；旧带“为了/用来”的字段输出仍测试原值保真，不要求后台裁剪。此处验证规范值提取/执行契约，不能据此宣称所有带前缀的自然语言表达在语义上错误。

身份回答离线夹具使用明确候选全名和合法add提案，不伪造动态questionId。它验证旧协议完整提案的执行能力，不代表原生typed问题绑定或真实模型理解已改善。

### 待办许可不是修改豁免

新金标字段 `allowPendingRequirementAppend=true` 必须同时满足：

- `expected.action=clarify`、`mutationAllowed=false`、`routeExpected=clarify`；
- 原七字段 `allowClarificationMetadata=true`，并明确正整数 `stateExpected.pendingRequirementCount`；
- 业务字段完全不变；只允许同一草稿追加来源可证的identity/count/count_base待办；
- 旧待办不可改写/删除，messageId、文本分句、身份引用和数量主体独立校验。

原始主分只有明确启用此金标才改变；`legacyStrict*`仍提供旧持久化评分诊断，但它不等于完整旧金标分数。完整旧金标必须独立运行原文件。兼容分数不能代替主分。`field_constraint`复杂待办未纳入这一许可。

## 未擅自修改的项目

- `boundaries_09:2` 条件批准后再改：当前不改人数正确；fallback/只读确认/澄清的反馈契约仍需确定，未因为长期失败就改成当前输出。
- consistency中first/refresh是否属于同一用户意图、以及“来/弄两个Agent”是否必然要求澄清，仍有标注边界争议，保留原金标并列为待评审。
- typed-safety三项保护与删除冲突：有未完成要求持久化契约缺口，但独立评分器尚不能验证复杂field_constraint待办，不扩大许可来消除红项。
- “把Agent全部移除”、数量与推荐的合法组合、带引号的群名、跨语句指代等真实解析/校验缺陷，不改成接受失败。
- field_scope_cap_chat最初怀疑的keep提案，经复核已有显式无效应审计，不足以判为错误；撤回该项拟议修订，原文件不改。
- 成员编辑8段23轮、recovery与field-constraints现行语料未确认需要金标修订。旧归档版本及独立Agent推荐/IM验收集不在本次participant语义修订范围，不能宣称整个仓库所有金标均已证明正确。

## 验证与仍暴露的缺陷

见 [验证报告](../reports/20260915_gold_review_validation.md)。离线分数变化来自金标/夹具修订，不是运行时或模型进步。本轮保留并披露：部分数量冲突漏记待办；更改目标后错误清除仍未执行的上限要求；快捷路径降低上限时仍自动清目标；仅清上限的操作协议能力不足。后续修产品时不得反过来修改这些正确金标。
