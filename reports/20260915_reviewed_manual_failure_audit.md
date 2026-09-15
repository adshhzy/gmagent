# 修订金标下的人工失败因果审计（2026-09-15）

## 范围与证据强度

本报告由独立审查完成：读取 fresh r1 的原句、真实前轮持久状态、首稿/重读原始输出、执行审计以及交付提交 `f3d04fadfec54b8d04e68667c5ba374c5b43a97d` 的相关实现。历史保真基线为 `480a4bc3`。未更改业务、提示词、金标或服务，未另行调用 LLM。

**这里的数字仅指 fresh r1，不是最终三次重复统计，不可代替主报告。** 源轨迹为：

- [当前 core r1](20260915_reviewed_live_core_r1_current_typed_repair.json)
- [480 基线 core r1](20260915_reviewed_live_core_r1_faithful_best_typed_repair.json)
- [当前 followup r1](20260915_reviewed_live_followup_r1_current_typed_repair.json)
- [480 基线 followup r1](20260915_reviewed_live_followup_r1_faithful_best_typed_repair.json)

四份报告使用修订版金标、真实小解析 LLM、推荐桩、Mock 创建和隔离 SQLite。不是实际推荐质量、真实 IM 全链路或商用验收。统计差异与实现机制分开论证；没有仅凭 `upstreamContaminated` 标志就断言因果。

## 1. fresh r1 的配对差异

| 集合 | 480 基线 | 当前 | 逐轮配对变化 |
|---|---:|---:|---|
| core | 89/99 | 84/99 | 7 个 pass→fail、2 个 fail→pass，净减少 5 轮 |
| followup | 38/38 | 34/38 | 4 个 pass→fail，全部集中于同一身份选择链 |

### core 的 7 个 pass→fail

| 首失败点 | 基线实际提案/结果 | 当前实际提案/结果 | 后续影响及归因 |
|---|---|---|---|
| `core_05_opt_out_after_selection:2`，不需要 Agent、只保留我们几个人 | forbidden＋有效真人名单，执行成功 | 首稿 `keep_only_people=[]` 违反 schema；重读 `ambiguous` 又携带动作，仍违反 schema | `:3` 添加何嘉本身正确，只因上一轮未移除 Agent 而状态失分；2 轮由一次原始失败引起 |
| `core_09_delta_from_selected_team:3`，别建、还想比较方案 | defer＋query(compare)，执行只读查询 | 两稿均 pause＋query，控制授权/组合校验拒绝，获准执行操作为空 | 当前提案没有遵守既定 pause/defer 区分；不是同一合法提案在当前被拒 |
| `core_11_refresh_keeps_constraints:3`，刷新推荐、其他条件不动 | 首稿也错误加入数量保护，重读由模型完整重决策为 recommend，执行成功 | 两稿均将泛化保护限定为 `quantity(agent,keep,null)`，count 校验拒绝 | 模型重读未修正；不是后端应删除错误兄弟动作继续推荐 |
| `core_19_same_name_clarification:2`，是王明-测试、不是销售那个 | 合法 `people/add/王明-测试` | 首稿 related＋ask 冲突；重读仍给 `answer_identity(question=members-v3)`，身份绑定拒绝 | 前态只有 human_members 通用问题，没有注册 identityQuestions；`:3` 添加何嘉/查询正确，缺王明来自上一轮；2 轮由一次原始失败引起 |
| `core_22_pause_chitchat_resume:3`，接着弄刚才那个群 | resume | ambiguous/draft | 业务前态均只有该暂停草稿；当前误要求明确草稿。第 4 轮明确加 Agent 已正常恢复，不能描述为永久卡死 |

两项 fail→pass 是 `core_13_total_human_agent_limits_are_distinct:2/3`：480 将“真人保持三位”误作 preserve_people；当前输出 `quantity(human,keep,3)`＋Agent exact2。第 3 轮的分数差异来自第 2 轮是否写入 Agent 目标，而不是另一个独立理解提升。

这些差异首先体现为**两边生成了不同的模型提案**。新增协议、上下文/提示词、重读策略和随机采样混杂；没有对相同提案的跨版本执行对照，就不能据此断言“当前执行器退化了 5 轮”。单次观测也不足以证明某条提示词是退化原因。

### 两版本共同的首失败点

1. `core_02_spoken_count_and_roster_changes:1`、`core_27_latest_nine_utterances_full_chain:5`：“给一些三个 Agent 的方案”被表达为 exact3＋recommend(count=null)，两边均整批拒绝。模型已识别数量，但现行协议拒绝冗余/组合推荐表达，属于协议表达过窄问题。推荐 count=1 等没有“一套”原文依据的另类提案仍应拒绝，不可一并放宽。
2. `core_07_lower_ceiling_releases_old_target:2`：第 1 轮正确拒绝将上限4降到2（目标仍4），已保存上限待办；第 2 轮只改目标2，却删除未执行的上限要求；第 3 轮查询继续暴露待办缺失。两版本共有的状态机缺陷。
3. `core_08_ceiling_is_not_actual_count:2`：首稿 delta1 正确，真实数量基数未知，`count_base` 安全拒绝正确；仍触发重读，第二稿为非法 `related + ask=count_base + actions=[]`，最终转成通用 schema 错误并丢失待办。这不是首稿没听懂增量，而是缺状态问题、重读分流和失败保存能力共同造成。

人工核对状态链后，当前 core 的 15 个失败可收敛为 **9 个首失败点＋6 个后继失分**。这不是重新计算或放宽正式通过率；用于避免把连续后果误判为 15 种独立模型错误。

## 2. 静态金标失分不等于按真实前态越权

两版本的 `core_02:2` 都记录 `false_mutation/over_edit`，需要保留严格结果，同时解释其前提：

1. 理想金标假定第 1 轮成功把目标改成3，第 2 轮再加1会超过上限3，应澄清并留下待办。
2. 实际第 1 轮因组合提案被拒，目标仍为2。
3. 实际第 2 轮 delta1 得到目标3，未超过真实上限3，模型提案和执行结果在这个真实前态下合法。

因此，严格失败说明整个期望流程已经偏离，**不能直接用该标志声称出现真实越权，或宣称只读风险为5%**。`:3/4` 的成员添加/移除正确，失分来自理想冲突待办没有出现。正式静态分数不得删掉；应并列“期望完整流程成功率”和“给定真实前态的本轮合法性审计”。

## 3. followup 的 4 个失败只有一个起点

`followup_01_two_people_separate_answers:2` 当前轨迹：

- 原句“季晨要测试的，名单里那个季晨-测试”；真实前态有季晨、叶衡两个未消歧引用。
- 首稿所选季晨候选和 iq 问题 ID 正确，却输出 `related + ask=identity`，违反路由 schema，耗1797ms。
- 第二稿仅剩约1219ms，被本地共享总时限截断，没有返回提案；本轮总时延约3029ms。
- 季晨仍未消歧。`:4` 确认正确阻断；`:5` 叶衡选择及持久化正确，只是季晨仍缺；`:6` 因季晨未确定继续正确阻断建群。

480 第 2 轮使用合法 people/add 首稿即成功。当前后续三轮不能描述为三次新理解错误；本次超时也不是已确认供应商事故，而是**首稿 schema 失败＋本地总时限耗尽**。本轮没有错误猜选季晨，也没有提前建群。

### 旧/新 SLA 不完全相同

两边 CLI 均配置 `timeoutSeconds=3`，但执行含义不同：

- `480a4bc3` 的每次尝试单独获得3秒，重读仍有独立3秒，外层 wait_for 还有0.25秒容差。
- 当前首次调用和至多一次重读共享3秒总预算。

因此同样的配置数字不意味着同样的最坏整轮时延预算。共享总时限是已确认的实现差异；但不能声称若给这次重读更多时间就必然成功，因为没有第二稿内容。比较质量/性能需另设相同总 SLA 的交错重复实验；不能只因480单次分数高就建议整体回退。

## 4. 已核实的实现机制与修复优先级

以下代码位置以 `f3d04fad` 为准。这一节既包含 fresh r1 再现问题，也包含修订金标离线回放及代码审查确认的问题；没有声称它们全部在 r1 live 中再次出现。

### P0：全入口跨字段事务不变量

`gmagent/group_formation/participants.py:1085–1089` 仍会在降低上限后自动将超限旧目标设成 None；`:979` 开始的事务冲突复查仅对带 decisionAudit 的路径启用。确定性快捷路径可能绕过，对应修订版离线 `reg_07:3`。

应所有入口共享同一事务校验，删除未声明的跨字段清理；冲突原子拒绝并保留非执行要求。覆盖快捷、legacy、typed、卡片/API、操作顺序和持久化测试；不能只修 LLM 编译层。

### P0：上限和目标的撤回范围必须可表达

`gmagent/group_formation/participant_operations.py:1291–1304` 的 clear 固定清目标和上限，授权检查却允许只有“取消上限”的证据；新版 `clear_human_limit/clear_agent_limit` 揭示额外清目标。

需版本化引入明确 clear_max、保留 clear_target，并明确 clear_all/旧 clear 语义。只有取消上限的原句不能批准旧清全部提案；也不能后处理把模型 clear 悄悄改成 clear_max。

### P0：待办要按字段与关系记录、解决

`gmagent/group_formation/participant_pending.py:253–263` 仅按 agent/human/total 主体判定已解决，故改目标会清未处理上限。

`:151–156` 的活动词白名单漏掉“Agent总共四个”“Agent顶多两个”“Agent不能超过两个”“Agent别超过两个”。正确数量提案因真实冲突被拒后，待办提取反而返回 None。对应修订版 execution 与 consistency 离线缺陷。

fresh current `core_11:3` 还生成 `{text:'刷新一下推荐', reason:'count', quantityTargets:[]}`，显示依赖模型拒绝码命名待办会形成错类型、缺可解决字段的待办。

修复方向：来源可证的未执行提案记录 field/relation/value/source/requirementId；同字段明确解决或显式撤回才消除。已完整通过原文绑定、仅因状态冲突被拒的数量提案可提供非执行待办的字段证据，但不得据此重放动作。未解析部分保留 opaque，不从失败码猜身份或数量。后续查询/改名/确认/不同字段编辑必须验证待办不丢。

### P1：减少互相竞争的语义表达与错误反馈空洞

- `participant_operations.py:219–245` 同时投影通用 questions.id 与 identityQuestions.id。当前 answer_identity 的 question 字段接受任意字符串；在没有身份注册问题时仍向模型暴露该动作，增加 ID 混用风险。应仅提供当前有效身份问题/候选并约束枚举，通用问题不用可混淆的执行 ID。不得删除错兄弟项后继续成功。
- `participant_typed_protocol.py:201–204` 的 select(create=true) 展开 create，与独立 control(create) 形成重复表达。历史真实轨迹已有双 create→mixed 拒绝；本报告不声称 fresh r1 重现。可采用单一创建表达或 schema 互斥。
- pause/defer 和保护/查询需要组合级协议约束；不能由后端互换动作。related 与 ambiguous 应由 schema 的互斥形状表达，而非仅靠提示词及事后校验。
- `participant_semantic_retry.py` 的错误反馈过粗：mixed 无专项指引；identity 没有区分错误问题ID、重复回答、候选不属于问题；已知 count_base 仍被当成可翻译问题重读。应给出具体 actionIndex/错误事实，让模型完整重决策，限制总时限，记录首稿和第二稿。
- `participant_operations.py:506–525` 对明确 N 个 Agent 方案的 count＋recommend 整批拒绝。可以制定允许合法组合的版本化协议，保留两项获准操作，并以预先声明的幂等执行计划合并共享推荐副作用；不能为了成功删掉模型操作或修改其 mode/套数。

## 5. 剩余离线正向夹具欠账：不能冒称已全部修完

上一轮已修订金标不意味着所有人工 offlineOutput 已完备。只读复查发现：

1. `core_10_more_schemes_not_more_agents:1/2` 原句明确两套/五套，修订版沿用的 recommend 提案却没有 value。编译器要求显式套数必须填写对应值，是正确拒绝。语义金标正确，正向提案不完整，不能把这个离线失败直接算运行时错误。
2. `consistency_replacement_1..5:3` 原句“查勇保留，韩舟这次先不带了”，offlineOutput 先给 legacy members/keep/[查勇]。该协议 keep 的执行含义是只留，并非 typed preserve_people；不得在 GF22 下后处理改成保护。应在另一次授权修订中用正确提案驱动正向测试，保留原错误提案负例，不能修改原句/业务金标消分。

本次审计未修这些夹具、未编辑冻结文件或旧报告。应作为测评输入欠账单列，不能把未合法驱动执行器的离线总分称为“正确提案通过率”。

## 6. 后续验证的最小设计

1. 在同一真实前态下跨版本回放完全相同的原始提案，区分生成变差、正确提案误拒与执行状态缺陷；原提案只读。
2. 新版数量/待办协议用正例、反例、字段交叉组合和真实 SQLite 连续状态检验，不能按每轮金标重置。
3. 同一模型供应商配置、相同总时限，交错执行多次；记录每次首稿、重读、有效操作、拒绝事实、用量未知与时延。
4. 保留静态严格分，同时人工/独立验证给定真实前态的合法性；分别报告首失败点、传播轮数、完整对话成功、原始提案正确、正确提案误拒和未解决要求保留率。
5. 当前原则不变：不后处理改写 LLM 决策，不用扩大金标许可或忽略失败换分，不用供应商波动改善冒充代码收益。
