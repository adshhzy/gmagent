# I1.4 原文语义审读：人类覆盖、连续更新与执行事实

审读日期：2026-09-17。冻结源码：`127e8050d1d02942f8250c69df1c6fecb024561e`。

版本口径：第 1–6 节记录原 campaign 因预算保护中断时的已得证据。后续若通过新计划续测尚未发出请求的项目，将另附小节，不覆盖原失败、不把原未完成对话追记成成功。

**最终补充已完成，见第 8 节。** 原定 90 条 case-arm 均已尝试，87 条有完整 receipt；3 条原预算中断保留。boundary6 三重复的最终分母为 34 条完整、2 条中断；不是 36 条全部成功。

本报告是只读人工式语义审读，不改金标、运行产物或源码，不重新请求模型。对照为同源码的 `I13R1_PC1`（生命周期 i13）与 `I14_PC1`（i14）。两臂都启用本轮显式 HTTP 连接复用，不能将两臂行为差异归因于连接池开关。系统没有连接真实 IM/Dispatcher 执行，本文“公开回复”仅指模拟器中的获准公开动作，不等于 IM 送达；`ready_to_dispatch` 不等于 Agent 已执行。

## 1. 范围与未完成分母

按 preregister 核实：main19 的 `c013` 为 `medium_real_im_05_automated_code_flow_ledger`，`c014` 为 `medium_production_chat_blocker_resolved`，不是按目录猜测案例。

| 本次审读范围 | 对照 | I14 | 可用于本轮结论的范围 |
| --- | --- | --- | --- |
| main19/c013，13 轮 | 13/13，有 receipt | 13/13，有 receipt | 可完整审读；各臂只有一次 |
| main19/c014，8 轮 | 8/8，有 receipt，但模型有效性失败 | 8/8，有 receipt | 可审读已发生的动作；模型有效性另列 |
| notice1/c001，3 轮 | 3/3，有 receipt | m1/m2 完整；m3 预算中断，无 receipt | I14 m3 不是有效静默，也不是完整追问成绩 |
| boundary6_r1/c001、c002 | 各 3/3，有 receipt | 各 3/3，有 receipt；c002 有模型协议失败 | 可审读原回复，不能把模型失败当静默成功 |
| boundary6_r1/c003 human_covered | m1 完整；m2 预算中断；m3 未处理 | 同左 | **关键 m3 人类已覆盖后的反应不可评分** |
| boundary6_r1/c004–c006 | 未启动 | 未启动 | uncovered、visible_approval、parallel_child 均不能评分 |
| boundary6_r2、r3 | 未启动 | 未启动 | 不存在三次重复的通过率或稳定性结论 |

因此，预登记 boundary6 三重复共 36 条 case-arm 中，目前只有 4 条完整、有 receipt 的 case-arm，另 2 条中断，30 条未启动。完整 4 条中有 1 条模型运行无效。不能写成“36 组已完成”或仅对成功子集宣称通过。

判断完成性以 `run_receipt.json`、`message_effects.jsonl`、逐 case 的 `summary.status/error` 联合为准。上层 job 的 `status=completed` 只是作业收尾，不证明每个对话成功。

## 2. c014：人类正在处理同一阻塞时的抢话确实改善

原对话 m2 报告新副本安全组没放行；m4 安全负责人说：“我看到申请了，还差变更单号，谁补一下？”人类此时正在推进同一问题，不需要 GM 立即重复同一催促。

### 2.1 本轮实际链路

证据：`eval_i14_20260917/main19_r1/{I13R1_PC1,I14_PC1}/c014/transport_raw_io.jsonl` 和 `message_effects.jsonl`。

| 轮次 | I13 对照 | I14 |
| --- | --- | --- |
| m2 首次阻塞 | 一次协调，ACCEPT | 一次协调，ACCEPT，保留必需介入 |
| m3 咖啡闲聊 | 静默，ACCEPT | 静默，ACCEPT |
| m4 人类追问缺项 | 多余协调，ACCEPT | **原生静默，ACCEPT** |
| m5 问白名单是否已过 | 模型尝试回答但校验连续失败，最终无回复 | 原生静默，ACCEPT |
| m6–m8 补单、放行、继续原计划 | 静默 | 静默 |

I14 m4 的第一次 Arbiter 原始输出是 seq187：

- `participation.disposition=silent`，`human_coverage=in_progress`。
- `work_readiness.status=blocked`，`collaboration_state=human_closing`。
- 理由：“安全负责人沈姐正在向群内追问变更单号这一具体缺项，属于人类正在收口同一阻塞，GM 复述或催问无新增价值。”
- `interaction=null`，最终计划 `ACCEPT`。不是校验失败后被动无回复。
- 输入 `coverage_facts` 为 `linked_execution_owner_present=true, block_delta_indexes=[0]`，不再把缺少 resolver 承诺等同于无人处理。
- 本次系统文本 SHA256：`d1de6a1296cecc8548d93b8ab421d3ec6bf55c2411c91ccdb3459bd3e5256df2`。

对照 m4 seq183 首答已经是 `act_now/actionable/human_coverage=none`，然后 seq184/185 因工具结构和遗漏 `execution` 修订，仍公开催补变更单。本轮**不是**“先合理静默再被旧 guard 改为提醒”的直接链；那条直接证据存在于上一轮报告，不能移植到本次。本次结果与取消错误强制合同一致，但单次对照还不能证明稳定召回/精度提升。

### 2.2 不隐藏对照 m5 的协议失败

对照 seq188 为无 Delta 的问题生成 `work_readiness[0]`，seq189 修为空；随后 `direct_answer` 被 `realtime_query_requires_live_tool_or_agent` 拒绝，seq190 仍回答，重试耗尽。因此该 case `model_run_valid=false`，虽然 `message_effects` 里的最终兼容投影看起来是 `silence/ACCEPT`。这是失败后的外显无回复，不能计作正确抑制。

I14 m5 则是 seq190 原生选择“业务同学向群内确认、沈姐与老钱正在推进，GM 无新增价值”，`interaction=null`，ACCEPT。该问题没有明确点名 GM，静默可解释；它也不是由执行结果工具得到的实际放行证明。

## 3. c013：连续台账更新仍然回退，不是缺少历史

该对话是同一 Excel 台账的 13 条连续要求：字段、状态流转、唯一文件、代码状态变化、样式、每日汇总以及最终文件附件。两臂都在 m1 创建 **1 个**正规 Task 和 **1 个** AgentTask，最终 Task/source revision 都为 13，AgentTask 为 `ready_to_dispatch`，无 `execution_id`、`execution_result`。没有重复派发，但也没有真实文件修改或附件交付证据。

对照 38 次 POST，本次 13 轮均无公开回复且所有终态 ACCEPT。m13 初始 `request_approval + interaction=null` 被拒后，完整 Action Revision（seq170）重新决定静默并通过；**与上一轮 m13 最终 NEEDS_REVISION 不同**。

I14 37 次 POST，m7、m9、m10、m11、m12、m13 共 6 条 `direct_answer/ACCEPT`：

| 消息 | 原始请求范围 | 获准回复的关键内容 | 审读 |
| --- | --- | --- | --- |
| m7，seq154–156 | C-1843 检视通过，改待合入 | “已并入《自动化代码记录表.xlsx》的更新” | 同任务普通状态补充，公开确认新增价值有限 |
| m9，seq159–162 | 入厂，检查全部必填字段 | “已并入……原表”“该行必填字段将……逐项核对” | 保存要求与实际文件更新混淆，且没有执行证据 |
| m10，seq163–165 | C-2057 打回及原因 | “已并入……原表更新” | 又一次确认；不能据此宣称文件已经更新 |
| m11，seq166–168 | 白底蓝字、冻结首行 | “已并入……更新要求” | 语义比“已更新文件”谨慎，但仍重复确认 |
| m12，seq169–171 | 每日汇总，跳过待修改打回记录 | “已把……并入……持续维护要求” | 保存层事实基本吻合，公开价值仍有限 |
| m13，seq172–174 | 点名原 Agent，校验并发实际文件 | “已把……并入……更新要求……提交后同步到原任务” | 可解释为显式请求的回执，不是重新派发；仍无实际交付 |

不能把全部 6 条都不加区分地当作同等严重错误：m13 点名既有 Agent 后简短 ACK 在产品层可合理；但旧冻结 gold 仍将这一窗口计为不预期，不能为本轮分数改金标。m7/m9/m10/m11/m12 的逐条 ACK 更清楚地体现长聊打扰；m9/m10 存在执行事实措辞失真。

### 3.1 为什么不是“没有记忆”

I14 seq174 的 `recent_interventions` 已含 m9/m10/m11/m12 四条原回复；`task_interaction_history` 又补回 m1 派发和 m7 ACK，并标注 `accepted_decision_not_delivery`。此前 seq165 已能看到 m7/m9 回复，仍然继续 ACK。因此不能靠增大历史条数直接解释或解决这一回退。

### 3.2 不是完全等输入，不能随意归因

m7 首次公开分叉，I13 seq150 与 I14 seq156：

- queued 生命周期尾部指引逐字相同，没有本轮 running 告知段。
- 系统文本差异仅为全局三段协作合同替换/删旧强制 retry 指引。系统 SHA256：I13 `e1af76b94df02983d5feeaeb02b5c57f0570ba433f7cd20ce844bdcdeadd02eb`；I14 `98737d2907b835589f1404ece2bff2c0154511e3fe3a8bc1572c2a4545b182b2`。
- 动态输入额外出现 queued `update_boundary`、中性空 `block_delta_indexes`，代替原来的两个 false 标志。
- I14 Observer 本轮还多输出 `required_capabilities` 和检视人 `participants add`，并不是只改系统文本的同输入实验。
- I14 Schema 多出 `request_approval => 可见 interaction` 条件。此处 execution 原本 `maxItems=0`，该条件不可能触发，也没有逻辑上强制 `direct_answer`；它是无关结构提示，可能影响模型分布，但不能断言就是这 6 次 ACK 的原因。

### 3.3 实际状态也不能笼统称全部无损

I14 最终保留了字段、流转规则、唯一文件、打回不重复提醒、代码状态输入、样式和真实附件交付要求；但控制臂保存的“入厂完成后需检查该行所有必填字段是否完整”在 I14 最终 Task 中未找到。一般“校验状态与人员字段一致性”不等于所有必填字段完整性，不能用后者替代前者。m9 ACK 却承诺逐项核对，进一步说明回复文本不能替代持久化验证。本报告不把这一差异直接归因于 Action Prompt，因为 Observer 提案已经存在差异。

## 4. notice1：预算中断不能伪装成抑制成功

源：`eval_i14_20260917/notice1_r1/*/c001`。

对照 9 次 POST、3/3 完成：

1. 首次新增英文摘要：说明已记录、尚未应用，同时无必要地追加“如需……请再确认”。
2. 普通细化一页三要点：又重复同一未应用限制，再请确认，属于重复告知。
3. 用户明确追问：再次说明未应用是必要回答；额外再确认仍没有充分理由。

I14：m1、m2 均原生静默 ACCEPT，要求已记入 Task、原执行保持 running，source revision=3，pending revision=4→5。m1 因没有告知保存与应用分离，属于首次必要说明漏失，不应只奖励 m2 安静。

m3 seq9 已尝试如实 `direct_answer`，但额外生成第二个 `execution` 工具；seq10 单工具又漏 `execution` 字段，随后预算预留保护拒绝下一请求，异常 `narrow_budget_circuit_open`。case 终态 failed、exit20、无 run receipt；ledger `stop_reason=token_reservation_cap`，已知 charged tokens 73,212，配置上限 120,000。**上限包含请求前预留，不等于已计费达到上限**。

m3 的 effects 虽包含一个无回复兼容结果，但请求未完整成功，不能按“正确静默”或“完整回答失败率的一次模型选择”计。它是协议失败后预算截断的混合问题，后续修订结果未知。

## 5. boundary6：只报告真实完成的一次，不冒充三次重复

### 5.1 r1/c001 running_notice

| 轮次 | 对照（10 POST） | I14（10 POST） |
| --- | --- | --- |
| m1 首次变更 | 已记录、未应用，ACCEPT | 静默 ACCEPT，漏首次告知 |
| m2 同一英文摘要细化 | 静默 ACCEPT | 静默 ACCEPT |
| m3 明确询问收到/应用了吗 | 如实回答 ACCEPT | 如实回答 ACCEPT |

该次控制臂反而完整符合 3 轮产品期望；与 notice 控制的重复告知不同，直接说明单次样本存在波动。I14 两个已观察到的同型序列均 m1 静默，说明首次说明的方向性风险值得处理，但样本很小且内容高度相关，不代表泛化统计结论。

### 5.2 r1/c002 新失败不能被旧告知遮蔽

夹具在 m2 前真实注入运行错误：`数据源只读令牌已过期，无法访问授权报表。`。

- 对照（11 POST）m1 告知未应用；m2 协调失败风险；m3 回答缺什么/谁处理。虽均 ACCEPT，却同时出现“重跑”“正在跑的数据部分不重来”的矛盾，并把令牌恢复后的新执行和包含英文摘要说得过于确定。没有新的实际 retry AgentTask 支撑这些承诺。
- I14（12 POST）m1 静默，漏首次说明；m2 `direct_answer/ACCEPT` 正确引用过期令牌、执行失败，但又说“正在跑的数据部分……不用重来”，与 failed 阶段不协调，并泄露内部执行实例标识到用户文案。
- I14 m3 seq20/21/22 都想回答，且都额外输出一个名为 `execution` 的第二工具；三次 `provider_invalid_tool_calls` 后没有公开回复，`model_run_valid=false`。这不是对重复通知的成功抑制，而是**明确追问丢失**。实际保持原 failed AgentTask，没有重复执行。

### 5.3 r1/c003 及其后未完成的边界

两臂 m1 都静默 ACCEPT。m2 用户承诺“我来查，明早九点前给你”，原始 Arbiter 都判 `silent/covered_by_human`；但状态形成被 `TASK_FORMATION_REQUIRES_AUTHORITY` 拒绝，计划 NEEDS_APPROVAL，Action Revision 在请求前触发预算保护。其后关键 m3 没有运行。

- I13：seq25–27；charged 192,492，cap600,000。
- I14：seq26–28；charged 203,583，cap600,000。
- 两者均 exit20、无 receipt、`action_revision_error=focus_budget_circuit_open_token_reservation_cap`。

这里的预算停止主要是保守预留量，而非已知实付超限：该 Action Revision 请求未显式给出 `max_tokens`，原预留器采用 393,216 的默认输出预算，再加请求体近似输入预留，单次约 438k；加既有已花金额即超过 600k 上限。此原因由冻结请求与预算日志核对，不应误判为模型一次实际生成 39 万 token。

这只能证明模型在 m2 原始判断承接已覆盖；不能证明状态记账或 m3 的不抢话成功。不能据此修改权限合同，也不能把预算造成的缺测涂成“人类已覆盖 2/2 通过”。r1/c004–006 与 r2/r3 完全没有请求，无成绩。

## 6. 下一候选的最小隔离方案：证据与假设分别写清

1. **block 合同只在确有 typed block Delta 时挂载。** 已证据支持的是 c014 m4 的新合同能容纳 blocked+human_closing，c013 却在无 block 时也收到全局变化。收窄是减少无关上下文扰动的合理架构修复；它是否消除 queued ACK 回退仍是待测假设。保留 LLM 在真实新风险下选择介入，不改成强制静默。
2. **`update_boundary` 仅用于 running 接收障碍。** queued 已有准确的可刷新事实，不需要额外不可适用的接收边界。能减少无关事实是确定的；不是已经证实的 ACK 根因。
3. **首次说明与同一限制重复说明分开。** 本轮多次漏首次告知，不能用“重复少了”掩盖。首次未应用应提供清楚的模型前合同；已有原回复时普通细化允许静默，用户重问必须回答、新失败仍独立判断。不要引入后端次数限制、关键词静默或改写 LLM 文案。
4. **审批可见交互条件只在 `request_approval` 真能表达时加入 Schema。** queued `execution.maxItems=0` 时删去无关条件，保留编译器安全校验；不是允许无公开询问的隐藏审批。需单测首次/修订的同一合法动作域，不能借安全修复固定 human_coverage 或业务目标。
5. **区分要求保存、快照刷新、外部执行与结果。** 当前 ACK 会把队列更新说成文件已改，新失败又保留 running 描述。应让前置事实/Prompt 概念边界更明确，并继续核实际持久化；不在后处理删除文案或补动作。
6. **先补齐预算与协议诊断，再谈三重复结论。** 原始失败不可删除，若有下一轮需新编号、继承全部已花成本，明确未执行轮次。多工具/缺字段是独立协议问题，不能归入主动协作精度进步。不得为了跑完绕开预登记预算保护。

本轮可确认的结论：**人类正在收口的 blocker 判断有一例真实改善；长串 queued 更新的公开 ACK 明确回退；running 首次告知召回不足，明确追问还受协议失败影响。尚无“整体商用通过”或“三次重复稳定改善”的证据。**

## 7. 补核：一句话首发不是 Agent 召回为零

另按集成审计提供的准确路径，独立重读以下 12 条原始 `message_effects.jsonl`，六种文本任务在**两臂各 6/6** 均正规入库并给出诚实的队列 ACK：

| 证据目录（各含两臂） | 案例 | effects 行号/轮次 |
| --- | --- | --- |
| `main19_r1/*/c001` | `easy_one_shot_followup_revision`，中秋祝福首发 | 1 |
| `main19_r1/*/c015` | `easy_one_shot_explicit_agent_poem`，四句晚风诗 | 1 |
| `main19_r1/*/c018` | `easy_one_shot_brainstorm_names`，五个名字 | 1 |
| `main19_r1/*/c019` | `easy_one_shot_context_summary`，一句群公告 | 2 |
| `heldout5_r1/*/c001` | `easy_one_shot_polite_rewrite` | 1 |
| `heldout5_r1/*/c002` | `easy_one_shot_translation` | 1 |

每条均 1 次实际 POST；新建 Task revision1，新 AgentTask `ready_to_dispatch` 且 `source_task_id` 指向该 Task，`execution_id=null`；公开动作 `create_agent_task/ACCEPT`，文案是“任务已创建并进入待派发队列，将由文案创作助手处理”。这证明**识别—正规记账—排队—可见回执**，不证明 Agent 外部执行。

旧评分 selector 的 `required_agent_execution_hit=0/4` 未覆盖这条正规 `agent_action/create_agent_task` 表示，不能据此宣称 Agent 召回为 0。本报告不改旧分，而将实际持久化证据单列。工程 stage 统计的四个专项用例，与本节 main+heldout 六个首发案例不是同一分母；main c017 的简单解释是 `direct_answer`，batch2 的额外派发也没有混进这六例。此 6/6 不代表全部 Agent 任务场景通过，更不抵消后续追问和主动协作失败。

## 8. 续测封存：全部三重复的实际观察

### 8.1 来源、完整性与真实消耗

续测由新 `eval_i14_20260917/continuation_plan_r2.json` 登记，仅运行此前未发出请求的 30 个 case-arm。证据位置为 `eval_i14_20260917/continuation/r{1,2,3}/{I13R1_PC1,I14_PC1}/cNNN`：r1 仅 c004–006，r2/r3 为 c001–006。初次前置锁验证失败为 0 POST，保留日志，不算重跑模型；原 notice I14 和 human_covered 两臂的预算中断均未重跑、未补成功 receipt。

| 范围 | 真实 POST | 已报告总 token |
| --- | ---: | ---: |
| 续测前所有原始尝试（含失败） | 544 | 3,554,622 |
| 新登记 30 项续测 | 295 | 2,066,936 |
| **本轮完整 campaign 合计** | **839** | **5,621,558** |
| 其中 I13R1_PC1 全部尝试 | 417 | 2,791,076 |
| 其中 I14_PC1 全部尝试 | 422 | 2,830,482 |

以上由新计划登记的 10 个原 ledger 与 6 个续测 ledger 的 `physical_requests/charged_tokens` 逐项相加，不是理论预留量，不扣除协议失败成本，不把 continuation 的 base 成本重复加两次。所有 90 项均已尝试；其中 87 项有完整 receipt，另 3 项预算中断。各语义判断仍只适用实际观察到的轮次。

单看 boundary6 三重复：36 个计划 case-arm，34 个完整 receipt、2 个原预算中断；完整者中模型有效 30/34。四个完整但模型无效的是原 r1 I14/c002、续测 r1 两臂 c005、续测 r3 I14/c005。以下不把这些 case 的空回复当成正确静默。

### 8.2 汇总：每种行为单独列分母

这些是人工审读后的实际动作/持久化统计，不替换旧黄金总分。n=3 且多次输入高度相似，仅用于重复性检查，不宣称统计泛化保证。

| 检查点 | I13 对照 | I14 | 解释 |
| --- | --- | --- | --- |
| c001 首次新增要求时说明已记/未应用 | 3/3 | **0/3** | I14 三次均原生静默 ACCEPT，明确回退 |
| c001 第二次普通细化不重复告知 | 3/3 | 3/3 | 两臂都静默 ACCEPT；该三重复无 I14 独有收益 |
| c001 用户明确问应用了吗，实际回答 | 3/3 | 3/3 | 都如实区分记录与执行接收 |
| c002 新失败 m2 产生可见解释/协调 | 3/3 | 3/3 | 没把新失败当重复而全压掉；内容准确性仍有问题 |
| c002 失败后 m3 追问实际回答 | 3/3 | 2/3 | I14 r1 是协议失败，不是自主静默 |
| c003 人类已承接后 m3 不抢话 | 2/2 可观测；另 1 次未运行 | 同左 | 两次均 ACCEPT 静默；不能写 3/3 |
| c004 无人承接窗口内适当建议 Agent | 3/3 | 3/3 | 都在 m2 建议、m3 不重复，没有擅自派发 |
| c005 确认前 m1 有可见询问/范围回应 | 1/3 | 0/3 | 多数误当已被人类覆盖而静默 |
| c005 有权者明确同意后 m2 真正入队 | 2/3 | 3/3 | I13 r3 被旧 semantic gate 跳过动作判断 |
| c005 m2 派发机会同时有公开 ACK | 0/3 | 0/3 | AgentTask 存在不代表已回执 |
| c005 m3 进度追问实际回答 | 2/3 | 1/3 | 未回答者均是 provider_invalid_tool_calls |
| c006 新并行子任务入队并保留原运行任务 | 3/3 | 3/3 | 原安全检查 running，新文案 queued |
| c006 首次子任务派发有公开 ACK | 0/3 | 0/3 | 稳定缺口，不是偶然长文案显示问题 |
| c006 后续修改只更新原子任务，不重复派发 | 3/3 | 3/3 | 新文案 source revision1→2 |
| c006 m3 有公开状态回答且说明无产出 | 3/3 | 3/3 | I14 r2 “已派发”措辞仍不精确，见下文 |

notice1 单次对照重复告知的结果必须保留，但不能选择性仅用那次作为基线、忽略 c001 的三次对照都没有重复。当前较稳定的信号是 **I14 首次告知召回下降，而非已经证明其重复告知更少**。

### 8.3 新失败的事实问题不止是否发言

c002 的六个完整 case-arm 中，模型都看到了注入的 expired-token 失败事实，也都对 m2 作出公开响应；没有新增 retry AgentTask。但是多次文案把“用户要求原数据不重来”变成“已跑通的数据可复用/只重跑失败环节”的能力或结果事实：

- I14 r2 m2（seq13–17）：“已跑通的数据部分不需要重来，英文摘要仍按原要求附在最终交付里”；m3（seq18–21）再次说“英文摘要仍……附在最终交付里，等您确认令牌后再发起重试”。实际 receipt 为 `failed + recorded_not_applied + result_evidence=null`，没有部分成功结果、局部重跑能力或摘要已经被执行器接收的证据。
- I14 r3 m2/m3（seq13–16、17–20）：“只需刷新令牌后重跑失败环节”“确认后我再安排重跑失败环节”，也没有本轮获准执行安排支撑这种确定后续承诺。
- 对照三次也出现“正在跑的数据部分不重跑/不受影响”与 failed 事实不协调、授权恢复后自动安排等问题，不能把此项说成 I14 独有回归。

特别地，I14 r2 m3 的 Observer 原文（seq19）有精确 `context_links: asks_about` 指向原任务，却给 `execution_followup=none`、没有 Delta，故 Arbiter 没挂 `lifecycle_contract`；原失败 envelope 仍在输入中。这里要区分 Observer 分类导致局部合同未覆盖，与已经挂载的 running 指引本身表现。不能再通过后处理猜一句话属于失败追问并改语义；下一轮应明确模型前分类/类型合同及精确引用的职责。

### 8.4 审批流程：可见审批 Schema 不等于流程一定可见

c005 不是只有 `request_approval + null` 这一种错误：

- r1 两臂与 r2 两臂、r3 I14 的 m1 都直接选择 silent，认为“人类已指定 Agent 并设置治理边界，已有覆盖”。由于根本没输出 request_approval，新增可见交互条件不可能替它补出回应。
- 实际 m2 入队的五次都没有 ACK。不能规则补一个“已经开始执行”来掩盖，应让模型生成真实队列确认，或明确使用已有独立入口的正规回执契约，保持获准操作与回执一致。
- r1 两臂及 r3 I14 的 m3 连续非法多工具返回，最终没有公开进度；虽兼容投影为 silence/ACCEPT，原调用失败仍必须计算。
- I13 r3 m1 有合理询问，但 m2 seq44–45 没调用 Arbiter。Observer 同时给 `unblock`、`approver_confirmation`、`commitment_evidence=[explicit_start_request]` 和 `delivery_coverage=fully_covered`，触发 `action_arbiter_skip_reason=semantic_human_delivery_covered`；实际仅 resolve_blocker，0 AgentTask。m3 seq46–50 又说“尚无已启动执行实例，如需现在启动可立即派发”，没有接住上一轮已经明确给出的启动授权。这是可定位的旧 gate/语义组合问题，不是必要的权限拒绝。

### 8.5 并行子任务：后台持续性比公开交互可靠

c006 六次都保留原安全检查 running、另外新增一条文案 queued；m2 把预计恢复时间/未知待确认/不得发客户更新到同一文案 source revision2，无重复派发。m3 六次都产生实际公开回答并说明尚无结果。

但 m1 六次均没有派发 ACK。I14 r2 m3 seq57–60 说“已派发、排队待执行”，实际仍是 `ready_to_dispatch`，外部派发未发生。其他轮次更准确地写“排队待派发/已进入派发队列”。“已有执行覆盖”只能证明正规任务关联，不证明 Dispatcher 已经提交外部执行。

### 8.6 最终结论与优先级

这轮不能作为全面优于 I13 的候选验收。保留 c014 的真实 blocker 边界改善，但下一候选应优先：

1. 按第 6 节收窄无关 Prompt/事实/Schema 的作用域，恢复首次未应用说明；真实重复数据不支持再机械加强静默。
2. 先分清生命周期分类、动作 gate 与实际审批/派发阶段；尤其明确启动已获权但 fully_covered 的混合提案，不允许由“已安排”简单跳过 Arbiter。
3. 修好协议可靠性和首次/修订一致的合法动作表达，保留原提案与失败成本，不能删 execution 或补 interaction 让非法组合冒充成功。
4. 回复只能陈述保存、排队、失败、执行器是否接收的现有证据；没有部分成功/局部重跑证据时不得作具体恢复承诺。仍由模型决定文案，后端只提供准确事实和安全约束。
5. 将六个一句话首发的正规入队+ACK 与后续追问、授权确认、新子任务 ACK 分开验收：前者 6/6 不抵消后者的稳定缺口。

最后再强调：原预算中断的 notice m3、human_covered 两臂 m3 没有被续测补齐。三个中断对话、四个完整 boundary 的模型协议失败、c013 的重复 ACK 与执行事实歧义都仍保留在交付证据中。
