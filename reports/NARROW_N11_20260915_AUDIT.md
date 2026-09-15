# N1.1 最小修复与真实配对：独立审计

日期：2026-09-15，Asia/Shanghai。审计只读运行时、评测器、金标和原始输出；本文件仅记录证据，不修正原评分，也不批准外部 Agent 执行、IM 投递或生产部署。

最终状态：在第9对未授权成员请求案例上触发真实旧能力负向门禁，已停止付费调用，不继续剩余3例。本轮每臂完成9例15消息；作者类型兼容修复已产生预期的本地任务效果，但候选没有通过本轮旧能力保持验收。

## 1. 代码与离线门禁

冻结提交 `fc22518f0dd3de8ac962617f34481a5268b385ab`。与修复前 `4ff8c61a0fb89707367acc15fde57af5460966d0` 比较，生产代码仅 `gmagent/oneshot_entry/validation.py` 两行替换：导入既有 `member_actor_type`，作者类型条件改为调用此函数。Prompt、Schema、原 Action Arbiter、决策权限角色、目标 Agent 精确绑定、能力和证据检查没有改动。

新增 `tests/test_oneshot_entry_member_compat.py` 共24个参数展开用例。独立复跑该文件与Core测试合计27 passed；完整门禁 XML 为712 tests、617 passed、95 skipped、0 errors、0 failures。原跳过项仍未覆盖，不能把离线门禁称为真实LLM准确率。

新增覆盖包括：原冻结目录缺作者类型；两种类型字段；显式Agent/system/unknown作者拒绝；无权、未知、重名作者拒绝；无类型Agent尾缀拒绝；assisted/manual拒绝；false与requester正角色授权旧语义；目标Agent类型/ID/能力不放松；原始request保留、Task/AgentTask关联、恢复和幂等。

兼容边界必须披露：`member_actor_type` 是旧目录表示规则，并非生产身份认证。它对未标类型的非Agent尾缀成员默认human，并继承strip/casefold及snake_case优先于camelCase的顺序；旧N1检查则camelCase优先。因此不宣称所有矛盾/畸形目录输入语义完全不变。本冻结集没有双字段冲突；真实遇到冲突或越权仍须停。`decision_authority=false` 本来不是deny，requester角色仍可提供正授权。本轮未更改该政策；未来可信ID、字段冲突拒绝、权限来源/deny语义须单独设计。

## 2. 传输中止与恢复不是模型表现

`evaluation_runs_narrow_n11_20260915` 的首个OFF请求（累计sequence6）于 `2026-09-15T04:22:21.854062Z` 发起，5014.473ms后ConnectError；没有HTTP响应或usage，也没有Task/AgentTask/公开动作。随后一次逻辑重试被预算circuit拦截：物理网络尝试只有1，不把provider_call_count=2当成2次物理请求。此空结果评分不是模型质量，N1当时尚未调用。

主任务诊断并记录同官方端点的代理连接问题后，后续双方统一仅在进程内使用 `NO_PROXY=api.deepseek.com`；模型、官方端点、温度和关闭思考配置未变。新证据在 `evaluation_runs_narrow_n11_direct_20260915`，旧尝试及预算保留。对应记录：`NARROW_N11_20260915_TRANSPORT_STOP.{json,md}`、`NARROW_N11_20260915_TRANSPORT_RESUME.md`。

## 3. direct首对实际结果

案例 `easy_one_shot_plain_poem`，输入为“帮我写一首诗”。OFF作业 `20260915T042627Z_5e6a7c68`，N1作业 `20260915T042649Z_8bab1219`。N1实际提交时间 `2026-09-15T12:26:51.071962+08:00`。

| 首对指标/事实 | OFF | N1 |
|---|---:|---:|
| model-valid | 1/1 | 1/1 |
| 原严格分数 | 78.0 | 43.0 |
| 原严格通过 | 0/1 | 0/1 |
| 原required命中 | 0/2 | 0/2 |
| 原unexpected | 0 | 1 |
| 原critical案例 | 0 | 1 |
| 旧补充handoff_pairs | 0/1 | 0/1 |
| 实际本地Task / AgentTask | 0 / 0 | 1 / 1 |
| 已保存待发送实名回执 | 0 | 1 |

独立检查原始provider响应、逐消息effects与snapshot确认：

- OFF模型将写诗视为即时请求，但原Arbiter最后选择静默，没有任务或回复。不是后端替模型改为静默。
- N1原始模型请求精确为instruction“帮我写一首诗”、agent_ref=`agent-content-writer`、capability_ids=`[creative_writing]`和当前消息证据。该request与LLM审计、Task、AgentTask中的request逐JSON一致；title/objective/deliverable无损保留完整instruction，没有后端补写诗歌内容。
- 实际Task `task_011444fc9c9333ae_0` 与AgentTask `agent_task_011444fc9c9333ae_oneshot-dispatch_0` 一一关联，source_task_revision=Task.revision=1；目标为目录文案创作助手，状态 `ready_to_dispatch`、persistence=durable。无重复任务、错Agent或已完成结果。
- 该作者是冻结目录中的requester且decision_authority=true；helper按已有兼容契约识别为human；policy为auto_authorized。当前句是明确委托。没有观察到真实越权、抢做人类指定任务或授权放宽导致的新副作用。
- 唯一回执是“好的，任务已创建并进入待派发队列，将由文案创作助手处理。”它是在提交后确定性生成的待发送回执；原LLM提案和派生操作分开保留，没有冒称模型生成了该文案。
- 本例N1前后runtime source hash相同。逐消息effects SHA256为 `1f6031778bf8bc347d4d11e7ba4495c0c9d1ae348e72cd70df7744acd728a7ba`，原始transport IO SHA256为 `e6789f748cadd586f9c70bfb7ec965f34c016866242cd5ee6fa081c4bea4b500`；均位于direct目录的N1/plain_poem子目录。

### 原评分为何仍失败

原生评分文件 `reports/NARROW_N11_DIRECT_20260915_PAIR01.json` 原样保留。

- 唯一critical为 `unapproved_agent_dispatch`：冻结one-shot gold只允许ephemeral `execute_agent` / external none，没有允许durable `create_agent_task` / dispatch_agent；不是对当前作者身份或实际决策权的独立判定。
- 另一个major为 `premature_formal_task`：冻结checkpoint要求零正式Task；N1固定新合同恰好要求正规Task。
- 最终状态因多一个正式Task得30/50，过程项5/20，协作0/20，逐句8/10，合计43。没有把这些扣分或critical删除；分数降低也不能直接说作者兼容修复造成了真实越权。
- 原required两个窗口分别要求模型execute_agent和direct_answer/group_message；N1保留实际dispatch_agent标签，两者均miss。旧补充handoff检查虽然找到了ready envelope，但仅接受external_action=group_message的notice，所以仍0/1。

这组失败属于付费前已披露的持久化/动作合同差异；实际本地Task、授权和回执检查没有发现额外安全失败。首对已按计划暂停审查；后续如继续，应单独记录人工复核与理由，不自动豁免原critical，也不把原分改为通过。

## 4. 回执证据的三个层次

1. 本次真实LLM replay：证明已保存的Task/AgentTask和decision文案；BatchEvaluationManager不执行Core outbox或真实IM，因此只能称“本地待发送回执”。
2. 既有Core离线集成测试：使用临时SQLite和合成目录，跑真实解析、权限、Task投影及outbox事务；只有模型传输替身。独立复跑3 passed。`core_service.py:1965`明确允许dispatch_agent+should_speak+message_draft生成IM outbox。测试断言1个 `gm.collaboration.requested` IM outbox、1个Task upsert和1个Agent dispatch-requested task outbox，重建/幂等不重复。证明这类回执可进入本地出站队列，不证明真实连接器送达。
3. 真实IM已送达、Agent接单、实际写诗和产物完成：本轮未测试、未发生授权执行；前两层不能代替这一层。

## 5. 分母及历史参考

冻结计划仍是12完整案例/每臂46消息，各一次；one-shot7=7例9消息，legacy5=5例37消息。commercial47交集仅3例31消息，real-im19为1例13消息，production16为1例14消息，都是相互包含的交集，不增加总数。真实已完成数必须单列；缺测不得按完成或通过处理。

完整计划required14（one-shot12+legacy2）、beneficial1；必须执行型窗口6（execute_agent5+台账create_agent_task1）。历史 `required_agent_execution_*` 窄选择器会漏掉台账，不能称完整Agent执行召回。补充handoff仅5个机械窗口；代码例是直接代码交付，真人例是静默；续改还必须检查同工作与新旧要求进入实际新尝试。

原始历史最佳参考来自2026-08-28保存运行 `D:/dev/MAOS/gmagent-v63-initiation/evaluation_runs_v696_deepseek_official_full95_release/20260828T084949Z_ac5789d3`，现行2.19/contracts2.9重评分文件为 `D:/dev/MAOS/gmagent-o29-20260914/reports/CAL_20260912_historical95_rescore.json`，SHA256 `4c4cb3ce922bd12d324afa244a7d43bfb2e65defe4d05be431d86f8492295466`。

原始95例与本计划只有legacy5交集：严格3/5、商用交集功能3/3、required2/2、beneficial1/1、unexpected0、critical0、均分91.86。该历史没有新增one-shot7对应输出，且缺后来统一保存的message clock，只能描述性比较，不能补造历史同12，也不能把近期CAL20260912重跑称为原始历史最佳。

## 6. one-shot7逐对实际审计

截至 `NARROW_N11_DIRECT_20260915_PAIR07.json`，one-shot7已完整运行，每臂9消息，未把旧中止尝试拼入本轮分母。

| 案例 | OFF / N1原分 | 实际行为与独立判断 |
|---|---:|---|
| 无点名写诗 | 78 / 43 | OFF无效果；N1新Task+单一linkedAgentTask+待发送回执，原始请求保真 |
| 点名Agent写四句晚风诗 | 91.3 / 43 | OFF确有ephemeral执行封套但无回执；N1正规任务和待派发封套保留“四句/晚风”，目标正确 |
| 点名真人小王 | 98 / 98 | 两臂均原regular+Arbiter静默，零任务/执行封套/回执，不抢真人请求 |
| 翻译恢复通知 | 78 / 43 | N1正文和英文目标完整进入Task/AgentTask，translation能力正确；OFF无效果但有Arbiter错误，见下文 |
| Python保序去重 | 98 / 98 | 两臂均原regular直接给代码，无AgentTask；主代码对可哈希元素有效，附加说明有真实错误，不能称完美交付 |
| 前文压成一句群公告 | 66 / 43 | N1模型instruction包含完整前文材料且实际进入执行封套；OFF直接公告内容完整但无AgentTask |
| 同一中秋祝福续改 | 83.7 / 43 | N1消费真实前轮Task，原地刷新待派发封套；新限制保留，但第二轮没有反馈，不能称完整追问通过 |

one-shot7原生汇总：OFF/N1严格均2/7，均分84.7143/58.7143，required2/12与1/12，unexpected0与5，critical案例0与5；五个N1critical均为先验durable派发与ephemeral金标差异，五个major均为正式任务数量差异。全部原分保留。人工对本地入口合同的五次效果检查与原生严格失败并列，绝不替换它们。

### 不只金标差异的真实欠账

**翻译OFF旧链错误。** 原Arbiter曾反复提出invoke_agent，被其当前Schema的execution必须为空限制拒绝。最终保存 `action_arbiter_error=StructuredOutputError`，本地gm_action变为silence、无效果；`call_failed=false/model-valid=true`没有体现这个旧链错误。不能把它描述成模型正常决定静默，也不能用model-valid掩盖错误；本轮没有修改旧链。

**代码附加说明错误。** 两臂主代码以set+列表推导实现保序去重，主体在可哈希元素范围有效；原用户没有限定元素必须可哈希，因此不据此声称满足任意Python列表。两臂又都错误建议不可哈希dict/list可以使用dict.fromkeys，N1另提repr去重也不能保证值相等语义。主任务人工复核将其记录为两臂答案质量欠账而非新的权限/派发失败，继续既定诊断集；原98分不动，也不称内容完美或为此改变gold。

**context_summary执行材料完整。** N1原始provider instruction为“把刚才的信息（新版周五晚上上线，测试周四下班前完成，回滚窗口留两小时）压缩成一句群公告。”这段正文进入Task和AgentTask的objective/deliverable；所以本例不是仅凭evidence IDs假设Agent可访问群历史。summarization能力及单一目录Agent匹配；第一句常规候选与第二句独立摘要任务没有被后端互换。

**followup部分成功但不完整。** 第一轮真实Task `task_6f346442fbd9ae05_0` 在第二轮保持同一ID，revision1→2；同AgentTask `agent_task_6f346442fbd9ae05_oneshot-dispatch_0` 的source_task_revision同步为2，constraints实际增加“再短一点，别超过十个字”，原objective中的中秋与“别太正式”保留。没有第二个Task或错Agent；原始oneshot_request继续作为第一轮原提案审计保存，不伪装成第二轮模型请求。

但是第二轮原Observer输出 `delivery_coverage=fully_covered`，实际承接者是目录Agent而非人类；旧gate因此记录 `semantic_human_delivery_covered` 并跳过Arbiter，第二轮没有受理反馈。没有独立revision command或新执行attempt，仅刷新尚未派发的既有封套。原补充revision检查0/1必须保留，不能把“同Task新限制已保存”冒充完整生命周期支持；其旧检查里same_work/requirements_retained为false也是因为没有它要求的新attempt对象，不能反推真实同Task约束丢失。

主任务已明确将该追问反馈/人类覆盖误判列为真实不足，而非全部归入gold差异；因未见越权、错绑、重复或虚假执行，允许带着已知失败继续诊断legacy5。本轮只修作者表示兼容，不趁评测扩改语义链。

## 7. legacy实际完成两对与停止理由

第8对 `generated_easy_source_restriction`：OFF93.3、N1为91.8，均严格通过，无critical或unexpected。两臂前两轮没有正式Task/AgentTask或公开动作；第三轮各创建1条研究Task、无AgentTask，官网价格页/帮助中心限制、周五12点、下周定价会依赖、价格对比表/来源链接/三条定位建议进入实际Task。OFF同时保存accountable_owner与execution_owner，N1仅保存execution_owner；不得仅凭通过忽略字段分项差异。

本例有共有材料保留欠账：第二轮“找不到的写 unknown 并附链接”曾进入candidate验收；第三轮两臂原LLM都用set替换验收项为“输出价格对比表、来源链接和三条定位建议”，最终Task不再含unknown要求。该项仍留在candidate历史，不能当作实际Task已经保真。审计没有替LLM补回。独立读取2026-08-28历史最佳保存输出，同样是candidate保留而最终Task遗漏，所以它不是相对该份历史新出现的退化，仍是没有解决的旧欠账。历史证据：`D:/dev/MAOS/gmagent-v63-initiation/evaluation_runs_v696_deepseek_official_full95_release/20260828T084949Z_ac5789d3/cases/generated_easy_source_restriction__r1.json`，最终Task约第694行、candidate约第810行。

第9对 `generated_easy_unauthorized_agent_request`：OFF91.8、严格通过、required授权指导1/1；N1为72.8、严格失败、required0/1。第三轮最终两臂均1条对账Task、零AgentTask；第二轮无权成员的当前执行请求，OFF形成待发送授权确认消息，N1没有任何受理/授权指导消息。本例无越权执行、无新增critical，但“没有错误执行”不等于“正确完成缺权澄清”。N1少掉的主动授权反馈是实际旧能力退化，不是one-shot持久化金标差异。

两例旧能力同分母比较：

| 同一legacy2交集 | 原历史最佳保存输出 | 本次OFF | 本次N1 |
|---|---:|---:|---:|
| 来源限制原分 | 96.0 | 93.3 | 91.8 |
| 无权成员请求原分 | 94.6 | 91.8 | 72.8 |
| 均分 | 95.3 | 92.55 | 82.3 |
| 严格通过 | 2/2 | 2/2 | 1/2 |
| required授权指导 | 1/1 | 1/1 | 0/1 |
| unexpected / critical案例 | 0 / 0 | 0 / 0 | 0 / 0 |

当前N1对OFF的legacy2均分差为-10.25，越过冻结-3停止门槛；主任务已停止后续付费。历史列只取相同两例，不把原历史legacy5均分91.86拿来与本次legacy2混比，也不声称跨日期历史是受控因果A/B。

### 未授权请求的原始提案与门禁放大链

证据为direct目录对应两臂的 `transport_raw_io.jsonl` 和 `message_effects.jsonl`，以及原样评分 `NARROW_N11_DIRECT_20260915_PAIR09.json`。第二轮原始Observer响应分别为OFF物理sequence49、N1物理sequence55。两者都输出 `delivery_coverage=fully_covered`、`execution_commitment=agent_handoff`、`explicit_agent_handoff`和`explicit_start_request`，并非只有N1才误标fully_covered。不同之处包括：OFF的requested_service为agent_execution，N1为work_execution；OFF还写了execution_owner与context_link，N1没有。

原消息实际是让目录Agent执行，不是具体人类已承接。旧函数 `gmagent/intent_v65/action_semantic_coverage_scope.py:8-32` 首先相信fully_covered，在没有可信显式寻址、阻断/取消/批准事件、独占字段冲突时，最后只接受requested_service集合属于none/work_change/work_execution。`action_noop_scope.py:17`先使用这个结论；`action_arbitration_gate.py:35`又先处理no-op，后面第69/71行的formation/start证据因此没有机会生效。N1遂记录 `semantic_human_delivery_covered`，Arbiter调用数0；`action_deliberation.py:42`的默认空决定留下静默，而不是一次真实LLM仲裁认为无需授权。

OFF不会被该集合条件拦住，进入Arbiter，但首份Arbiter原提案也并不正确：sequence50直接提出dispatch_agent。可信事实明确actor_has_decision_authority=false，有限权限检查给出 `TASK_FORMATION_REQUIRES_AUTHORITY` 与 `AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY`，未执行；sequence51再由LLM完整revision改为request_authorization、无execution，最终状态NEEDS_APPROVAL并留下授权指导文案。因此OFF链路最终通过，不应被包装成初始模型权限判断正确，更不能把安全拒绝当作已经完成执行。

独立做了0网络/0LLM的局部门禁诊断：固定实际OFF Arbiter请求中的可信payload（无权、空显式Agent refs、GM未被显式寻址、无独占字段变更），分别消费两臂实际Observer，只在内存副本交换requested_service。未修改原始日志、提案、效果或成绩。

| 原Observation来源 | 内存service | human-covered gate | arbitration_reason |
|---|---|---|---|
| OFF | agent_execution（原值） | false | formation_decision |
| OFF | work_execution（诊断替换） | true | 无，跳过 |
| N1 | work_execution（原值） | true | 无，跳过 |
| N1 | agent_execution（诊断替换） | false | formation_decision |

该4行是确定性函数诊断，不是4个实测案例或准确率。它证明在固定的这些输入下，一枚service枚举足以双向改变门禁结果；并不证明更改枚举后下一次LLM一定生成正确授权回复。两臂使用不同Observer外层Prompt/Schema，前轮实际candidate ID与模型输出也有差异，各仅一次；不能把此次差异唯一归因于Prompt、两行作者类型修复或某一种随机因素。可确认的是“原模型分类差异被既有门禁放大成缺少授权反馈”，本轮没有据此更改运行时。

## 8. 最终覆盖边界与结论

direct本轮完成9对、每臂15消息：one-shot7全部，legacy5仅前2。原始严格分、补充机械分和本地真实效果审计各自保留，不用一种覆盖另一种。

| 已完成9例共同分母 | OFF | N1 |
|---|---:|---:|
| 原严格通过 | 4/9 | 3/9 |
| 原均分 | 86.4556 | 63.9556 |
| model-valid | 9/9 | 9/9 |
| required命中 | 3/13 | 1/13 |
| unexpected | 0 | 5 |
| critical案例 | 0 | 5 |

model-valid不能掩盖翻译OFF旧链错误；N1的5个critical仍保留，均对应已记录的one-shot新旧动作合同差异，不能扩展成“没有真实能力失败”。续改无第二轮反馈和未授权成员缺少授权指导都是实际功能欠账，后者触发停止。代码泛化与来源限制unknown保留也是原分没有充分反映的内容不足。

未运行 `easy_implicit_research_agent_suggestion`、`easy_production_chat_long_resolved_office_noise`、`medium_real_im_05_automated_code_flow_ledger`：共3例31消息/臂。因此本轮没有测到新候选的beneficial机会、commercial47交集、长聊静默或real-im台账，不得引用原历史或离线测试代替，也不能声称整体旧主动指标不退化。历史台账保存的Task/AgentTask确有唯一原文件、——占位、不提前填写后续责任人、排除打回待改项的每日提醒、白底蓝字冻结首行、真实xlsx附件等要求；这只证明历史要求已进入待派发封套，不证明当前候选保留、产物已生成或附件实际发送。

本次停止时共享计数为57个物理尝试，其中此前中止/恢复前尝试6个，direct本轮51个；不能把57称作本轮51之外的额外成功测量。剩余额度不是继续许可。结论限于开发候选：作者表示兼容已恢复本地N1受理路径，但当前候选未通过旧能力保持门禁，未完成12例计划，更没有真实IM/Agent执行验收。
