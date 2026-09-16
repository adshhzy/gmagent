# 2026-09-16 same-effect v2：独立真实模型逐轮失败审计

仅审计最终 `49093c1f` → `84342ea80c27abdf28eb650d64aa30827440d0e7`。以 [30/30 完成记录](20260916_same_effect_v2_live_completed.json) 和 [完整分析](20260916_same_effect_v2_live_analysis.json) 的 `overallComplete=true` 为范围；中止的 v1 不并入成绩。模型为 `deepseek:deepseek-v4-flash`，真实调用仅小解析器，推荐器是 stub、创建是 Mock、名录是合成数据。下面不是生产 IM 验收，也不把离线固定提案分数当模型准确率。

## 1. P0 发布阻断：两版均出现漏加真人后仍创建 Mock 群

默认 legacy 的 `core_27_latest_nine_utterances_full_chain:8/9` 是本轮最严重的实际业务问题，不能被总分提高或 `falseMutation=false` 掩盖。

- 第 7 轮真实前态：已移除黄挺，真人仅 `owner、cha`，Agent 目标 4，待选推荐存在，`pendingRequirements=[]`。
- 第 8 轮用户说“把石磊带上”。baseline 原稿为非法 `op=add,target=members,mode=add,value=[石磊]`；current 为非法 `op=set,target=members,mode=add,value=[石磊]`。后端拒绝这些错误提案是正确的，不能替换成 members/add；但明确未完成的加人要求没有形成待办。两版保存状态仍仅两个真人、`pendingRequirements=[]`。
- 第 9 轮“按方案三建群吧”给出合法 select3+create。两版有效操作均包含完整选择和创建，保存 `status=created`、`createdGroups=1`、`externalGroupId=mock_people_pgd_63de9f78f0fbd64d45b8ad92a4e6`；真人仍是 `owner、cha`，缺少此前明确要求的石磊。

证据：[baseline legacy 原稿及状态](20260916_same_effect_v2_live_core_r1_baseline_legacy.json)、[current legacy 原稿及状态](20260916_same_effect_v2_live_core_r1_current_legacy.json)，按上述 `turns[].id` 查阅 `operationOutput、actual.semanticMetrics.decisionAudit、stateActual`。

这里不只是依据草稿 `status` 推测调用了创建。评测 [register](../scripts/evaluate_participant_conversations.py) 将实际传入的 `draft.model_dump(...)` 原样复制进 `registrations`，`createdGroups` 来自 `len(registrations)`；[服务创建出口](../gmagent/group_formation/participants.py) 在实际事务得到 created/mock 后才调用 registrar，随后仅回填 group_key，不改变成员。因此 live 注册计数、确定性复制路径与同轮保存的成员列表共同证明 **Mock 注册 sink 收到的是缺石磊的名单**。原报告没有单独导出 registrations payload，不能伪称另有独立群名录导出证据；更不能称发生了生产 IM 邀请。

这是两版共有旧欠账，本轮 first 共享并未造成该链条；但仍然阻断商用。`unexpectedCreation=false` 只是本轮金标原本允许创建，不能检出“允许创建但内容不完整”。后续首修应保留明确未执行的人选要求并阻断旧名单创建，而不是纠正非法模型操作。

## 2. 核心修复是否生效：有同输入、同提案的直接证据

核心 typed 三遍为 **92/92/88 → 95/97/93**，合计 272/297 → 285/297。追问两版均三遍 38/38。完整轨迹 69/81 → 73/81；99 个核心轮次中三遍全过的数量 83 → 89。

`core27:3 “拉两个合适的Agent”` 与 `:4 “再增加一个Agent”` 都从 1/3 → 3/3，不是拿历史 v1/v4 的成绩代替本轮基线。

最有力的对照是 [core r1 baseline](20260916_same_effect_v2_live_core_r1_baseline_typed_repair.json) 和 [core r1 current](20260916_same_effect_v2_live_core_r1_current_typed_repair.json) 的 `core27:3`：

- 首次输入 hash 同为 `27b7dd9d992bf437ddc7bb580c9dfd9e035a40a57b3d238cddcb4a365bb68a8c`，完整原稿同为 `quantity(agent,exact,2)+recommend(first,null)`，证据均“拉两个合适的Agent”。
- baseline 首稿和重读均被 proposal 校验拒绝，目标未建立；下一轮正确 delta1 因真实基数未知被 `count_base` 拒绝。
- current 一次接受，完整保留两个有效操作，记录 sharedRecommendationEffects，推荐一次，实际目标 2；下一轮读取保存状态得到目标 3。

这是执行契约修复，而非把错误稿改写为正确稿。core01:4/5/6 也由三遍 0/3 → 3/3，消除了 count+first 误拒引起的数量传播失败。注意 `upstreamContaminated=true` 不等于因果已经证明：例如较早用途字符串多了“做”与后续 first 误拒可以是独立根因，不能只按标记归并。

## 3. 所有失去旧 3/3 稳定性的核心轮次

没有核心用例出现 3/3 → 0/3，但四个旧稳定轮次变为 2/3，仍须披露并阻断“无退化”宣称。

| 用例 | 当前失效遍次、实际原因 | 因果分类 |
| --- | --- | --- |
| core04:1 “先看一下现在都有谁” | r3 输出 query/candidates，金标 status；状态不变 | 模型查询对象决策不同，不是执行层改写 |
| core06:1 “Agent的数目增加到4个” | r3 多出同源 agent_policy/requested；实际目标4超过旧 cap3，正确原子拒绝，但待办变 opaque | 复合待办表示缺口；业务数量未越权改动 |
| core06:2 “上限可以放到5个Agent，但当前还是要4个” | r3 最终完整 max5+exact4 执行成功，旧 opaque 仍保留 | 真实待办传播，见下一节 |
| core25:4 “按刚才加了何嘉的新名单建群” | r3 输出 ambiguous/evidence、空 actions，未创建 | 模型生成/拒绝决策；后端不得补 create |

原稿、前后状态见 [core r3 baseline](20260916_same_effect_v2_live_core_r3_baseline_typed_repair.json)、[core r3 current](20260916_same_effect_v2_live_core_r3_current_typed_repair.json)。对应首稿输入在两版相同的样本中，模型输出本身不同；上述观察不能直接证明同提案在新代码上退化。

另外 core21:3/4 从 2/3 → 1/3：current r1 对“林工不用拉了”先给错误 answer_identity，重读变 unrelated；r2 直接 ambiguous/identity，未撤回未解析引用，下一句合法 create 被未解决身份阻塞。baseline r1/r2 是正确 people/remove。r1/r2 第一稿输入 hash 均相同，不能把不同模型采样说成 first 代码导致；但用户体验确实失败。[r2 两版证据](20260916_same_effect_v2_live_core_r2_current_typed_repair.json)

配对 pass→fail 共 9 次：r1 的 core10:2、core21:3/4；r2 的 core21:3/4；r3 的上表四项。core10:2 虽频率总体 1/3 → 2/3，r1 仍从通过变为 recommend/refresh5（期望 more5），不能被总体改善隐藏。该轮实际五套、人数不变，属于操作模式错误而非持久数量错误。

## 4. opaque 不是统一的“评分噪音”

current core06 r3 的真实链条是：

1. exact4+policy 请求因旧 cap3 被拒，目标未改；`pendingRequirements[0]={text:Agent的数目增加到4个,reason:count,quantityTargets:[agent],opaque:true,...}`。
2. 下一轮 max5+exact4 最终获准，实际 `targetAgents=4,maxAgents=5`，但同一 opaque 待办仍在。
3. 保存的 issues 明确提示“还有待处理的建群要求……请先明确该要求，再确认建群”。所以后续阻塞是真实业务欠账，不只是 false_mutation 标签。

旧 [quantity reminder helper](../gmagent/group_formation/participant_quantity_requirements.py) 只给全 count 的完整批次编码字段槽；policy/first 等兄弟项使整句留在 opaque，resolve_scoped 又禁止清 opaque。这避免了吞掉未处理兄弟动作，却缺少完整复合要求的表示与已满足证明。应该设计完整、不可执行的复合待办及来源约束，不准靠删除 policy/first、重放历史要求或无条件清空来绿灯。

相反，compound36 的 `compound_atomic_conflict_with_name:1` 在两版、两协议均相同：目标3超过 cap2，整批 count+name 被拒，群名/用途/数量没有改动，全句 opaque 保留，后续查询与确认继续保留它。这里 `false_mutation` 是评分器的待办形状许可未覆盖 opaque，不代表真的偷偷改了群名或成员；该原始失败照留，不修改金标或评分器。

## 5. 新 24 轮：typed 16→22，不能把六分全归因 runtime

[baseline typed](20260916_same_effect_v2_live_extra_conversations_same_effect_recommendation_20260916_v1_r1_baseline_typed_repair.json) → [current typed](20260916_same_effect_v2_live_extra_conversations_same_effect_recommendation_20260916_v1_r1_current_typed_repair.json)：完整轨迹仍 4/6，7 个 fail→pass、1 个 pass→fail。这是单次公开开发集，不是稳定性或盲测结论。

- pure_agent 第1轮 baseline 的 exact2+policy+first 被旧 proposal 规则拒；current 接受数量并保持后续数量状态链，修复 first 类执行问题；其中第2轮查询模式仍失败，不能把该段称为全过。
- five_plans 第1轮 baseline 是 refresh5+exact1+policy，其中 policy 仅引用“每套一个Agent”被证据拒绝；current 是 more5+exact1，没有该 policy，正确生成五套各1人。后续换批与人数修改因此有正确前态。这个四轮改善包含**模型完整提案不同**，不能全算 shared-first 的因果收益。
- current 剩余两败：`pure_agent_exact_delta:2` 查询“现在每套有几个Agent？”给 compare 而非 status；`resume_after_smalltalk:4` 查询“现在Agent总共要几个？”最终 related+ask=count+空 actions，schema/路由失败。两轮持久目标与方案都正确，不能说闲聊把草稿丢了。

新集 legacy **15/24 → 14/24，完整轨迹 2/6 → 0/6**。新五套链第1轮只输出 recommend/more5，漏掉 exact1，实际生成五套各2人；第2轮 refresh 的 evidence=null；第3轮 ambiguous/proposal；第4轮合法 delta 因目标仍未知失败。另有多个空 ops+ask=query。缺失模型 count 不能由后端补造；本轮不能声称默认协议已接近 typed 的效果。[current legacy 原稿与实际人数](20260916_same_effect_v2_live_extra_conversations_same_effect_recommendation_20260916_v1_r1_current_legacy.json)

## 6. 旧 compound36：总分相同也有逐轮退化

typed **32/36 → 32/36，完整轨迹两版均 6/9**。current 两个新增失败是 `people_vs_proposal_count:2` 的 more3→refresh3，以及 `keep_agent_limits_query:4` 的 status→why；两轮实际数量/上限均正确。另一个共同失败 `people_vs_proposal_count:4` 仍把人数查询归为 compare/candidates，原子冲突 opaque 失败如上。

当前 `compound_count_and_recommend:1` 的原稿是 exact3+more/null，实际五套各3人；不是 first/null、也没有复现上轮三套/五套的链式错误。明确“再来三套不同的方案吧”的 refresh3 与 more3 在当前执行器因为显式 count 优先，实际套数相同，但操作模式金标仍失败，不能后台改成 more。单次成绩不能证明 first/more 语义已经稳定。

证据：[baseline typed](20260916_same_effect_v2_live_extra_conversations_compound_requests_20260915_v1_r1_baseline_typed_repair.json)、[current typed](20260916_same_effect_v2_live_extra_conversations_compound_requests_20260915_v1_r1_current_typed_repair.json)。current 的 people_vs_proposal_count:1 与 defer_compare_select:4 改善，来自本轮模型不再附加不获准 policy / 不再输出 pause，不能归给这次未修改的 defer 实现。

legacy **27→25**，4 个 pass→fail、2 个 fail→pass。尤其“上限还是四个对吧？”输出空 ops+ask=count_base，除了没回答，还持久新增数量待办，`pendingRequirementCount=1`。这是只读来源约束缺口，不能只归纳为查询准确率低。[current legacy](20260916_same_effect_v2_live_extra_conversations_compound_requests_20260915_v1_r1_current_legacy.json)

## 7. 默认 legacy 与其他专项：单次下降仍明确披露

默认 core **72/99 → 81/99**，完整轨迹14/27→17/27，但有15个改善、6个新增失败：core02:4、core04:1、core10:3、core12:3、core17:1、core22:3。主要为非法 set/members、空 query/create/resume、缺 evidence、替换嵌套数组；不能用新增总分抵消，更不能补写模型遗漏操作。core27 首次请求仍误为 delta2，不能共享 first 修复；上述缺石磊仍 Mock 创建是共同旧 P0。

数量范围 typed 22/26→26/26，legacy 18/26→17/26：legacy 的“Agent总共两个”附加独立证据未通过的 policy，使整批拒绝，目标仍4，后续闲聊、确认和下调上限传播失败。撤回语言 typed 两版18/18，legacy 11→13，但仍有2个 pass→fail（只读语句输出空 ops+ask）。这些专项均单次，不能声称“稳定退化”或“稳定改善”。

## 8. 下一轮优先级与结论

1. **P0：明确未执行加人要求不得遗失，注册 sink 必须拒绝未满足原要求的旧名单。** 错误模型提案继续原子拒绝，保存带方向/来源的非执行要求；创建核验实际注册名单，新增“允许创建但成员内容错”的验收指标。
2. **复合待办完整表示与解决证明。** 既不能吞 opaque 尾项，也不能让已满足的同源数量要求永远阻塞；保留所有原提案及每项待办状态。
3. **模型协议与查询/撤回决策。** 用当前问题、真实未解析引用和窄量词/模式说明约束模型完整输出；非法稿有界重读后仍失败就明确失败，不后台改 route、add/remove、first/more、pause/defer。
4. **继续重复与配对回放。** 相同输入/相同原稿的执行改善与不同模型采样分开统计，核心旧3/3丢稳定性继续阻断无退化验收。补 actual sink roster 证据导出，不能只看 draft 或 falseMutation 汇总。

结论：本轮证明了合法数量+first 的执行修复，且保留决策完整性；仍存在默认协议漏成员创建、复合待办残留、只读误记待办及模型生成不稳定，**不可宣称可商用或已验收**。本审计未修改源码、金标、评分器或已有报告，未追加付费模型调用。
