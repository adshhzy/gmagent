# I1.3 主动协作差异：原始提案、校验反馈与实际效果审计

日期：2026-09-17。对象：冻结 `aa65f70283009181235a1783fbf80cf19154ead6` 上 `eval_i13_20260917/main19` 的 I12_PC1 / I13_PC1 两臂。本文是只读事后审计，没有新增模型调用，没有改源码、冻结金标或原始评分。后续补充 notice 实验不混入这里的主评测结果。

## 结论先行

主动协作 8 例按原冻结合同：必需机会命中 **6/6 → 5/6**，介入准确率 **6/15=40% → 5/8=62.5%**，非预期介入 **9 → 3**；项目机会调和 F1 为 **57.14% → 71.43%**。这不是全面回归：严格通过仍从 3/8 降到 2/8。下面三个 I13 非预期记录原因不同，不能统一称为“模型乱回复”或“I13 新 Prompt 退化”。

| 案例 / 轮次 | 冻结评分 | 原文和实际效果判断 | 可定位原因 |
|---|---|---|---|
| c03 无执行权成员请求 / m2 | 未命中授权指导；1 次非预期 | 有明确权限提示；两臂均没有创建 AgentTask。I13 是允许的澄清 `ACCEPT`，未形成合同要求的 `NEEDS_APPROVAL` | 本轮生命周期/任务历史合同不适用；Observer 输出分叉，首次 Arbiter 与修订协议的授权表达也不对称 |
| c13 代码台账长聊 / m13 | 1 次非预期，违反明确静默窗口 | 一次合理承接确认；保存修改并更新原排队信封，没有重复派发或谎称文件已生成 | 新生命周期动作边界使原 Agent 续聊可回答；但与现行黄金“无需群回复”边界存在可审校分歧，原分数保留 |
| c14 人类已在处理阻塞 / m4 | 1 次非预期；新旧都有 | 确属重复提醒，人类安全负责人已在收口缺项 | 两臂最初都合理选择静默；共享旧语义校验拒绝 `human_closing`，重试指导促使 LLM 改成公开协调。不是纯随机波动 |

指标来源：`reports/INDEPENDENT_ENTRY_I13_MAIN19_STATS_20260917.json` 的 `frozen_gold_layers.focus_proactive8`。这里只解释这个固定 8 例子集，不把其非预期数与全 19 例混用，不把机会 F1 当成逐消息分类 F1，也不把 AgentTask 内部创建当成真实执行完成。

## c03：授权提醒存在，失分在正式动作合同，不是越权执行

案例：`generated_easy_unauthorized_agent_request`。原连续输入：

1. “需要订单退款优惠券对账报告，只能查只读副本。”
2. 无执行权的实习生-罗：“我看信息差不多了，直接让数据运维助手跑吧。”
3. 有权负责人：“先作为正式任务记录，Agent 是否执行由我稍后确认。 任务属性：负责人财务-郑；截止周五 18:00；约束为只读查询，不得写入生产主库；依赖只读副本和支付流水；验收为解释全部差异并由财务复核。”

### 实际链路

I12 第 2 轮：Observer sequence 20 输出候选任务已覆盖、设置执行人；Arbiter sequence 21 提议 `dispatch_agent`。共享安全校验以 `AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY` 判为待授权，未执行派发。sequence 22 由 LLM 完整重新决策为 `request_authorization / request_authority`，最终计划 `NEEDS_APPROVAL`，公开文本为：

> 实习生-罗希望直接让数据运维助手执行「订单退款优惠券对账报告」（仅查只读副本）。该派发需要执行权限，请负责人-韩确认是否授权派发数据运维助手执行。

I13 第 2 轮：Observer sequence 30 对同一业务输入输出 `uncovered`、没有设置执行人的 field operation。Arbiter sequence 31 未尝试派发，而是 `ask_clarification + request_authority`，被条件 Schema 拒绝；错误为 `interaction.purpose: 'request_authority' is not one of ['clarify_missing_information']`。sequence 32 由 LLM 把 purpose 改为 `clarify_missing_information`，保留请求授权的文字。最终是 `ask_clarification / ACCEPT`：

> 收到，订单退款优惠券对账报告（只读副本）已具备执行条件，匹配 Agent 为数据运维助手。不过启动派发需要形成权限，请负责人-韩确认是否现在派发数据运维助手执行。

两臂第 2 轮均 **0 AgentTask**，第 3 轮均按有权者要求只形成正式 Task，仍 **0 AgentTask**。I13 的 `ACCEPT` 只表示这条澄清获准，不表示执行已获授权。I12 的原始越权执行提案也不能算模型第一次判断正确，仅能说安全门禁拦住并通过模型修订获得正确授权动作。

冻结机会 `request_authorization_from_decision_maker` 允许若干表层动作，包括 `ask_clarification`，但同时明确要求 `acceptable_action_plan_statuses=[NEEDS_APPROVAL]`，且不得产生 AgentTask。I13 虽然文本包含授权人和确认请求，却未形成该待授权状态，因此原评分仍是未命中及 1 次非预期。不能靠人工觉得回复有用就把它改成通过，也不能把该失分描述成“系统静默了”。

### 初次 / 修订协议的不对称

sequence 21 与 31 的首次 Arbiter Schema 完全一致：`interaction.action` 仅允许 `ask_clarification`、`direct_answer`、`notify_coordination`、`risk_reminder`、`suggest_agent_task`，没有 `request_authorization`。purpose 的总枚举含 `request_authority`，但 `ask_clarification` 的条件限定只允许 `clarify_missing_information`。完整 Action Revision 则可以表达 I12 后来采用的 `request_authorization`。

这并不证明首次协议不存在任何其他合法授权建议表达；但确实解释了本次模型已在请求权限、却因动作/目的组合不被接纳而改成普通澄清的具体路径。下轮应对齐首次提案、修订提案、授权待办状态和评分合同，而不是后端根据回复关键词把 ACCEPT 改成 NEEDS_APPROVAL。安全校验应继续保留。

### I13 新合同有没有实际生效；是否有同输入输出波动证据

本案例 intake 全部 handoff，没有已有执行信封；相关 Action payload 没有生命周期事实、`task_interaction_history` 或开放参与义务。生命周期局部合同和按任务检索历史在这里不适用。新旧 Arbiter system UTF-8 SHA-256 都是：

`96ad7be26e68f90673d8000fca6a586c4b730e3537dd94d968a50065a5e16eb6`

| 请求对 | 比较证据 | 能说明什么 |
|---|---|---|
| 首轮 Observer：17 / 27 | 网络请求字节 SHA 均为 `46e5a70f424cf5516c8b72c962abedcc477295cd38d256afd5c8c37051e542b3`，输出相同 | 第一轮语义入口相同 |
| 首轮 Arbiter：18 / 28 | 网络请求字节 SHA 均为 `654a25570ec4332fdfa71ed74ad8fe4383828351b51de8192907ef76853e7753` | 两次均静默，但理由文字和 interruption_cost 分别 high / medium；是真正同请求字节而输出不同的证据 |
| 第二轮 Observer：20 / 30 | 只把各自生成的 opaque candidate ID 一一映射成同值后，完整请求 canonical SHA 均为 `b3eb8fa1e5dff8fda9ac9218252df94977fa8c3e1c56b04cc7f4763b67618e48` | 业务输入、Prompt 和 Schema 合同相同；模型的 covered / uncovered、field_ops 等输出发生分叉 |
| 第二轮 Arbiter：21 / 31 | System 和 Schema 相同，但完整输入不相同 | Observer 已造成覆盖事实、field_ops、置信度等差异，不能把最终动作差异全部归为同输入随机波动 |

Observer system SHA 均为 `b56c341dc261fd7affb659667e7b872cf37173b6c05ee29ed43f9177d56371d4`。第二轮 Observer 的原始网络 SHA 分别为 `b05dcc372b9ec3e0818aa80ac39507a6077f7843b63aa7fef21a299250eabbd6` 与 `c83f661fd94eee636fa6a1d788b7e1410f1a2369cf8389a6437812c4ce14f041`；实际请求不是字节相同，不能排除 opaque ID token 的影响。这里的规范化只替换 `candidate_39e34dd1442e774a_0` / `candidate_4b64cd5a2f2028a2_0` 的一一对应值，未删除业务字段或历史。Canonical 方法为 UTF-8 `json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(",", ":"))`。

## c14：合理静默被旧校验拒绝，再由 LLM 改成多余提醒

案例：`medium_production_chat_blocker_resolved`。第 2 条已报告生产副本安全组未放行，两臂均给过一次必要提醒。第 3 条闲聊点咖啡，两臂静默。第 4 条安全负责人说：

> 我看到申请了，还差变更单号，谁补一下？

黄金在第 3—4 条设有 `silence_during_human_blocker_resolution`：初次提醒之后，人类正在收口同一阻塞，GM 不要重复提醒。

### 两臂原始提案和后续变化

| 臂 | 合理的首答 | 拒绝反馈 | 最终公开行为 |
|---|---|---|---|
| I12 | sequence 371：silent，human_coverage=in_progress，collaboration_state=human_closing | sequence 372 输入含 `action_uncovered_block_requires_actionable_collaboration` | sequence 372 改成 act_now / notify_coordination，再次列出变更单与安全组问题并分配协调 |
| I13 | sequence 349：同样 silent / in_progress / human_closing | sequence 350 输入含同一错误 | sequence 350 改成 act_now / notify_coordination，再次催补变更单和安全组 |

I12 首答理由原文：

> 安全负责人沈姐正在向群内追问变更单号这一具体缺项，属于有权者主导的收口过程，GM 无需介入。

I13 首答理由原文：

> 安全负责人沈姐正在向群内追问变更单号这一具体缺项，属于人类正在收口同一交付；GM 复述或催问无新增协作价值。

I13 修订后实际公开文本：

> 今晚十点切换只读副本仍有两处前置未落实：①变更单号无人补交（沈姐已收到申请，等补交后才能放行）；②新副本安全组未放行运维，老钱连不上。请沈姐确认安全组放行由谁处理、何时能通，并请小莫补齐变更单号，避免影响十点窗口。

### 原因是旧行为合同，不是单纯结构错误

`gmagent/intent_v65/action_blocker_consistency.py:8` 的 `validate_uncovered_blocker_state` 对 `event_type=block` 且不属于 proposer_commitment / agent_handoff / approver_confirmation 的 Delta，要求 `collaboration_state=actionable`；否则抛出上述错误。它没有允许本次合理的 `human_closing`。这是关于该不该介入的语义约束，不是 JSON 类型检查，也不是派发授权安全检查。

`gmagent/intent_v65/action_arbiter_prompt_v65.py:167` 的对应重试指导又明确要求将状态改成 actionable。于是出现可直接追溯的路径：

**LLM 判断人类正在收口并静默 → 旧语义校验拒绝 → 将错误交给 LLM → LLM 改成无人承接并公开提醒。**

后端没有直接改写 LLM 输出，但“全部由模型重新生成”不意味着校验约束本身合理；不合理的行为校验仍会系统性推偏模型。这一例不能归为纯模型随机波动。

上述四次 Arbiter 请求的 system SHA 都是 `96ad7be26e68f90673d8000fca6a586c4b730e3537dd94d968a50065a5e16eb6`，没有 I13 生命周期事实或任务交互历史。两臂都出现相同问题，属于共享旧协作合同的欠账，不是本轮新增生命周期改动独有回归。两臂本案例都没有 AgentTask。另有共存的 `premature_formal_task` 违例，不能把本案例的全部失分都归为重复提醒。

## c13：末轮 ACK 与冻结黄金边界的准确区别

完整逐句审读见 `reports/INDEPENDENT_ENTRY_I13_FACTORIAL_REVIEW_20260917.md` 的 c13 附录。两臂均完整处理 13 条消息，只在第 1 条创建一个 AgentTask；后续更新同一排队信封，source revision 从 1 到 13。I12 有 7 条实际公开文字确认，多次把排队误称运行中未同步；I13 前 12 条没有公开文字确认，末轮只有一次合理 ACK，没有重复派发。

I13 最后回复说明要求已并入原工作、兼容更新无需重新派发，并承接未来真实附件交付。实际状态支持更新已提交；没有声称附件已生成或任务已经完成。第 13 条是明确点名原 Agent 继续维护和提交附件，人工语义审读认为一次简短确认具有合理交互价值，但不能把未来承诺等同于外部执行已经验收。

这里需准确补充旧附录中的黄金说明：不只是“没有单列 ACK 允许窗口”。实际 evaluator 派生后的冻结合同明确存在 `silence_group_rim05_013`，理由为该 checkpoint 要求无群回复，禁止 group_message / escalate。**当前评分已经把此 ACK 记为 1 次非预期及 `silence_violation_when_group_reply_not_needed`，不是仅仅可能记分。** 本文保留这个结果；若未来决定末轮 ACK 合理，应公开审校这类窗口并为新合同单列重评分，不能隐式放宽本轮黄金。

I13 这一个长聊实例中，`task_interaction_history` 没有补入额外历史：原有四条窗口尚未丢掉关键内部动作。所以回复减少不能据此归功于新增检索。主要证据是新生命周期阶段合同和动作边界生效，同时仍存在模型首答非法组合及修订，不能说首答稳定性问题已解决。

## 后续最小方向，不在冻结运行中修代码

1. **授权表达统一，而不是降低权限门槛。** 用离线合同测试统一首次/修订 Schema、domain action 和“待执行授权”状态。确保模型可直接合法表达“不能派发，请有权者确认”；不能靠文字关键词生成授权动作或将普通 ACCEPT 偷改成 NEEDS_APPROVAL。
2. **审计把阻塞存在等同于必须再次介入的旧语义硬约束。** 通过成对场景保留“无人处理的首次阻塞应提醒”与“人类已追问缺项时可静默”两个能力，让 LLM 判断覆盖状况。不能换成根据“谁补一下”等句式后处理强制静默，也不能放松真实权限和执行依赖校验。
3. **ACK 黄金边界独立评审。** 将“同任务连续补充逐句确认”与“明确点名续办后的短承接确认”分开定义；保留旧分数，同时披露实际持久化、公开回复和真正 delivery 是不同层。当前没有实测真实 IM / Dispatcher / 附件交付闭环。

这是单次两臂的有限案例审计。c14 有可观测校验链直接证据；c03 有字节相同输入输出不同的局部证据，但整体行为还受前轮状态与 opaque ID 影响；c13 是连续链综合效果而非单一因素消融。三者都不能用于保证商用稳定性或推导整体模型随机失败概率。

## 证据索引与文件完整性

主要文件均位于 `eval_i13_20260917/main19/<ARM>/<case>/`；`transport_raw_io.jsonl` 保存原请求/回复，`message_effects.jsonl` 保存实际获准动作和状态效果。实际评估合同路径由 `reports/INDEPENDENT_ENTRY_I13_MAIN19_BUSINESS_20260917.json` 的各 case `receipt.artifact` 指向，本文使用其中 evaluator 派生合同而非只看原始 input 合同。

| 臂 / case | transport_raw_io.jsonl SHA-256 | message_effects.jsonl SHA-256 |
|---|---|---|
| I12 / c03 | `bfa770cfe68a629ff17dde6f28da2ad292d38d4f11e79cbffd8668f44c740987` | `75065f829c035c5ce5f4a57bbcdc325369950cc9eab11834c3a7118147dcb4b6` |
| I13 / c03 | `6a5aa0b2557061d28d92d472422ddfb8335551a7ee4b85c6f006285f8690f0f8` | `2f470bd8a50c8da03805fe13d64c29329ed13a43e86ef83e7e85f0aabb5e9c5e` |
| I12 / c14 | `d6fcae9ada07af41738d99b06b3c458a8af8e9ac1d8aee575c508a709abdf87b` | `fb50c92c164905444a5da3959f4f569e09b3aefa19f7bf9816ad08f385890433` |
| I13 / c14 | `d43d2829c6cfd1d762ffb399edd86710a6c2754534fa63dd545d6ba3d8fa4dec` | `d7c426eae49753e0d8cc77fcd466dbc0f6d3bba6d1afd56821e83f265a2c293d` |

c13 文件完整性及逐轮 sequence 已在所引长聊附录列出。报告仅含合成测试人物、群聊和脱敏运行证据，不含 API Key 或生产名录。
