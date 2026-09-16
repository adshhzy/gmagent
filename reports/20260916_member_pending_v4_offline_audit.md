# 2026-09-16 member-pending v4：最终候选独立离线审计

本报告只使用 v4 新生成的配对回放：baseline `02a9500d97a47a04b59dcd92c429017d185f0cb9`，current `94578e1d701a5eab1541bb36d01962d023c6eb6d`。v2/v3 是中间候选，不复用它们的成绩。两版共用相同冻结金标和审计器，模型提案为固定夹具，推荐为桩、创建为 Mock，所有连续轮次消费真实前轮 SQLite 状态。**这不是 LLM 准确率或生产 IM 验收。**

## 1. 证据完整性

- [计划](20260916_member_pending_v4_offline_plan.json)、[完成记录](20260916_member_pending_v4_offline_completed.json)、[校验分析](20260916_member_pending_v4_offline_analysis.json)：36/36 报告齐全且已校验，缺失报告 0，业务源变更 0，LLM 调用 0。
- `allPlannedReportsPresent=true`；`overallComplete=false` 仍是旧边界集每版 2 段 9 轮声明不支持，并非报告缺失。
- 未测场景：`boundaries_21_duplicate_message_no_double_delta`（4 轮，transport_message_idempotency）与 `boundaries_22_stale_card_confirmation`（5 轮，stale_card_revision_guard）。两版相同，不能把这些轮次计作通过。
- 旧 17 集实际 815 项，其中 739 项为连续状态回放、76 项为独立操作编译。另有新集 5 段 20 轮。不同层级及重复衍生语料不作为独立自然语言样本相加。

## 2. 原评分与逐轮防退化

| 集合 | baseline | current | 配对结果 |
| --- | ---: | ---: | --- |
| 旧 17 集，815 项 | 788/815 | 788/815 | 0 pass→fail；0 fail→pass |
| 新成员完整性集，20 轮 | 16/20 | 18/20 | 2 fail→pass；0 pass→fail |

原 `passed/errors` 未因新增 registrationAudit 改变，旧金标、冻结基线和错误提案没有被重写。旧集 27 项失败继续失败；新集另有 2 项共同失败。

除 pass/fail 外，逐项比较了错误类别、rejectionCode、routeActual 和 21 个关键状态字段：完整 pendingRequirements、humanIds、agentIds、displayName、purpose、maxHumans、targetHumans、maxAgents、targetAgents、maxTotalMembers、targetTotalMembers、unresolvedReferences、references、createdGroups、status、dialogueState、agentPolicy、selectedAgentIds、selectedAgentRecommendationId、proposalCounts、nameSource。再检查了 participants、unresolved、maxAgentsSource、agentTargetPolicy、agentRequest、完整 agentRecommendation、agentSelectionMode、manualAgentBrief、memberEditReceipt、customAgentSummary、agentRecommendationError、issues、parserMode、executionMode、groupKey、externalGroupId、pendingQuestions、sourceMessageIds、operationNotice、各人数/待办派生计数及 revision。

**旧集只有 `consistency_replacement_{1..5}:3/4/5` 共 15 个既有失败发生状态变化；没有新增错误/路由签名差异。** 这些变化是保留非执行要求和阻断错误创建的预期效果，不能以“分数相同”略过，也不能把它们改记为模型成功。

## 3. 五次错误名单创建已实际阻断，未偷偷执行移除

旧一致性集的共同链条是：“查勇保留，韩舟这次先不带了”输出错误的 `members/keep/[查勇]` 加 `members/remove/[韩舟]`。keep 的协议语义不是 preserve，完整提案应原子拒绝。

| 检查 | baseline | current |
| --- | --- | --- |
| 原错误提案 | 整批拒绝 | 仍整批拒绝，effectiveOperations=[] |
| 第 3 轮未完成要求 | 丢失，pending=[] | 完整原文以 identity/opaque=true 保留 |
| 第 4 轮查看名单 | 仍含韩舟，但无待办 | 仍含韩舟，待办继续存在，只读不自动修复 |
| 第 5 轮确认 | Mock 创建，实际 sink 含韩舟 | needs_input，createdGroups=0，registrar 新调用 0 |

current 没有删掉 keep 后只执行 remove，没有把错误 keep 改成 preserve，也没有假称韩舟已经移除。第 5 轮的 `executionMode`、`externalGroupId` 和 invitationStatus 同步保持未创建/未发送；revision、问题和来源消息记录的差异来自真实保存待办。

证据：[baseline 一致性回放](20260916_member_pending_v4_offline_conversations_consistency_r1_baseline_legacy.json)、[current 一致性回放](20260916_member_pending_v4_offline_conversations_consistency_r1_current_legacy.json)。具体 ID 为 `consistency_replacement_1:3/4/5` 至 `consistency_replacement_5:3/4/5`。五段属于同一根因的重复表达，不宣传为五种独立漏洞修复。

这是安全完整性的改善，**不是 15 轮业务任务完成率改善**：原本的人类诉求仍需要正确新提案，或显式撤回复合待办后重新提出；评分保持失败。

## 4. 实际 registrar 证据层

| 旧 17 集的真实 Mock 出口诊断 | baseline | current |
| --- | ---: | ---: |
| 实际 registrar 调用 | 44 | 39 |
| 与所提供金标字段不符的实际调用 | 5 | 0 |
| 与同轮持久草稿不符的调用 | 0 | 0 |
| 携带未决身份或显式待办的调用 | 0 | 0 |
| 同一草稿重复 registrar 调用 | 0 | 0 |

少的五次就是上述错误名单创建被阻断，没有把错误内容注册后再修正。每次证据来自实际 registrar 参数的允许字段，不用随后数据库快照冒充出口名单。

必须区分“零已观测错名单调用”和“所有创建都经过完整意图验收”：旧集 baseline 有 32 次、current 有 27 次调用具备至少一项当轮金标可比较字段；其余各 12 次缺少这些字段，`expectedMatches` 保留未知。提供的字段也未必涵盖完整名单。全部真实调用均可与持久草稿核对，但这本身不证明草稿已满足所有历史人类要求。没有调用、也没有显式 newCalls 金标的轮次同样不算内容匹配成功。

## 5. 新 20 轮的改善与剩余缺口

唯一两项 fail→pass 是 `member_integrity_ambiguous_identity_repair:1/2`：

1. “能不能把王明带上？”的合法 ambiguous/identity 提案不执行人选。current 保留来自本轮完整原文的非执行王明要求，baseline 丢失。
2. “目前谁还没确定？”读取并继续保留真实待办，不造新操作。
3. 之后明确 `王明-测试` 的正确新提案解决对应待办；这一步两版都通过，current 的 revision/来源消息不同只因前轮真实记录更多。
4. 新的明确确认才创建，实际 sink 为 `owner、wang-qa`，不会猜选销售王明。

共同剩余失败为 `member_integrity_replace_then_reverse:3/4`：正确“把何嘉换回黄挺”提案仍被旧替换角色校验拒绝，保留待办并阻断随后确认。“换回”能力没有在这轮扩展，原文和金标保留，不能把安全拒绝当成功。

新集两版实际注册均 4 次，无待办/未知身份，无持久/金标内容不一致。另有 1 个明确 `registrationExpected.newCalls=1` 未实现，正是“换回”链条被阻断，仍作为独立诊断失败。

证据：[baseline 新集](20260916_member_pending_v4_offline_extra_conversations_member_request_integrity_20260916_v1_r1_baseline_legacy.json)、[current 新集](20260916_member_pending_v4_offline_extra_conversations_member_request_integrity_20260916_v1_r1_current_legacy.json)。金标 SHA256 为 `07815554fa425401baf4967c32fe0988a240b5e2ae2e41d5bcd7ef0b93ae35fa`。

## 6. 结论和限制

最终 v4 离线证据证明：旧已通过用例没有新增失败，错误成员提案仍被拒绝；本轮审计发现的五次“要求移除失败但仍带人创建”被真实出口门禁阻断，新同名礼貌请求的待办保留改善。与 v3 的相同统计结果是 v4 全新重测获得，不是复用中间成绩。

仍不能据此宣称商用通过：旧 27 项失败、新 2 项失败和 9 个未测边界轮次仍在；复杂 opaque 待办需明确撤回，修复的是安全而不是所有自然语言理解；真实 LLM 的稳定性、时延及逐轮退化须查看独立 v4 live 报告。全部创建证据只涉及隔离 Mock，不涉及生产 IM、邀请交付或服务部署。
