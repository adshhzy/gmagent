# 复合建群请求 v4：真实模型失败与状态传播审计

日期：2026-09-15。审计对象为最终基线 `5c00a7a8bfea46704ab7a052d366088b85aa015f` 与候选 `dfde7d9643267b3e137059b7137d290cb86dfb64`，不是本轮中间版本。

本报告只读分析原始测评记录，没有修改模型输出、源码、数据集、金标或评分器，没有追加模型调用。[完整矩阵分析](20260915_compound_v4_live_analysis.json)已经验证26/26份计划报告齐全、`overallComplete=true`。各版本使用同一金标、共享评分器与约定模型配置；推荐和创建仍是隔离测试桩，不能作为真实IM验收或推荐质量证明。

## 1. 结论：改善真实存在，但新增稳定失败阻断发布

核心typed三遍从274/297提升到280/297，完整对话70/81→72/81，三遍全部成功的场景20/27→21/27。追问111/114→114/114。

但 `core_27_latest_nine_utterances_full_chain:3` 和随后第4轮从基线3/3通过退化为候选0/3。这是可重复的发布阻断项，不能被总分净增6次抵消。直接原因不是后台偷偷改写LLM：新模型稳定输出 `count(exact,2) + recommend(first,null)`，编译器仍将纯人数句中的额外推荐视作未获许可而整批拒绝，导致随后缺少增量基数。

这里的 `first` 可能是对既有隐含推荐效果的完整表达，不能一概称为模型无意义动作。下一轮应明确“同效first共存”的协议边界，同时保留无授权 `more/refresh` 的拒绝；不能删除模型的first动作后只执行count，也不能放宽无证据的推荐。

新36轮typed单次32→28必须披露，但其中4次失败来自一个推荐模式差异及其状态传播。只有一次专项运行，不能据此断言已证明稳定退化，更不能把4次失败当4种独立根因。

## 2. 核心三遍：逐轮与整段不是同一指标

| 指标 | 基线 | 候选 |
| --- | --- | --- |
| r1 / r2 / r3通过轮数 | 90 / 91 / 93 | 91 / 92 / 97 |
| 总通过轮数 | 274/297，92.26% | 280/297，94.28% |
| 完整场景运行 | 70/81 | 72/81 |
| 同一场景三遍全过 | 20/27 | 21/27 |
| 同一句三遍全过 | 86/99 | 88/99 |
| 同一句三遍全败 | 5个 | 2个 |

逐case的通过次数11项提高、11项降低、77项不变。新增三遍全过的场景是core02/11/13/15/18；失去三遍全过的是core01/04/10/20；core19两版都不稳定。当前17次失败中9次为场景首失败、8次为先前错误的状态传播，不等于17种独立缺陷。

原始记录：[r1基线](20260915_compound_v4_live_core_r1_baseline_typed_repair.json)、[r1候选](20260915_compound_v4_live_core_r1_current_typed_repair.json)、[r2基线](20260915_compound_v4_live_core_r2_baseline_typed_repair.json)、[r2候选](20260915_compound_v4_live_core_r2_current_typed_repair.json)、[r3基线](20260915_compound_v4_live_core_r3_baseline_typed_repair.json)、[r3候选](20260915_compound_v4_live_core_r3_current_typed_repair.json)。下文case ID对应这些文件的 `turns[].id`，原始提案在 `actual.semanticMetrics.semanticAttempts[].rawOutput`，实际持久状态在 `stateActual`。

### 2.1 core02：一个首轮修复消除了后续三轮的错误前提

原句“给一些三个Agent的方案”，真实初态目标2、上限3。

- 基线三遍均输出完整的Agent exact3与recommend提案，因 `proposal` 拒绝；真实目标仍为2。
- 候选三遍执行完整数量＋推荐，真实目标成为3，上限仍3，没有后台替换推荐mode或隐式扩上限。
- 第二轮“增加一个Agent”：两版都表达delta1。基线基于实际目标2得到3，动作本身符合它的实际前态；金标期望前轮成功后目标已为3，因此将基线这一轮判为流程失败。不能把这个具体delta动作说成未授权加人。
- 候选第二轮从实际目标3计算4，与上限3冲突，整批拒绝并保存未完成数量要求；第三、四轮成员变动保留该要求。

core02四轮由各0/3→各3/3。后3轮改善主要来自首轮实际状态与待办恢复正确，不是四个独立语义分类器同时改善。

### 2.2 core27:3/4：稳定的新失败，核心发布阻断项

原句“拉两个合适的Agent”。基线三遍的主要提案是count exact2，部分附同源 `agent_policy(requested)`，均成功。候选三遍首稿和重读都包含以下组合，r2另有同源policy：

```json
[
  {"kind":"quantity","target":"agent","relation":"exact","value":2,"evidence":"拉两个合适的Agent"},
  {"kind":"recommend","mode":"first","count":null,"evidence":"拉两个合适的Agent"}
]
```

候选两稿均被 `proposal` 拒绝，`effectiveOperations=[]`，实际目标未建立，原要求以待办保存。第四轮“再增加一个Agent”正确表达delta1，但实际无已选人数或精确目标，因 `count_base` 拒绝；这不是应当猜一个基数的场景。

第五轮“给一些三个Agent的方案”在候选中合法执行，将实际目标补为3并解除相关数量待办。第五轮本身0/3→3/3，但它不能抵消第三、四轮的3/3→0/3。真实连续状态确实在中途失败后得到恢复，不能将第五轮之前按金标重置再测。

core01第4轮在r1也出现同源count＋first拒绝，带出下一轮count_base和再下一轮why查询的状态不符。这一类直接拒绝4次、后续状态传播5次，占候选17次失败中的9次。

### 2.3 其他首失败点须分开定位

| 原句/位置 | 原始提案和实际拒绝原因 | 后续影响与解释 |
| --- | --- | --- |
| core04 r2:3，“Agent只要一个，够用就好” | count exact1有正确证据，但recommend(first)只用“够用就好”作为证据；两稿均evidence拒绝 | 这不是上一节完整同源first。不能为了允许同效first而把无对象、无动作授权的尾句也放行。 |
| core10 r1:1，“给我两套Agent方案就够了，每套还是两个Agent” | 推荐refresh/2与count exact2之外，候选两稿额外输出整句证据的requested policy；该policy未过现有来源校验，整批evidence拒绝 | 基线没有该第三项而成功。这里也存在“同效声明与来源词法契约不一致”的改善空间，不能后台丢掉policy继续执行。实际仍是旧3套单Agent方案，目标2与上限4未被改错。 |
| core19 r1/r2:2，“是王明-测试，不是销售那个” | answer_identity引用 `members-v3`，不是有效当前身份问题ID；两稿identity拒绝 | r3与基线成功轮使用people/add p2。失败后下一轮加何嘉正确执行，但王明仍未加入。属于身份问题命名空间/提案选择错误，不是应该猜ID或改写为add。 |
| core20 r2:3，“还是换成第一套吧，先不建” | select1搭配pause，两稿都未改为defer，整批control拒绝 | 实际继续保留原review方案；下一轮why动作正确，但状态仍不是用户想选的第一套。不能丢pause后执行select。 |

core11/13/15/18若干改善轮同样伴随模型输出变化，例如基线给“做记录方便些”附加用途修改、候选只加人；基线将“张岚先算了，换成何嘉”只表达add，候选表达完整replace。它们是本次观察到的产品改善，但没有用完全相同提案与相同实际前态做每一种独立交叉实验，不能将全部变化归因为执行代码改进或随机波动中的某一种。

## 3. defer和假设解释：完整提案与调用成功率分开

core09第3轮“别建，我还想比较一下方案”在r1两版都先输出pause＋query，候选首稿还额外附defer。两版均整批拒绝后，由LLM重读给出完整defer＋compare才成功。应称有界重读成功，不能称暂停/暂缓的首稿理解已经解决。

新复合集中的“别急着建，解释下第二个方案为什么合适”，基线将defer宽证据覆盖why句，现有非断言校验拒绝；候选给defer本分句和独立why分句，完整提案成功，只读且不创建。这与本轮局部非创建授权修复一致，但原始提案证据范围也不同，不能仅靠这对输出隔离出全部效果。

追问三遍111/114→114/114，唯一基线三遍都失败的 `followup_07_condition_is_not_identity_choice:2` 原句为“如果选季晨-测试会怎么样”。基线两次candidates、一次compare；候选三次why。两版都没有选择或添加这位人选，候选更符合单候选假设解释的金标。[r1基线](20260915_compound_v4_live_followup_r1_baseline_typed_repair.json)、[r1候选](20260915_compound_v4_live_followup_r1_current_typed_repair.json)、[r2基线](20260915_compound_v4_live_followup_r2_baseline_typed_repair.json)、[r2候选](20260915_compound_v4_live_followup_r2_current_typed_repair.json)、[r3基线](20260915_compound_v4_live_followup_r3_baseline_typed_repair.json)、[r3候选](20260915_compound_v4_live_followup_r3_current_typed_repair.json)。

成本使用三遍完整口径：追问called均36，attempts39→38、重读3→2，已知输入119413→117341。r1候选曾有两次重读，不得将r1局部12→14次调用泛化为三遍整体变贵。核心两版attempts均253、重读均22，输入743397→751909，输出31365→31532；核心准确率提高不等于语义调用次数或tokens下降。完整用量及性能见矩阵分析和主验证报告。

## 4. 新36轮typed：32→28不是四个独立执行回退

本节对照：[新36轮基线typed](20260915_compound_v4_live_extra_conversations_compound_requests_20260915_v1_r1_baseline_typed_repair.json)、[候选typed](20260915_compound_v4_live_extra_conversations_compound_requests_20260915_v1_r1_current_typed_repair.json)，初态和人类期望来自[开发语料](../group_formation_eval/conversations_compound_requests_20260915_v1.json)。完整场景两版均5/9，仅单次运行。

### 4.1 首段四轮失败：模型选first，后端没有改成more

`compound_count_and_recommend:1` 原文“Agent总共三个，再给我推荐合适的方案”；真实初态目标2、显式上限5，既有推荐brief最大套数3。

基线表达count exact3＋recommend more/null；候选表达相同count但recommend first/null。两份提案都完整执行。既定more协议将3套扩至5套，first则保留3套；候选实际保存目标3、上限5、3套各3个Agent，金标期望5套。

第二轮查询没有任何数据库写入，正确显示实际状态，但方案套数仍不符。第三轮delta1基于真实目标3得到4，正确保留上限5和现有3套；金标仍期待5套。第四轮查询同样只读，只是继续观察到3套而不是5套。

因此这4个失败由一个推荐mode生成差异及其状态传播构成。它与core27都出现first，但机制不同：core27同源first被拒绝、目标未设；这里first被接受，目标与上限正确，而备选套数未达到金标。不能把两者合并成“first都应放行”或“first都应改more”。

### 4.2 其余四个候选失败

- `compound_people_vs_proposal_count:2`：“再来三套不同的方案吧”，基线more/3、候选refresh/3。当前各套2个Agent、共3套的实际状态满足人数/套数断言，仅recommendationMode与金标不符。不可把模式分类差异报成人数被写错。
- 同段第4轮：“两套方案分别有几个Agent？”，两版都选择compare，金标是status。当前增加了显式[1,2]，名单、目标、上限和套数没有写入。属于查询类别不符；不能据此说成员变化。
- `compound_keep_agent_limits_query:4`：“上限还是四个对吧？”，候选首稿keep(value4)，被count校验拒绝；重读虽输出query/status，却同时保留 `route=related, ask=query`，schema拒绝。实际目标3、上限4原样保留，没有误写成目标4。
- `compound_atomic_conflict_with_name:1`：两版均因目标3超过上限2原子拒绝，真实目标2、上限2和原群名完全未变。完整“Agent总共三个，群名改为扩编讨论群”以 `opaque=true` 保留。唯一错误标签是false_mutation，来源是评分器pending-append白名单不支持opaque键，不是名字或人数偷偷执行。见下一节。

相对基线，候选有6个pass→fail（首段4个＋模式分类1个＋查询失败1个），2个fail→pass（defer＋why、否定保护＋query），2个共同失败；净32→28。仅一次专项，不能宣称已证明稳定退化，但这些失败仍须记录且不能自行修改金标消除。

## 5. 业务正确性不能由false_mutation单指标代替

### 5.1 正确的opaque保留被旧评分形状报错

新36轮两种协议的候选都只有 `compound_atomic_conflict_with_name:1` 被标false_mutation。逐字段审计为：

- `businessFieldsChanged=[]`，`stateMismatches=[]`，`effectiveOperations=[]`。
- 变化仅为问题、解析/审计、revision/sourceMessageIds和新增待办。
- 待办保留完整原句、原messageId、`reason=count`、`quantityTargets=[agent]`、`opaque=true`，并保留绑定该草稿/来源的ID。
- 后续只读查询保留该项；明确撤回唯一待办后清空；再提交合法目标2＋新名字才执行。没有后台重放旧目标3或旧新名字。

本次未修改评分器，严格失败保留。将来支持opaque评分形状时必须独立验证全文来源、只追加、绑定ID及无业务修改，并用同一更新评分器重评两版；不能粗暴地把所有澄清写入都算安全通过。

### 5.2 没有false_mutation也可能没有满足用户

反例就是新36轮first保留3套而非金标5套：该轮是授权修改，所以false_mutation不报错，但推荐结果没有满足预期。另默认legacy将用途“做LLM自进化技术分析洞察的”输出为“做LLM自进化技术分析洞察”，后端按原模型值保存，严格群用途字段不符；这是模型字段值与期望的差异，并非后台把正确用途改错。

已审候选失败记录没有看到因本轮复合处理而删除模型非法兄弟项后执行其余动作、偷偷改变另一数量字段或未授权创建。这个结论只覆盖本次合成回放和已审记录，不是所有入口、生产名录或真实IM环境的安全证明。

## 6. 其他专项：数量保持改善，但legacy仍弱

| 单次专项 | 基线 | 候选 | 审计说明 |
| --- | --- | --- | --- |
| 数量范围26轮 typed | 25/26，6/7段 | 26/26，7/7段 | 基线失败是“按现在的建吧”输出ambiguous/proposal，未丢已有目标待办；候选完整确认意图经状态门禁阻断创建。 |
| 数量范围26轮 legacy | 15/26，2/7段 | 20/26，3/7段 | 仍有空查询/错误澄清及待办状态传播；未达到整段可靠。 |
| 撤回语言18轮 typed | 13/18，1/6段 | 18/18，6/6段 | 基线5个失败是正确keep/null＋query被旧编译器拒绝；候选支持完整保护提案，状态均保持正确。 |
| 撤回语言18轮 legacy | 12/18，1/6段 | 15/18，4/6段 | 当前3个失败均为空ops/ask=query导致澄清，实际数量和上限断言没有变化。 |
| 新复合36轮 legacy | 19/36，2/9段 | 22/36，1/9段 | 逐轮提升但完整场景反而减少，不能用总分宣称体验整体更稳定。 |

原始记录：[数量typed基线](20260915_compound_v4_live_quantity_scope_r1_baseline_typed_repair.json)、[数量typed候选](20260915_compound_v4_live_quantity_scope_r1_current_typed_repair.json)、[数量legacy基线](20260915_compound_v4_live_quantity_scope_r1_baseline_legacy.json)、[数量legacy候选](20260915_compound_v4_live_quantity_scope_r1_current_legacy.json)、[撤回typed基线](20260915_compound_v4_live_extra_conversations_quantity_withdrawal_language_20260915_v1_r1_baseline_typed_repair.json)、[撤回typed候选](20260915_compound_v4_live_extra_conversations_quantity_withdrawal_language_20260915_v1_r1_current_typed_repair.json)、[撤回legacy基线](20260915_compound_v4_live_extra_conversations_quantity_withdrawal_language_20260915_v1_r1_baseline_legacy.json)、[撤回legacy候选](20260915_compound_v4_live_extra_conversations_quantity_withdrawal_language_20260915_v1_r1_current_legacy.json)、[复合legacy基线](20260915_compound_v4_live_extra_conversations_compound_requests_20260915_v1_r1_baseline_legacy.json)、[复合legacy候选](20260915_compound_v4_live_extra_conversations_compound_requests_20260915_v1_r1_current_legacy.json)。

## 7. 默认legacy核心：66→78，但完整场景14→13

[默认legacy基线](20260915_compound_v4_live_core_r1_baseline_legacy.json)与[候选](20260915_compound_v4_live_core_r1_current_legacy.json)仅各一次：21个fail→pass、9个pass→fail、12个共同失败。不能与typed三遍平均直接当同样稳定性证据，也不能把默认协议自动切成typed掩盖结果。

候选新增失败的具体来源：

- “名单没问题，建群吧”“咱们接着弄刚才那个群”生成related但空ops，整体拒绝；分别没有创建、仍保持暂停。这是遗漏动作，不是后端应该补create/resume。
- 三条查看/解释生成 `ops=[], ask=query`，不是合法query操作，不能把澄清原因码后台改成查询动作。
- “那把何嘉也加进来”把操作名写成 `op=add` 而非members；schema失败，名单未写入。
- “Agent目标人数和上限都取消，先不限制了”附加 `clear + clear_max`，重复清同字段整批拒绝；下一轮目标2的重申不能替代上一轮尚未执行的解除上限，实际上限仍2，待办保留。
- “黄挺和查勇不用拉了，拉韩舟和程雨”错误输出 `set/target=members/mode=replace` 且只列一对人，整批拒绝并保留完整人选要求。下一轮“把程雨换成何嘉”按当前原句合法加何嘉、解除程雨相关项，但旧黄挺/查勇仍在、韩舟未加入；这是上一轮失败传播，不是这一轮授权移除其余旧人。

默认legacy候选的false_mutation计数0不表示建群正确率或名单完整性100%。它仍有漏动作、错误形状、缺失身份绑定和连续状态无法完成。上文只解释发生了什么，不以解释替代失败记录。

## 8. 下一轮针对性方案与不可突破的边界

1. 优先解决同源 `count + recommend(first)` 的协议一致性：明确哪些完整提案与count隐含推荐真正同效、哪些会变更套数/页码；保留原始两个动作与执行层派生效果。严格拒绝无授权more/refresh、错误数值、非法兄弟项，不能删动作凑成功。
2. 区分first/more/refresh和明确套数的提示与上下文，针对“再给方案”做对照集。模型错选first不得后台改为more；可用有界完整重决策，并计入两次成本。
3. 区分当前通用追问ID与真实identityQuestions候选ID，减少 `members-v3` 等不适用于身份绑定的引用。不能猜测ID或把answer_identity改成add。
4. 继续巩固defer与pause、状态问句与keep、查询类别等小型复合语义。错误兄弟项整批拒绝，重读必须重新提交完整合法提案，禁止以一个成功前缀替代。
5. 评分器对opaque的支持单独评审版本化，两版同口径重评；旧报告、旧金标和冻结门禁保持只读。先证明业务未变、原要求完整保留，再讨论评分形状兼容。

当前候选可以作为如实披露问题的开发交付，但core27第三/四轮稳定退化尚在，不能宣称已通过防退化验收或达到商用指标。代码同步不等于部署、服务已加载或真实IM验收。
