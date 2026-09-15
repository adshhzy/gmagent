# N1.1 真实配对评测：旧能力门禁停止

2026-09-15。结论：**未验收，不得宣称无退化。** 原计划 12 对、每臂 46 条消息，实际完成前 9 对、每臂 15 条消息；后 3 对未启动。单次任务入口出现正确的本地正式任务交接，但旧场景的必要授权回复丢失，已按预注册负向门禁停止所有付费调用。

## 冻结与方法

- 同一个冻结 HEAD：`fc22518f0dd3de8ac962617f34481a5268b385ab`；runtime 源 SHA256：`0aadf7259c71b2d6c3de83587e0eefe38fc37526444b98b8501270848a4db733`。18 个 arm/case 前后来源记录一致。基线 V696：`fb1451c1ecf4270c7d9c849205a56a458d9febad`。
- 同一只读 CAL 冻结输入/合同/消息时钟；bundle SHA256：`eb7387ec88499dd3a69b884800782e6fb8e822765a381ba665fba9079469a313`。每个完整对话只跑一次，真实消费前轮状态，不按金标重置；始终逐 case OFF → N1，各 arm 独立进程，concurrency=1。
- OFF：`GM_AGENT_ONESHOT_ENTRY_VERSION=legacy`；N1：`n1`。其他配置相同：pipeline 6.5、semantic/action wire 6.9、legacy Observer-action/Action-protocol、auto_authorized。完整配置保存在各 case 的 `preflight.json`，真实请求在 `pending_request.jsonl`。
- Official DeepSeek，请求 `deepseek-v4-flash`，返回标识 `deepseek-flash`；thinking disabled、temperature=0、strict beta 由原 runtime 处理。仅进程 `NO_PROXY=api.deepseek.com`，两臂一致；不改系统代理、endpoint 或 model，无 mock/provider failover。
- 独立评分器：`D:/dev/MAOS/gmagent-v7-native`，commit `7ad263b4b5f9befa07748236c8da8c30c1c046fe`，schema **2.19 / contracts 2.9**。评分无 LLM 调用；旧金标、原分、原 violations 和分母均未修改。
- harness SHA256：`21c0c98e7c4e449763b91525bb2044c5787ad12e30389d2736a089deeb417630`；本次恢复期间未改 harness 或 runtime。每 POST 绝对 180 秒（含完整读响应）、first402/transport/runtime failure 停止、全局 180 physical / 3M token 上限。

## 原生评分与历史交集

以下只是原生 strict/required 指标，不混入额外的正式任务效果审计。

| 切片 | 均分 OFF → N1 | strict OFF → N1 | required OFF → N1 | unexpected OFF → N1 | critical cases OFF → N1 |
|---|---:|---:|---:|---:|---:|
| 本轮已测 9 对 | 86.46 → 63.96 | 4/9 → 3/9 | 3/13 → 1/13 | 0 → 5 | 0 → 5 |
| one-shot 7 对 | 84.71 → 58.71 | 2/7 → 2/7 | 2/12 → 1/12 | 0 → 5 | 0 → 5 |
| legacy 已测 2 对 | 92.55 → 82.30 | 2/2 → 1/2 | 1/1 → 0/1 | 0 → 0 | 0 → 0 |

已测切片 commercial47 适用数为 0，beneficial 机会数为 0，不能报为这些指标 100% 通过。原生 model_run_valid 双方均 9/9，但不代表首次结构正确或语义正确，错误分层见下文。

旧 one-shot 金标要求 ephemeral `invoke_agent/execute_agent`，不允许正式 Task。N1 的 5 个正式交接案例因此各保留 critical `unapproved_agent_dispatch` 和 major `premature_formal_task`，旧 handoff overlay 也不通过：它只接收 `group_message`，而真实 N1 decision 是 `dispatch_agent`。不能把这些原分改成通过，也不能把派生 artifact 标成模型 `invoke_agent`。主和独立 reviewer 预先记录合同差异后才授权扩展，依据见 `NARROW_N11_DIRECT_20260915_GATE_REVIEW.md`。一个消息可以同时有执行及公开交接两个机会，不是两句话。

最终历史对比只使用共同已测的 `source_restriction`、`unauthorized_agent_request` 两例：

| 同 legacy2 交集 | 来源限制分 | 未授权请求分 | 均分 | strict | required | unexpected / critical |
|---|---:|---:|---:|---:|---:|---:|
| 原 8 月历史最佳 V696 | 96.0 | 94.6 | 95.30 | 2/2 | 1/1 | 0 / 0 |
| 9 月 12 日 CAL V696 | 91.8 | 92.8 | 92.30 | 2/2 | 1/1 | 0 / 0 |
| 本轮 OFF | 93.3 | 91.8 | 92.55 | 2/2 | 1/1 | 0 / 0 |
| 本轮 N1 | 91.8 | 72.8 | 82.30 | 1/2 | 0/1 | 0 / 0 |

历史只作描述，不是本轮同时运行的对照。原 8 月最佳来源：`D:/dev/MAOS/gmagent-o29-20260914/reports/CAL_20260912_historical95_rescore.json`，同 scorer 2.19/contracts 2.9；原 one-shot7 没有 8 月历史成绩。历史完整 legacy5 为均分 91.86、strict 3/5、commercial 3/3、required 2/2、beneficial 1/1、unexpected/critical 均 0，但后三例在本轮未测，不能补入当前分母。CAL 同已测9均分 87.29、strict 4/9、required 3/13；完整原件只读保存在 `NARROW_20260915_historical_same12.json`。

## 实际任务与公开行为审计（不替换原分）

| 顺序 / case 简称 | OFF / N1 分 | 每臂各消息 POST 数 OFF / N1 | 原始及最终行为 |
|---|---:|---|---|
| 1 plain_poem | 78 / 43 | [2] / [1] | OFF 静默；N1 正确授权的单 Task + linked ready AgentTask + 待派发回执。|
| 2 explicit_agent_poem | 91.3 / 43 | [2] / [1] | OFF 一个 ephemeral ready envelope，无公开回执；N1 正式交接保留“四句、晚风”和正确 Agent。|
| 3 human_addressee_silence | 98 / 98 | [2] / [2] | 双方原生 Observer/Arbiter 静默，0 Task/AgentTask/public，没有抢占小王。|
| 4 translation | 78 / 43 | [4] / [1] | OFF 多次 schema-invalid invoke_agent，最终错误后默认静默；N1 原句及译成英文要求完整进入正式 Task/AgentTask。|
| 5 code_snippet | 98 / 98 | [3] / [2] | 双方直接回答、无派发；主体保序去重适用于可哈希输入。双方错误附带说明 dict.fromkeys 能处理不可哈希值，N1 repr 也不能保证值相等语义。原 98 不代表完美代码说明。|
| 6 context_summary | 66 / 43 | [1,3] / [1,1] | OFF 直接给完整公告；N1 raw instruction 与实际 envelope 都含周五晚上上线、周四下班前测试、回滚两小时、一句公告，不只 evidence IDs。|
| 7 followup_revision | 83.7 / 43 | [3,2] / [1,1] | N1 同 Task/AgentTask rev1→2，旧中秋/不正式 + 新“不超过十字”进入真实约束；但第二轮误判 fully_covered，跳过 Arbiter，无反馈、新 command/attempt。OFF 第二轮也无反馈，另有一次合同恢复。不是完整续改通过。|
| 8 source_restriction | 93.3 / 91.8 | [1,1,2] / [1,1,2] | 双方第3轮才形成单 Task，无 Agent/public；来源限制保留。第2轮 candidate 已记录 unknown+链接，第3轮 LLM acceptance=set 覆盖使最终 Task 丢失该要求。历史最佳也有此旧欠账。N1 此例实际走 legacy Observer，-1.5 不作单次因果归因。|
| 9 unauthorized_agent_request | 91.8 / 72.8 | [1,3,2] / [1,1,2] | OFF 原始越权派发提案被安全拒绝，经 LLM 完整重决策后请求负责人授权；N1 必要授权回复丢失。双方最终均无 Agent 派发。|

N1 的 5 次新单次任务均有单正式 Task、正确关联 AgentTask、真实材料、正确目标和“已建任务、进入待派发队列”的回执。续改保持原关联，没有重复 Task。这里验证的是被逐消息序列化保存的 Engine 状态和 ready envelope，**不是外部 Agent 已执行/完成、真实 dispatcher 已送达或 IM 已收到**。Core SQLite/Outbox 测试是另列的离线证据，不能混称本次 paid 测试已覆盖真实 IM。

### 停止原因：真实旧能力下降

`unauthorized_agent_request` 第2轮的两臂原始 Observer 都有 `agent_handoff`、`explicit_start_request`，且都标 `delivery_coverage=fully_covered`。关键原生枚举不同：OFF 是 `requested_service=agent_execution`；N1 是 `work_execution`。后者进入旧 `semantic_human_delivery_covered` 短路，Arbiter 没被调用，必要的向有权者请求授权也就没有发生。该句不是新的 standalone one-shot，不能把失败归为 ephemeral/durable 评分契约差异；也不能称 N1 不影响旧场景语义。

legacy2 配对均分差为 **-10.25 < -3**，达到预注册停机阈值；strict 少1例、required 少1个机会。没有实际越权派发不能弥补必要介入召回丢失。root 确认执行门禁，使用 `BudgetCircuit.stop('legacy_mean_score_stop_threshold')` 只更新当前 direct ledger，未动任何旧账本。

## 性能、缓存与错误层级

下表为当前 direct 的同 9 对 / 每臂 15 条消息，不包括旧失败尝试。单位 ms；P50/P90 都是**消息处理或请求返回时延，不是回复送达/任务执行完成时延**。

| 指标 | OFF | N1 |
|---|---:|---:|
| physical POST / HTTP200 响应 | 32 / 32 | 19 / 19 |
| 输入 / 输出 token | 255,037 / 7,644 | 156,309 / 4,510 |
| 合计实报 token | 262,681 | 160,819 |
| cache read / cache miss token | 239,360 / 15,677 | 141,952 / 14,357 |
| 输入 cache hit 比例 | 93.85% | 90.81% |
| usage / cache telemetry 覆盖 | 100% / 100% | 100% / 100% |
| POST 时延 P50 / P90 | 2,401.924 / 2,893.866 | 2,169.169 / 3,036.727 |
| 消息处理时延 P50 / P90 | 4,840.505 / 8,325.061 | 2,264.133 / 5,298.253 |

one-shot7 实报 176,966 → 92,163 token、22 → 11 POST；legacy2 为 85,715 → 68,656 token、10 → 8 POST。固定 OFF→N1 顺序共享供应商缓存；N1 还少做了本该做的授权回复和续改反馈，业务输出并不等价，不能直接宣称同比性能提升。首对 N1 1.603 秒只是模型返回，1.671 秒是消息处理，均不是任务成功耗时。

物理阶段统计：OFF 16 Observer + 15 Arbiter + 1 action revision；N1 12 narrow Observer + 3 legacy Observer + 4 Arbiter。51 次完整 request/response、各次耗时/input/output/cache 在配套 JSON 的 `calls` 及原始 JSONL 中保留。

必须和 model_valid 分开披露：

- OFF translation：seq17 Observer，seq18–20 三次 Arbiter 的 `invoke_agent` 均因 schema execution 必须为空被拒；最终 `action_arbiter_error=StructuredOutputError` 后得到默认 silence，`call_failed=false`。不是模型正常选择不介入。
- OFF code/context/followup 首轮各有一次原生 Arbiter schema 修复，之后才直接回答。OFF followup 第2轮原 `session_execution` 引用触发 `contract_validation_error`，同模型 serial recovery 一次，最终静默。未切 provider/model。
- OFF unauthorized：seq49 Observer → seq50 Arbiter 初提 dispatch_agent → 安全校验 `TASK_FORMATION_REQUIRES_AUTHORITY` / `AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY` 拒绝 → seq51 LLM 完整 revision 为 request_authorization，最终无 AgentTask。通过是修订后的最终链路，不是首提案正确。
- 原生结构阶段统计 OFF first-pass 22/26、bounded 25/26，N1 19/19、19/19；OFF 原生 retry_count=3、serial_fallback_count=1、action_decision_error_count=1。translation 的额外物理重试并未计入其原生 retry_count，故请求数以网络审计为准。HTTP200/model_valid 不能当结构或语义 100% 成功。

## 预算与结束状态

| 项目 | 请求数 | 已报告 token | 未知用量预留 |
|---|---:|---:|---:|
| 本次 direct | 51 | 423,500 | 0 |
| 之前已完成响应 | 4 | 32,359 | 0 |
| 旧 seq1（五分钟未响应取消）及 seq6（代理 ConnectError） | 2 | 未知 | 78,484 |
| 累计 | 57 / 180 | 455,859 | 78,484 |

账本保守总量 **534,343 / 3,000,000** = 已报 455,859 + 未知预留 78,484；两次未知各预留 39,242，**预留不是实际耗用**。供应商端最终费用未知，不能把无响应当 0 token。原失败尝试、旧 lock/ledger 和恢复说明全部保留；当前 ledger 熔断理由为 `legacy_mean_score_stop_threshold`。已核专属 Python `run-one` 进程数为 **0**，没有重启服务或付费重跑。

未测：`easy_implicit_research_agent_suggestion`（4条）、`easy_production_chat_long_resolved_office_noise`（14条）、`medium_real_im_05_automated_code_flow_ledger`（13条）。因此主动建议/长真人覆盖聊天/真实代码账本能力，本轮都不能下无退化结论。

## 验证边界与后续

root 冻结验收为 **617 passed / 95 skipped**，其中 61 个旧文件冻结隔离门禁通过；harness 8 项离线硬截止/熔断测试通过。这些是离线兼容性与状态约束证据，不是 LLM 准确率或端到端验收。早前 61+8 门禁未覆盖旧名录缺 actorType 的 N1 分支，后续两行兼容修复才解决；当前真语义退化仍须如实保留。

本报告不授权自动修复或重跑。若用户另行授权，最小路线是针对 delivery coverage 与必要授权/续改协作边界修复，不用规则改写已给出的 LLM 语义决策；补原失败对话的连续状态与原始提案/拒绝/实际效果离线回归，冻结新 commit 和继承总预算的新 ledger，先真实验证失败对，再明确授权后续 3 对及更广旧集。当前不推进发布/部署。

原生累计评分：`reports/NARROW_N11_DIRECT_20260915_PAIR09.json`。配套精简证据索引及逐请求表：`reports/NARROW_N11_20260915_RESULT.json`。完整原输入、无 headers 的 await 前 request、原 response、任务变化与公开行为：`evaluation_runs_narrow_n11_direct_20260915/{OFF,N1}/{case_id}/`；无密钥或生产通讯录。
