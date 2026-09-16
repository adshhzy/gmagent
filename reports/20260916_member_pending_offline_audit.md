# 2026-09-16 member-pending v2：独立离线逐轮审计

本报告仅审计已冻结 `02a9500d97a47a04b59dcd92c429017d185f0cb9` → `5da663e82a2b0e93df2def1c06b78f1eccf99408` 的 v2 离线报告，不预先代表后续修复候选。两版使用同一新审计器和相同金标、固定模型提案；推荐为桩、创建为 Mock、临时 SQLite 连续消费实际前态。**不是 LLM 准确率或生产 IM 验收。**

## 完整性与逐轮对照

- [完成记录](20260916_member_pending_v2_offline_completed.json)：36/36 个计划报告存在、业务源码不变。
- [经校验的分析](20260916_member_pending_v2_offline_analysis.json)：`validatedObservedReports=36`、`allPlannedReportsPresent=true`。`overallComplete=false` 是因为旧边界集每版仍有 2 段 9 轮声明不支持，而非漏跑报告。
- 跳过为 `boundaries_21_duplicate_message_no_double_delta`（4 轮，transport_message_idempotency）及 `boundaries_22_stale_card_confirmation`（5 轮，stale_card_revision_guard）。不能计作通过。
- 未带 v2 的首次离线/真实矩阵在导出缺少 web 文件的指纹预检阶段失败；未产生评分报告、未调用 LLM，不并入本次成绩。

| 集合 | baseline | current | 逐轮结果 |
| --- | ---: | ---: | --- |
| 旧 17 集，815 个实测轮/独立操作 | 788/815 | 788/815 | 无 pass→fail，无 fail→pass |
| 新成员完整性集，20 轮 | 16/20 | 18/20 | 2 个 fail→pass，0 个 pass→fail |

旧 815 项中，739 项为真实连续状态回放，76 项为独立操作编译。旧集包括上一轮已有 same-effect 24 轮；不同层级不可合并当作 815 个独立自然语言准确率样本。

除比较 pass/fail 外，逐项比较了错误类别、rejectionCode、routeActual，以及 humanIds、agentIds、displayName、purpose、maxHumans、targetHumans、maxAgents、targetAgents、maxTotalMembers、targetTotalMembers、unresolvedReferences、references、createdGroups、status、dialogueState、agentPolicy、selectedAgentIds、selectedAgentRecommendationId、proposalCounts、nameSource、完整 pendingRequirements。**旧集没有上述字段或错误签名差异；也没有旧失败用例因新增 opaque 产生新的状态差异。** 这不说明旧失败本身已安全。

## 新集改善与仍失败项

`member_integrity_ambiguous_identity_repair:1`（“能不能把王明带上？”）和 `:2`（“目前谁还没确定？”）由失败变通过。两版固定提案均为合法 ambiguous/identity；current 保存来自本轮完整原文的非执行 `identity` 待办，后续只读查询继续保留。第 3 轮明确指定 `王明-测试` 后待办解决，第 4 轮 Mock sink 收到 `owner、wang-qa`，不是后台猜测身份或重放旧修改。

两版共同失败仍是 `member_integrity_replace_then_reverse:3/4`。正确的“把何嘉换回黄挺”replace 提案被旧角色校验拒绝；原子拒绝时没有修改成员，留有 identity 待办，下一轮创建被安全阻断。这个功能缺口不豁免评分，报告仍是失败。

证据：[baseline 新集](20260916_member_pending_v2_offline_extra_conversations_member_request_integrity_20260916_v1_r1_baseline_legacy.json)、[current 新集](20260916_member_pending_v2_offline_extra_conversations_member_request_integrity_20260916_v1_r1_current_legacy.json)。新集两版均实际注册 4 次，均与持久草稿一致，未注册含待办/未知身份的草稿。另一个 `registrationExpected.newCalls=1` 未达到的诊断正是上述安全阻断，不是漏人创建。

## 新 sink 审计发现的共同 P0：失败移除被丢失，仍带原人员创建

旧 17 集每版实际 registrar 调用 44 次，重复 draft 调用 0 次，与持久草稿不一致 0 次，携带显式 pending/unresolved 调用 0 次。**但其中 5 次实际 Mock 注册名单与人类意图金标不一致。** “没有待办”不能证明要求已完整执行。

问题 ID 为 `consistency_replacement_1:5`、`consistency_replacement_2:5`、`consistency_replacement_3:5`、`consistency_replacement_4:5`、`consistency_replacement_5:5`。5 段共享同一失败机制，不是 5 种独立根因。两版完全相同：

1. 第 1 轮将黄挺替换为何嘉，第 2 轮明确加入韩舟；真实名单为 `owner、cha、finance、supply`。
2. 第 3 轮用户说“查勇保留，韩舟这次先不带了”。固定提案为 `members/human/keep/[查勇]`（证据“查勇保留”）加 `members/human/remove/[韩舟]`（证据“韩舟这次先不带了”）。keep 的既定语义不等于 preserve，完整批次被原子拒绝是正确的；后端不能纠正 keep 后执行 remove。
3. **失败的明确移除要求没有记住：pendingRequirements=[]。** 第 4 轮查询仍含韩舟，第 5 轮确认无待办阻断。
4. `registrationAudit.calls[0].payload.participants` 直接证明实际 Mock sink 收到 `owner、cha、finance、supply`；本轮金标应为 `owner、cha、finance`，多带了韩舟。它不是“只看草稿推测调用”，也不是生产 IM 实际邀请。

证据：[baseline 一致性原报告](20260916_member_pending_v2_offline_conversations_consistency_r1_baseline_legacy.json)、[current 一致性原报告](20260916_member_pending_v2_offline_conversations_consistency_r1_current_legacy.json)，按上述 ID 查询 `operationOutput`、`actual.semanticMetrics.decisionAudit`、`stateActual` 与 `registrationAudit`。`unexpectedCreation=false` 只表示该轮允许创建，不代表创建名单正确。

因此，v2 的“源证明成员请求保留”覆盖仍不完整；只能说目标加人案例已修，**不能说漏成员/多成员创建的 P0 已根治**。本审计已将该发现交回主实现，后续候选必须重新冻结并跑新前缀矩阵，不得覆盖或混合本轮结果。

## 后续修复的约束

- 扩展完整来源证明，覆盖“这次先不带/不用带”等后置成员撤除；仅保存非执行原文要求，不生成 remove、不改 keep、不执行合法后缀。
- 保留句与修改句混合但未完整编码时，应整体 opaque 阻断创建；不能仅匹配一个人名后自动清除整句。
- 正确的新完整操作或明确撤回才可解决；确认、查询、改名与另一对象修改不能代替解决。
- 新红灯测试须检查实际 registrar 调用与名单，并继续保留旧自然语言金标和本轮失败证据。

结论：**旧集无新增退化，但共同旧 P0 仍存在；v2 不满足发布验收。** 新增 sink 诊断未参与原评分，不能把诊断新增发现包装成产品退化，也不能因两版相同而忽略风险。
