# 复合请求最终候选：离线配对独立核验

日期：2026-09-15。本报告仅分析已有离线产物；不调用LLM、不更改语料、评分器或业务代码。

## 结论与证据范围

最终32项配对任务全部完成并通过来源校验。旧13套reviewed语料的711个实际观察案例/版本中，只有 `core_27_latest_nine_utterances_full_chain:5` 从失败转为通过，**没有观察到 pass→fail**。新复合语料从29/36提高到35/36；唯一剩余失败是完整opaque待办与评分器白名单的兼容缺口，实际业务拒绝/保留/撤回行为正确。

这不代表全量pytest已通过、没有契约差异或达到商用指标。冻结门禁仍红，两个边界场景尚不被此回放器支持，真实LLM效果/稳定性必须以同候选的独立live测评为准。

| 项目 | 核验值 |
| --- | --- |
| 基线源码 | `5c00a7a8bfea46704ab7a052d366088b85aa015f` |
| 最终候选源码 | `dfde7d9643267b3e137059b7137d290cb86dfb64` |
| 计划/完成/验证报告 | 32 / 32 / 32 |
| 逐任务events | 32条，全部`measured`，32份报告SHA256与events一致 |
| 测评配置 | offline；legacy；每套每版本单遍；连续回放concurrency=2，独立操作编译concurrency=1；3秒/256输出预算配置 |
| 金标与评分器 | 两版本使用同一冻结输入、同一共享评分器；分析器逐份验证源文件、gold、harness、实际前态标志与完整案例布局 |
| 缺失报告 | 0；`allPlannedReportsPresent=true` |
| 完整覆盖标志 | `overallComplete=false`：仅因boundaries有2段9轮/版本未支持，不是任务缺失或被算成通过 |

主证据：[plan](20260915_compound_v4_offline_plan.json)、[completion](20260915_compound_v4_offline_completed.json)、[events](20260915_compound_v4_offline_events.jsonl)、[独立分析JSON](20260915_compound_v4_offline_analysis.json)。分析JSON在确认目标文件不存在后唯一生成，未覆盖历史报告。

## 相同评分口径下的逐套结果

下表均为实际观察到的通过数/案例数；不能把互相重叠的语料或独立编译案例与连续对话合并成独立样本准确率。

| 数据集 | 基线 | 最终候选 | 逐案例变化 |
| --- | --- | --- | --- |
| core reviewed | 95/99 | 96/99 | 1改善，0退化 |
| followup reviewed | 38/38 | 38/38 | 无变化 |
| assignment policy reviewed | 32/32 | 32/32 | 无变化 |
| boundaries reviewed，已支持部分 | 92/93 | 92/93 | 无变化；另9轮未测/版本 |
| consistency reviewed | 185/200 | 185/200 | 无变化 |
| format recovery reviewed | 40/40 | 40/40 | 无变化 |
| holdout reviewed | 64/65 | 64/65 | 无变化 |
| proposal execution reviewed | 16/16 | 16/16 | 无变化 |
| regressions reviewed | 27/28 | 27/28 | 无变化 |
| semantic guard reviewed | 24/24 | 24/24 | 无变化 |
| isolated operations reviewed | 48/50 | 48/50 | 无变化 |
| isolated operations holdout reviewed | 15/18 | 15/18 | 无变化 |
| simulator repairs reviewed | 8/8 | 8/8 | 无变化 |
| quantity scope，上一轮26轮 | 26/26 | 26/26 | 无变化 |
| compound requests，本轮36轮 | 29/36 | 35/36 | 6改善，0退化 |
| quantity withdrawal language，上一轮18轮 | 18/18 | 18/18 | 无变化 |

旧13套共711个实际案例/版本。除逐案例pass比较，还独立比较了 `errors`、`mismatches`、`stateMismatches`、`falseMutation`、`overEdit`、`unexpectedCreation`；这些诊断字段仅上述core案例发生改善，其余一致。该结论只覆盖本矩阵：例如单独field-constraints旧测试的提案契约变化，不能用这13套的零pass→fail来掩盖。

完整轨迹：core 24/27→25/27；compound 5/9→8/9。每套仅一遍离线，不能称为多次重复稳定性。

## core 95→96具体改善了什么

案例 `core_27_latest_nine_utterances_full_chain:5`：

> 给一些三个Agent的方案

两版本收到完全相同的固定完整提案：

```json
[
  {"op":"count","target":"agent","mode":"exact","value":3,"evidence":"给一些三个Agent的方案"},
  {"op":"recommend","target":null,"mode":"refresh","value":null,"evidence":"给一些三个Agent的方案"}
]
```

基线拒绝整批，实际action=clarify、effectiveOperations为空。最终候选允许该明确数量＋方案请求，action=edit，审计中两项动作完整保留，`noEffectOperationIndices=[]`。保存目标仍为3、上限仍为3；没有用人数3补造方案套数，也没有删除recommend后伪称成功。

证据：[基线core](20260915_compound_v4_offline_core_r1_baseline_legacy.json)、[候选core](20260915_compound_v4_offline_core_r1_current_legacy.json)。

core仍失败的3轮：

- `core_07_lower_ceiling_releases_old_target:1`：仍为`false_mutation`；目标/上限状态无错，完整未执行要求的opaque保留未获评分器豁免。
- `core_10_more_schemes_not_more_agents:1/2`：旧固定提案对原句明确的两套/五套方案仍输出recommend的`value=null`，且第一轮没有完整表达每套人数。候选继续拒绝，不从原句规则补参数；第二轮消费实际前态，仍失败。修复合法复合协议不能等同于修复这些不完整的固定模型输出。

## 新36轮的改善与剩余失败

6个改善案例全部保留真实前态：

1. `compound_keep_human_total_limits:1`：真人上限和总成员上限分别保持，再查询；不把“也保持”误判成未决数量或生成查询待办。
2. 同段第2、3、4轮：先前错误待办不再污染后续解除真人上限、保留总目标及名单查询。这是第1轮修复带来的连续收益，不是4个独立根因修复。
3. `compound_defer_compare_select:4`：“别急着建，解释下第二个方案为什么合适”；独立原因查询不再误伤完整defer授权。
4. `compound_denial_polite_clear_query:1`：“不能取消Agent上限，看看现在的数量”；模型明确keep与query分别成立，不清上限、不丢查询。

证据：[基线36轮](20260915_compound_v4_offline_extra_conversations_compound_requests_20260915_v1_r1_baseline_legacy.json)、[候选36轮](20260915_compound_v4_offline_extra_conversations_compound_requests_20260915_v1_r1_current_legacy.json)。

### 唯一剩余失败：opaque评分器形状支持缺口

`compound_atomic_conflict_with_name:1`原句：

> Agent总共三个，群名改为扩编讨论群

真实初态为目标2、硬上限2、群名“技术洞察群”。候选行为及持久化独立检查：

- 整批拒绝，仍为2/2/旧群名；20个业务字段与seed完全相同，`businessFieldsChanged=[]`、`persistedMutation=false`，审计effectiveOperations为空；未调用推荐、未创建群。
- 完整保留一条非执行待办：`text`等于整句，`reason=count`，`quantityTargets=[agent]`，`opaque=true`；没有只保留数量前缀丢掉改名。
- 实际新增持久字段仅为 `issues/parserMode/pendingQuestions/pendingRequirements/revision/routingTrace/sourceMessageIds`。
- 第2轮只读查询，所有持久字段零变化，待办内容及ID完全相同；第3轮明确撤回后待办才归零；第4轮执行新的无冲突完整提案，才变成“小组讨论群”。推荐调用次数为 `[0,0,0,1]`，四轮创建数均0。

评分器 `_pending_requirement_append_allowed` 的既有允许键集合未包含`opaque`，因此本轮仍得到 `errors=[false_mutation]`、`stateMismatches=[]`。没有修改评分器、金标、删除待办或将该案例强行标为通过；35/36保持原始严格成绩。相关pytest已把聚合`assert not failures`移到末尾，使上述业务/待办安全断言先执行，最后仍如实失败。

## 群名与推荐用途修复：主分数未覆盖的效果

相同atomic场景第4轮，两版本持久purpose均为“LLM自进化技术分析洞察”、群名均为“小组讨论群”。但是：

- 基线agentRequest及推荐brief.goal错误以“群用途：小组讨论群”开头。
- 最终候选正确以“群用途：LLM自进化技术分析洞察”开头。

该字段来源修复不改变本案例既有主评分，但纠正了推荐实际使用的目标上下文。它没有改写模型purpose/name字段，只修复空历史Agent请求时推荐输入选择了错误业务字段的问题；已有丰富历史agentRequest不批量迁移、不一概丢弃。独立推荐输入测试补足了此前只校验持久purpose不足以发现问题的观测缺口。

## 冻结门禁与上一轮比较

使用正式最终门禁[本轮guarded gate](20260915_compound_guarded_final_gate.json)，对照[上一轮quantity v3 gate](20260915_quantity_scope_v3_frozen_gate.json)：

| 冻结原金标套件 | 上一轮 | 本轮 |
| --- | --- | --- |
| core原版 | 86/99 | 87/99 |
| boundaries已支持部分 | 91/93 | 91/93 |
| regressions原版 | 27/28 | 27/28 |

core只消除了 `core_27_latest_nine_utterances_full_chain:5` 的失败；没有增加problem ID，其余错误签名不因总分提高而豁免。boundaries与regressions的完整门禁条目内容和上一轮一致。`noRegressions=false`、`allSuitesPassed=false`均仍保留；这是与更早冻结基线的差距，不能宣称门禁通过。

两个未支持边界场景仍是 `boundaries_21_duplicate_message_no_double_delta` 和 `boundaries_22_stale_card_confirmation`，共9轮/版本；它们没有变成通过。

正式[相关pytest XML](20260915_compound_guarded_final_pytest.xml)另有2427个唯一节点、2413通过、14失败：8个上一轮失败、4个field-guard严格契约变化、1个count＋recommend旧拒绝期待、1个新增opaque评分缺口。此前中间报告的prompt精确字符串失败已修复，不能再列为最终未解决项；也不能把最终14个失败都称为历史已有。

## 解释边界

- 本报告不是LLM理解准确率、真实推荐质量、真实IM创建或邀请验收；固定输出正确不证明模型会生成它。
- 3秒/256输出token是配置而非本次付费模型消耗，本轮离线没有真实模型性能/费用结论。
- 旧固定提案缺参数与新严格协议不兼容时继续拒绝；不能为了主分数去补模型参数、删兄弟项或接受新基线。
- 下一阶段应分别处理完整提案的模型生成率、独立评分器对完整来源opaque的版本化支持，以及旧测试契约审核；不得把这三种变化混记为同一种模型效果提升。

复现分析命令（输出路径须另取唯一新名，原报告不可覆盖）：

```powershell
D:/dev/MAOS/gmagent/.venv/Scripts/python.exe -X utf8 scripts/analyze_participant_reviewed_matrix.py --plan reports/20260915_compound_v4_offline_plan.json --output reports/<new-unique-analysis-name>.json
```
