# 自然语言建群：最新版本交付与 IM 集成手册

2026-09-22 **GF40首句主题与用途表述**：[设计及兼容性](group-formation-initial-topic-gf40.md)。隐式主题首句不再仅保存群名就判定完成，而交给现有小解析；用途value允许模型完整表述，仍保留本轮evidence与客观执行校验。没有新HTTP端点、SQL迁移或通用意图改造，卡片仍是唯一创建入口。同步/forceMock调用方须注意首句可能需要语义解析而无法直接完成；开发候选的旧测试失败和真实逐轮退化见[验证报告](../reports/20260922_gf40_validation.md)，不得视为生产验收通过或服务已加载。

2026-09-20 **GF-38 卡片确认唯一创建入口**：[接口、信任边界与测评变更](group-formation-card-confirmation-gf38.md)。普通自然语言/LLM create 只提示“请在卡片上点击确认建群”，合法准备操作保存但不注册。新旧卡片均使用专用 `confirm-card` API，须同步前后端；旧直接执行/核对 API 不再可创建。宿主认证真实点击者并绑定作用域、版本、幂等操作，成功回执持久化。旧文中“回复确认建群即可执行”已失效。原始语义与执行门禁分别评分，旧冻结金标保留；见[本轮验证](../reports/20260920_gf38_validation.md)。没有部署或重启服务。

2026-09-20 **GF-37 完整控制组合与高风险决策对照**：[设计与接入增量](group-formation-decision-risks-gf37.md)。显式 resume+defer 完整执行为恢复筹备但不创建；终态拒绝返回可审计未执行响应，不改写或删减模型动作。补首次『』群名识别，增加 control/members 生成实验、发言者引用实验及四格退化归因。生成提示与 requesterRef 实验均默认关闭；专项收益不能抵消连续误创建。原始提案、编译投影和实际状态分层记录，全部成绩与欠账见[本轮验证](../reports/20260920_gf37_validation.md)，同步不等于部署。

2026-09-18 **GF-36 生命周期入口与独立生成实验**：[设计与接入增量](group-formation-lifecycle-gf36.md)。单一草稿的词法新建冲突复用一次小模型理解；保留多草稿、卡片归属/版本和容量检查，旧适配器也不得补 start 或改 start→edit。生成候选 `GM_PARTICIPANT_LIFECYCLE_GUIDANCE=gf36_candidate` 默认关闭。无 HTTP/SQL 迁移；未执行响应可附带 `participantDecisionRejection` 审计。40 例固定输入及 10 段连续集、分离对照、逐轮退化与历史欠账见[验证报告](../reports/20260918_gf36_validation.md)。不代表已部署或商用验收。

2026-09-18 **GF-35 首次建群与暂停续接提示**：[接入增量](group-formation-lifecycle-guidance-gf35.md)。仅无草稿或存在暂停草稿时增加生成前说明，区分 start/resume/query；不新增模型调用、不改变普通活跃草稿提示、基础 schema 或 HTTP/SQL，不后处理改写模型决策。仍有模型前入口问题；真实对照、逐轮退化和历史欠账见[本轮验证](../reports/20260918_gf35_validation.md)。开发候选同步不代表已部署或验收通过。

2026-09-18 **GF-34 零 Agent 完成与长字段证据**：[接入增量](group-formation-zero-and-long-fields-gf34.md)。修复零目标已按既有 forbidden/None 表示执行却被误拒；效果未落实时整批回滚并返回可审计澄清，不再直接抛该类异常。仅超过 120 字原句追加短证据生成提示，基础 prompt/schema 与 1024/3秒/零重试不变。无 HTTP/SQL 迁移，不改通用意图，不后处理修改模型提案。专项改善与旧集 16 轮退化见[本轮验证](../reports/20260918_gf34_validation.md)，仍不得视为商用通过或已部署。

2026-09-17 **GF-33 输出预算与数量待办客观完成**：[接入增量](group-formation-output-budget-gf33.md)。建群小解析默认上限改为 **1024 token**（显式旧配置仍有效），legacy / 3 秒 / 零自动重试不变；不影响通用意图。广泛提示词改写实测退化后撤回，保留待办局部说明及合法结构槽投影；既有结构化上限要求不能被目标人数写入误清，错误 complete 整批回滚；同字段异值不隐清，同槽同值完整重申保留既定执行派生契约并单独审计。HTTP/SQL 不变。回归、真实对照、退化与未测项见[本轮报告](../reports/20260917_gf33_validation.md)，仍非商用验收或已部署声明。

2026-09-16 **GF-32 待办闭环与生成协议修正**：[设计与接入增量](group-formation-pending-lifecycle-gf32.md)。不恢复后端语言裁决；完整只读提案的执行失败不再新增阻塞待办，模型可用 `resolve_pending` 显式关联本轮完整/部分重述。必须一起更新 schema、compiler、host、typed adapter；HTTP 端点与 SQL 不变。默认仍 legacy / 3 秒 / 256 输出 token / 不自动重读；仅有待办的业务修改让模型决策是否完成，查询和控制快捷入口不增加调用。候选效果、逐轮退化及未测项见[真实对照](../reports/20260916_gf32_evaluation.md)与[回归结果](../reports/20260916_gf32_validation.md)；同步不代表已部署或商用通过。

2026-09-16 **最新决策边界修订 GF-31**：[客观执行校验与协议增量](group-formation-objective-boundary-20260916.md)。撤销下文历史“原句保护/删除保护/数量或角色来源复判”的授权：只拒绝也不能成为后端第二次语义决策。新增内部 preserve/keep_max/keep_target/withdraw_pending，失败原句 opaque 保存；HTTP/SQL 与默认解析配置不变。语义错误不再靠规则掩盖，旧测试契约差异、真实退化和发布限制见[对照测评](../reports/20260916_semantic_boundary_evaluation.md)。不可视为商用验收通过。

2026-09-16 模拟运行修复（最新增量）：[成员误拒、失败待办、群名与推荐诊断](group-formation-runtime-fixes-20260916.md)。新增可选 `protocol` 拒绝及 `recommendationFailure` 诊断，内部推荐桥接失败抛出脱敏类型化异常；数量已保存但推荐失败要分别展示，重试推荐不重复增加人数。不改 HTTP/SQL/默认解析协议，不覆盖历史会话，不改写 LLM 决策。历史 P0 与冻结门禁欠账未因此消除；详见[本轮验证](../reports/20260916_runtime_fixes_validation.md)。

2026-09-16 成员安全增量（本轮优先入口）：[被拒成员要求保留与实际创建名单审计](group-formation-rejected-membership-20260916.md)。修复“带上某人”以及“某人这次先不带”解析失败后要求丢失、继续按错误旧名单创建的问题；失败仅保留非执行待办，不改写 LLM 决策。HTTP、数据库、卡片和默认协议不变，宿主不能把待办当邀请命令。**仍有“换回成员”重读超时后按错名单创建的P0，不能上线。** 默认路径实测有退化；结果、逐轮差异及已知欠账见[最终验证报告](../reports/20260916_member_pending_validation.md)，同步开发候选不代表运行服务已加载。

2026-09-14 三轮迭代增量（优先于以下历史说明）：[决策保真、原生身份回答、总时限与准备错误](group-formation-three-rounds-20260914.md)。增加内部 answer_identity；不再用后处理修正错误身份操作；两次解析共享时限；准备失败提供稳定 Python 错误契约。默认协议、HTTP/卡片入口不变。测试契约修订与真实效果分开列入[三轮验证](../reports/20260914_three_rounds_validation.md)。

2026-09-14 第二轮增量：[提案与执行协议对齐](group-formation-proposal-execution-20260914.md)。新草稿的默认推荐大小不再充当用户硬上限；新增 `maxAgentsSource` 和内部 `defer/clear_target` 操作，需同步后端与卡片显示。没有新 HTTP 入口或 SQL 迁移，不改通用意图识别，不覆盖旧草稿来源。当前候选结果见[验证报告](../reports/20260914_proposal_execution_v2_validation.md)。

2026-09-14 决策权修订（优先于本文以下历史增量）：[LLM 决策保真边界](group-formation-decision-fidelity-20260914.md)。不再由规则把 unrelated/ambiguous 改成编辑、交换替换方向、修补字段/数量、删除查询或控制后执行剩余动作。冲突整体拒绝，合法提案原样编译；新增可选 decisionAudit，不改 HTTP 端点、通用意图和默认协议。当前仍为回归未通过的开发候选，不能因同步就上线；见[本轮验证报告](../reports/20260914_decision_fidelity_validation.md)。历史文中的语义恢复例外已撤销。

2026-09-14追问绑定增量：[当前身份答案与暂停理由](group-formation-followup-bindings-20260914.md)。完整口语答案与当前追问、当前名录联合校验，区分同名选择和真实替换，并在保存事务复验；仅独立合法暂停的核对理由按非执行信息处理。API、卡片、通用意图模块、模型和默认解析协议不变；依旧必须传正确群上下文与最新revision，不能把旧回答自动重试到新草稿。

2026-09-13字段保护增量：[字段级保护与冲突恢复](group-formation-field-constraints-20260913.md)。后端独立识别本轮明确的不变字段，并在编译和实际保存事务校验；冲突保留非执行待办，防止下一句确认跳过失败要求。公开API和通用意图模块不变；宿主须保留未知reason的待办并按最新revision渲染卡片。无保护字段时沿用原提示词，仅有关联约束时追加局部说明；默认协议仍legacy。

更新：2026-09-14。读者：主干 IM 后端、客户端、架构和测试同事。

当前交付状态：本轮为开发候选，最终真实LLM回放未整体提升，存在逐轮退化及“选择已有方案被重新推荐”等发布阻断项；候选升级和商用门禁均未通过。详见[最终v3验证报告](../reports/20260914_followup_semantics_validation.md)。不要因代码已同步就切换默认协议或视为运行服务已加载。

本轮实验增量：[商用质量候选方案](group-formation-commercial-candidate-20260913.md)。新增类型化操作协议和最多一次校验失败重读，默认仍为legacy；创建独立校验原句指定方案，防止模型漏报选择后误用旧方案。接口/数据库不变，不修改通用意图。候选质量、费用和尾时延见[本轮报告](../reports/20260913_typed_protocol_validation.md)，未通过门禁不能切换默认或称为商用。

最新增量：[续聊矛盾复核、格式修复与数量追问](group-formation-semantic-guard-20260913.md)：已请求Agent的唯一近期草稿可对空unrelated数量请求进行本句证据复核；新增选择/替换的无损形状修复及未知基数追问。无接口/数据库迁移，不增加LLM调用；测评与发布限制见[本轮验证](../reports/20260913_semantic_guard_validation.md)。上轮[配置请求与名单保护一致性](group-formation-assignment-policy-20260912.md)保持。

本文件是当前集成入口，优先于各阶段历史说明。特殊场景标识为 `collaboration.group_formation`，启用统一成员草稿时描述版本为 `1.3.0`，业务草稿为 `participant-draft/2`，内部紧凑语义协议为 `participant-operations/1`。这些版本是不同层次，不能混用。

配套文件：[当前 API 参考](group-formation-api-current.md)、[成员编辑与数量策略](group-formation-member-editor.md)、[防回归约束](group-formation-regression-contracts.md)、[发布范围与验证](group-formation-release-20260911.md)。

当前交付增量：[语义执行一致性迭代](group-formation-consistency-20260912.md)，纳入 `codex/group-formation-integration-20260911` 分支，详见[同步范围及验证](group-formation-sync-20260912.md)。该增量复用现有接口，补充数量关系、口语编译及当前问题恢复；仍为语义验收未通过的开发候选，尚未加载到运行服务。请使用分支最新提交，历史提交 `55f7fe63` 及更早版本不包含此增量。

后续迭代：[格式容错、替换角色与追问恢复](group-formation-format-recovery-20260912.md)。不改变主干接入方式；内部格式归一化后仍执行完整原文、身份、状态与CAS检查。测试结果及本轮GitHub交付状态以[验证记录](../reports/20260912_format_recovery_validation.md)为准，不能把同步代码当作服务已加载或生产验收通过。

## 1. 交付结论与上线边界

一句话建群是“为一个沟通目的组织成员、核对名单并确认创建”，不是必然推荐 Agent。支持纯真人、纯 Agent（仍含真人发起人）和混合群；所有新的自然语言请求共享同一草稿与卡片。

推荐主干先通过 HTTP 接入本服务，保留原有意图识别：把入站事件发给独立建群入口，只有最终结果明确 `handled=false` 才进入主干自己的旧流程。无需升级主干意图模型、Prompt、TaskDelta、Reducer 或任务执行策略。

**当前可交付的是需求理解、多轮草稿、人员核对、Agent 推荐、卡片编辑和本地 Mock 创建。统一 participant 创建器没有真实 IM 建群/邀请执行器。** 生产环境会阻断 Mock 创建。切换一个配置或替换 registrar 为网络请求，不能视为完成生产对接；真实执行还需要第10节的适配与验收。旧 Agent-only provisioning 的审批/任务系统不能直接当成新成员草稿的执行接口。

代码仓库保留参考宿主和旧 API。HTTP 独立意味着“不调用主干意图识别”，不是所有 Python 文件都已拆成可单独发布的无宿主依赖 SDK。不要直接覆盖主干整份 `core_service.py` 或合并意图引擎来接入。

## 2. 功能清单和关键产品契约

| 能力 | 当前行为与约束 |
| --- | --- |
| 用途、名称 | 独立字段；默认名字不代表缺用途，单字段修改不覆盖另一字段 |
| 群名来源与起名 | nameSource 区分旧来源/默认/用户指定/系统建议；新群名1–40字符，显式超长值整体拒绝、不截断；普通起名先本地复用用途 |
| 真人成员 | 使用宿主可见名录；姓名、明确别名、有限岗位/项目关系解析；同名消歧，未知引用保留 |
| Agent 推荐 | 用户明确请求才推荐；LLM 理解用途与能力，可信目录硬过滤、组合评分和选择；不会凭空生成身份 |
| 多轮交互 | 修改名单、人数、用途、名称；问为什么、查名单、更多方案；闲聊不删除草稿 |
| 卡片编辑 | 搜索真人/Agent、多选、取消、保存批量差异、逐项移除；与自然语言操作同一份持久状态 |
| 自定义 Agent | `agentSelectionMode=custom`，不要求名单等于某套推荐；保留真实已选ID并重新计算成本/能力缺口 |
| 数量 | 真人、Agent、总成员分别有目标和上限；方案套数是另一维度；真人数含发起人 |
| 普通 Agent 目标 | “加两个Agent”后手动删到1个，目标跟随最新手动名单，并保留原数量历史 |
| 严格 Agent 目标 | “必须恰好两个Agent”仍需满足，或显式点击“以当前 N 个 Agent 为准”；该按钮不创建群 |
| 创建确认 | 只根据已授权当前操作确认；`ready`不等于已建群；最终再次检查身份、目录、权限、数量和预算 |

不能把任务目的“分析销售数据、撰写报告”自行转换为必须加入 Agent。推荐候选不等于已选成员，已选成员不等于已邀请。删除不会自动放宽硬上限、安全、预算、真人/总人数目标，也不等于永久排除该 Agent 的未来推荐。

本版不提供企业全量通讯录连接器、现有群补邀、外部联系人邀请、跨发起人共同编辑/代确认或真实 IM 部分成功回调。

### 2.1 群名是一项独立字段，不是藏在字符串里的指令

`nameSource` 枚举：`legacy` 为旧记录来源未知，`default` 为未命名占位，`explicit` 为用户指定，`suggested` 为系统建议。旧草稿缺字段按 legacy 保守读取，不因改用途自动覆盖旧名字；明确命名“新建协作群”仍记 explicit，不能按相同文案当成默认值。系统建议也必须如实标来源，不伪称用户指定。新显示名写入限制1–40字符；用户超长名称整体拒绝，不悄悄取前40字。

`群名叫「Agent移除演示同事」` 不能顺带请求Agent或删人；`群名改为确认建群` 不确认创建。提出的新群名也不充当已有草稿的地址，例如同时有两份草稿时，“群名改为产品评审群”不能自动挑中当前那份“产品评审群”。路由仍接受名字值之外的真实草稿地址或可信卡片引用。群名掩蔽保护不能抹去真正的否定、转述和条件限制。

请求起名与指定名字不同。普通“帮我起个群名”先根据当前 purpose 本地生成建议，不多发一次LLM；复杂表达可由已有小解析调用输出 `set/name/mode=suggest` 的≤40字符建议并记 suggested。仅当本轮明确授权起名且没有指定具体名字，允许该建议不逐字来自原文；这不是对用途、成员、数量、确认或其他操作的全局证据豁免。

## 3. 模块结构与职责

```text
宿主可信消息/BFF
  → 独立 events API → durable inbox/worker
  → GroupFormationScenarioModule（归属与版本仲裁）
      ├─ continuation：作用域、引用、多草稿、近期窗口
      ├─ participants：确定性解析、草稿状态、最终校验
      ├─ participant_operations：单次LLM操作提案 → 本轮证据校验/编译
      ├─ RosterPeopleResolver：可信人类身份解析
      ├─ participant_agents → GroupFormationService → LLM Brief + 目录/组合推荐
      └─ member_editor + agent_target_policy：确定性卡片命令与数量优先级
  → participant_repository：CAS、幂等回执、独立草稿、重置代次
  → core适配：消息投影 / outbox / Mock群注册
  → 宿主投递文字与卡片；真正未命中才交主干旧意图流程
```

| 文件/目录 | 集成关注点 |
| --- | --- |
| `gmagent/group_formation/participants.py` | `ParticipantDraft/ParticipantEdit/ParticipantFormationService`，字段与业务校验，不把人当作Agent |
| `continuation.py` | 强关联、弱候选、歧义/过期路由；服务端可信引用绑定 |
| `participant_operations.py` | 紧凑Prompt/Schema、上下文摘要、操作编译；模型输出不是权限 |
| `participant_names.py` | 完整名称值提取/掩蔽、1–40字符校验、字段证据绑定与有界本地起名；不把名字内部词语执行成动作 |
| `participant_pending.py` | 未执行要求与澄清，不因其他成功修改而丢失 |
| `participant_repository.py` | 作用域查询、历史草稿、事务、receipt、revision、generation |
| `participant_agents.py` | 把人类草稿中的Agent需要转成推荐参数；确认时目录复核 |
| `agent_target_policy.py` | 普通/严格/旧来源数量策略、历史记录、旧草稿证据兼容 |
| `member_editor.py` | 候选查询、原子成员差异和显式目标调整；不调用LLM |
| `service.py / llm_interpreter.py` | Agent用途/能力理解与反馈服务，保留旧session API |
| `directory.py / recommender.py / retrieval.py` | 可信目录、过滤、召回、组合、评分与推荐解释 |
| `scenarios/group_formation_module.py` | 特殊场景统一认领、异步应用与投影 |
| `api.py / core_service.py / async_processing.py` | HTTP参考宿主、inbox、receipt、outbox、模块装配 |
| `web/chat-simulator.*` | 当前卡片、成员弹窗、异步回填、刷新恢复、版本/发言人保护 |

## 4. 不依赖新版意图识别的消息接入

### 4.1 推荐 HTTP 旁路服务

独立入口：`POST /api/v1/special-scenarios/group-formation/events?fallbackToCore=false`。

宿主流程伪代码如下（不是可直接复制的网络 SDK）：

```text
接收 IM 消息
  校验登录人/租户/群权限，构造可信事件与当前名录
  用稳定 eventId/messageId 请求建群事件接口
  若返回202：即时展示“已受理”，等待receipt终态，不同时调用旧意图
  若返回200：按直接结果处理
  receipt completed → 取 result
    discarded=true             → 终止，不能回落，不显示成功
    handled=true               → 由outbox交付结果，主干不二次处理
    handled=false              → 将同一原始消息交主干旧意图一次
  failed/超时/断线/缺少result    → 查询或安全重试，不把异常猜成未命中
```

不能只在第一句含“建群”时调用，否则“第二个”“加上程雨”“人数改为3”等后续回复可能丢失。让同来源消息先过轻量网关；模型调用由模块内有界规则决定。其他强特殊场景先按宿主仲裁处理，不能让建群弱候选抢占它们。

`fallbackToCore=true` 仅供仓库内模拟器使用，会让未命中进入此仓库的通用引擎；接主干时保持false，否则可能产生两套普通回复。接口未命中仍可能建立/刷新参考宿主来源群记录，不承诺全系统零存储写入；关键是没有建群草稿修改、邀请或任务执行。

### 4.2 身份与来源群

固定 `tenantId + platform + conversation.id` 标识来源群，固定 `sender.id` 标识发起人；后续消息用新的消息ID。`groupKey` 是服务端派生群键，不能等同IM的conversation.id；`draftId`是草稿，创建后回传的 `groupKey` 是目标群，不要拿目标群替换续聊来源范围。

每次发送当前群可信 `members`。切群必须同时切conversation和名录；显示名不是权限依据，不能借前一个群名单找人。对话threadId目前不单独组成草稿隔离键；如果宿主要线程隔离，必须映射成独立conversation.id并保持一致。

推荐名录字段：`id/displayName/actorType/aliases/roles`，以及 `metadata.personName/jobTitle/department/projects/directoryVisible/canInvite/requiredPermissions`。这些字段由BFF/通讯录服务提供，不能信任终端自报。“成员”候选当前只限来源群可见名录；接全公司目录需实现可信resolver并补权限测试。

### 4.3 进程内接入（高级选项）

可构造 `ParticipantFormationService(store, resolver=..., registrar=..., agent_resolver=..., source_text_lookup=...)`，注入 `GroupFormationScenarioModule(..., participant_service=...)`，通过 `handle_async`/网关异步接口使用。推荐依赖 `ParticipantAgentResolver(GroupFormationService(...))`。

此方案要求主干实现可信 `ScenarioDispatchContext`、匹配存储连接协议、每来源消息排序、幂等、版本、重置栅栏与统一下行投影。同步 `handle` 不能替代包含异步语义和推荐的完整流程。不可仅复制 `participants.py`，也不能从客户端直接调用内部 `apply` 跳过编译和授权。旧草稿数量兼容还需要同作用域、同作者、完整原消息的 `source_text_lookup`；没有证据时保留旧要求而非猜测放宽。

## 5. 多轮、插话和多草稿

草稿持久存在，与是否允许弱语义续聊是两个状态。业务 `status` 与 `dialogueState` 分离。

- 强关联：可信卡片引用、明确草稿/群名、明确的名单编辑或恢复，可定位后处理；旧卡片要检查对应revision。
- 唯一近期草稿的自由表达：一次紧凑LLM同时判断归属和提议操作，不再串行调用路由模型和同内容编辑模型。
- 普通闲聊：未命中则放行，不删除草稿、不增加草稿revision、不续期。
- 暂停/超过默认180秒：停止因为这份草稿触发弱语义旁路；明确恢复/成员修改仍可按规则接回。窗口不是草稿TTL。
- 多草稿：同群不同发起人隔离；同一发起人可明确“另外建一个”，默认最多2份活跃草稿（不是全群总上限）。休眠草稿保留。歧义需指定草稿，不按最新一份擅自创建。
- “建群/建吧/创建吧”：只在唯一近期、非结束/blocked且已有多名成员的草稿中作为快捷确认；过期、多草稿或否定表达不能借此创建。需要稳妥恢复时使用“继续建群”或可信引用，之后再确认。

前端按服务器时间字段展示暂停/休眠提醒。当前没有独立定时任务在到点时自动往真实群发一条“会话过期”通知；不能把本地卡片提示当成已实现服务端定时投递。

## 6. LLM、推荐与性能

确定性按钮不需要LLM；清楚的姓名、方案序号、只读查询等能走快路径。复杂复合表达、数量指代与追问进入紧凑操作解析。模型看到的是有限草稿摘要、当前问题和本轮文本，不是无限群历史或全量通讯录。

模型输出只能是操作建议，编译器检查本轮证据、身份来源、数值口径、指代、否定/条件/转述和确认权限。失败保留未执行要求并澄清；强归属失败不能丢给普通LLM口头承诺邀请成功。

Agent推荐不是纯LLM自由编队：LLM提取用途、交付物和能力；确定性部分按可信目录可见性/可用性/权限/安全/预算过滤，组成候选并评分。用户选择才进入名单。目录、权限和预算还要在最终确认时复核。方案数可能少于请求数，前端必须使用实际返回的方案ID/序号，不假设永远有3套。

只改数量或翻页时可以复用已解释的Brief重新计算组合；改用途/能力等语义变更需相应重算。自定义已选名单不会因普通推荐更新被静默删除，明确选择另一整套方案才切回 `proposal`。

| 配置 | 默认/边界 |
| --- | --- |
| `GM_PARTICIPANT_FORMATION_ENABLED` | false；本版必须true |
| `GM_PARTICIPANT_CONTINUATION_WINDOW_SECONDS` | 180，范围0–1800；0关闭弱语义续聊 |
| `GM_PARTICIPANT_CONTINUATION_TIMEOUT_SECONDS` | 3，范围1–8；外层另留0.25秒 |
| `GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS` | 256，范围128–1024；小解析单次，无自动重试 |
| `GM_PARTICIPANT_MAX_ACTIVE_DRAFTS` | 2，范围1–5；同发起人/来源范围 |
| `GM_GROUP_FORMATION_LLM_ENABLED` | Agent Brief LLM开关，默认true；不是所有小解析的全局开关 |
| `GM_GROUP_FORMATION_LLM_MODEL` | participant小操作解析模型；未指定用代码常量`DEFAULT_GM_MODEL`（当前`deepseek:deepseek-v4-flash`），不读取`GM_AGENT_MODEL` |
| `GM_GROUP_FORMATION_MODEL` | Agent推荐解释模型；空值沿用`GM_AGENT_MODEL`，与上一项不同 |
| `GM_GROUP_FORMATION_LLM_PROTOCOL` | Agent Brief解释协议，默认v1；实验v2历史质量门禁未通过，不建议生产自动切换 |
| `GM_GROUP_FORMATION_TIMEOUT_SECONDS` | 单次推荐解释配置上限30秒，范围1–120；实际受剩余总预算限制，默认总预算15秒 |
| `GM_GROUP_FORMATION_TOTAL_TIMEOUT_SECONDS` | 推荐解释总预算15秒，范围0.05–120 |
| `GM_AGENT_ASYNC_PROCESSING_ENABLED` | 参考server默认true；实际异步还需worker |
| `GM_AGENT_EMBEDDED_WORKERS` | 参考server默认4；演示启动器强制2 |

256仅是“小操作解析”的输出上限，不是整条建群链路的总输出上限；初次Agent推荐还可能调用另一模型请求。202即时受理也不表示推荐已完成。分别观测acceptance、排队、小解析、推荐、outbox提交、宿主投递和卡片展示耗时；token缺失为未知，不是0。单次成功冒烟不是P95承诺。

## 7. 前后端一致性与错误恢复

2026-09-12 连续交互增量：支持先修改再查询，以及绑定当前问题的用途/同名人选回答；卡片可通过 `withdraw_requirements` 逐项撤回待处理要求。见 [连续交互与逐项恢复](group-formation-recovery-20260912.md)，包括顺序限制、API、旧回执兼容和未完成边界。无需接入新版通用意图识别。

后端是唯一真相源。消费 `analysis.groupDraft` 或 `outbox.payload.groupDraft`；客户端保存 `(originGroupKey, requesterId, draftId, revision)`。历史卡片只读，同草稿旧版本返回不能回滚最新卡片；只读回复有时revision不变，消息/回执变化仍要渲染。

弹窗勾选只是本地状态，保存时发送增删差异。取消/搜索不写库；服务器按事务整批成功或拒绝。`operationId`稳定、`expectedRevision`必填，网络结果未知时原命令原ID重试。确定的409不能自动换新revision覆盖；提示用户载入最新名单后重新核对。不同命令必须用新operationId，即使前一次被拒绝。

普通 Agent目标随后续手动Agent编辑更新，最多保留20次目标历史。已明确严格目标或来源无法确认的旧目标，使用 `align_agent_target` 由服务器计算当前数量；客户端不能提交任意新目标或顺带改成员。按钮成功仅代表修改草稿，仍需确认创建。

前后端完整保留 `nameSource` 与名称待办。超长名称使复合修改整批不执行；`pendingRequirements[].reason=name` 下的 `namePending`、`references`、`opaque` 分别代表未修正名字、未处理人选和未完整解释的余项。补有效名字只解决名字部分，不能自动拉原人选、抹去复杂余项或放行创建。复杂余项需明确撤回后重新提出；多条待办必须明确目标，不凭“确认建群”清空。详见 [API名称待办契约](group-formation-api-current.md#63-名称失败与复合待办)。

SSE断线后查询receipt，不重新发新业务消息；刷新用待处理receipt列表和已有outbox恢复。选择receipt轮询还是SSE作为状态源均可；下行是至少一次投递，宿主按outboxId幂等处理，避免重复展示/执行，不承诺外部平台exactly-once。投递worker需claim/lease/ack/fail，并保存外部消息ID；平台支持幂等键时使用outboxId。不能靠展示一个202“成功”占位消息结束流程。

## 8. 持久化、升级和并发

participant持久表：

- `participant_draft_scope`：作用域最新指针，兼容旧版。
- `participant_draft_sessions`：每份独立草稿及变更顺序。
- `participant_draft_receipt`：作用域级不可变消息结果，跨草稿重放也返回原响应。
- `participant_draft_generation`：来源群重置代次，阻止过时后台结果复活。

仓库使用宿主 `_connection()`、`shared_across_replicas` 和相关reset/generation方法，不是任意字典即可替换。SQLite立即事务、PostgreSQL事务锁保护CAS；回调不得执行网络操作。推荐LLM在运行时群锁外等待，写入时核验版本；inbox对来源群顺序处理，场景事件不进入普通意图微批。

新增字段有默认值；旧`/1`读取兼容，旧scope草稿在后续成功修改中归档。升级前备份数据库并在副本演练；不能通过删除旧会话解决兼容问题。已有旧Agent session和历史卡片不批量迁移为participant；新请求统一入口，旧直接API兼容保留。

名称来源是兼容新增字段，不批量迁移旧群名。旧 nameSource 缺失按 legacy 处理，只在之后明确命名/起名等有效修改时记录新来源；不得因更新服务或修改用途自动重命名已有草稿。卡片、成员编辑、消息回执和数据库序列化需保留来源，不能在BFF重建字段时丢弃。

重置只清来源草稿/回执并递增代次，不删除已经创建的目标群。`handled=true, discarded=true, reason=participant_group_reset`必须终止。HTTP参考宿主已封装代次；进程内宿主必须在解析前捕获可信generation并在提交/发布时检查。多副本重置还需宿主协调准入，聊天重置与草稿清理不是跨模块单一事务；真实PostgreSQL多副本联调未作为本次验收结论。

## 9. 本地联调和部署步骤

从交付分支检出，进入仓库根目录，Python建议3.12（声明兼容>=3.11），Node用于可选前端测试。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install pytest
# 在本机 .env 配置所选Provider凭据，不提交该文件
.\.venv\Scripts\python.exe -X utf8 scripts/run_participant_demo.py --port 3034 --profile integration-demo
```

启动器固定loopback、development、独立SQLite、真实LLM、Mock群执行、关闭外部编排。数据库位于 `data/participant-demos/integration-demo-3034/gmagent.db`。端口已占用应另选空闲端口，不结束其他人的服务。该启动器会清空本进程服务间token并强制Mock，所以**只能本机演示，不可用作共享/生产启动器**。

共享测试环境使用 `server:app` 的标准部署，自行配置服务令牌、非敏感独立数据库、worker、反向代理和下述边界；不要暴露整个模拟器和管理路由给普通终端。`GM_GROUP_PROVISIONING_MODE=mock`仅用于非生产联调，生产配置不会因此支持真人邀请。

接入时依次做：来源群/人员映射 → events/receipt → 未命中回落 → outbox投递/引用ID映射 → 卡片版本更新 → candidates/actions → 异常/重置/多草稿验收 → 真实IM执行专项。

最小联调对话（所有人名必须出现在合成名录）：

1. “拉程雨建一个产品发布会规划群。” → 2名真人，0 Agent，待确认。
2. “加两个Agent。” → 展示合法候选，不自动邀请。
3. “选第1个方案。” → 已选名单与方案一致。
4. 点击删除一个Agent → 普通目标变1，硬上限不变。
5. 闲聊后“查看名单”，再“确认建群” → 同草稿，重新校验，Mock创建。
6. 新草稿要求“必须恰好两个Agent”，删1 → 提示缺口；点击“以当前1个Agent为准”只改目标，再确认。

## 10. 安全和真实 IM 执行扩展

服务间 `GM_AGENT_ORCHESTRATION_TOKEN` 只认证宿主调用方，不证明终端用户身份。BFF绑定sender、requesterId、tenant、群可见性、members、权限及可信metadata；丢弃终端伪造的 `participantMemberEditor`、`participantReply`、重置代次、可信附件摘要等控制信息。确需附件摘要时由可信内容处理链生成，不把附件文本当指令来源。

部分通用receipt/outbox/管理路由没有逐个绑定建群Bearer依赖；因此必须由网络隔离/反向代理/BFF统一鉴权和对象级授权，不能仅配置一个token后公开整套API。日志默认按敏感输入处理，限制LLM全量IO日志，禁止提交密钥、生产通讯录和真实会话库。

真实IM适配最低要求：

1. 明确建立群和邀请每名成员的授权检查，发起人角色与成员角色不自动继承来源群权限。
2. 冻结已确认revision与成员名单，生成执行计划和平台幂等键；建立租约/版本栅栏。
3. 将外部调用移出草稿数据库事务，用持久任务执行并记录结果，不能在当前Mock registrar回调中直接联网。
4. 覆盖创建成功但回复丢失、部分邀请成功、需成员接受、拒绝、超时未知、重放核实；未知不能当失败直接再建。
5. 按平台需求引入风险审批，而不是所有建群一律审批；前端区分“用户确认名单”“管理员审批”“平台待接受”。
6. 回调更新每人邀请状态与真实externalGroupId，补偿只作用于本执行创建的资源，并经授权。

## 11. 验收与防退化

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/check_group_formation_regressions.py --output reports/integration-gate.json
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_member_editor.py --output reports/integration-editor.json
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/test_participant_member_editor.py tests/test_participant_agent_target_policy.py tests/test_group_formation_participants_core.py -q
node --test tests/test_participant_formation_ui.mjs tests/test_group_formation_ui_state.mjs
```

冻结门禁 `noRegressions=true` 不代表 `allSuitesPassed=true`；当前原有3轮已知失败仍披露，2个评估器不支持的场景另列跳过。离线用例不是LLM准确率。模型接入后需用授权合成名录跑真实LLM冒烟，固定模型/配置、记录tokens与分段时延；禁止拿生产通讯录直接做外传测试。

验收至少覆盖：改名/用途互不污染；未知/同名人员；真人→混合→纯真人；普通/严格Agent目标；降低硬上限；闲聊/过期/恢复；两份草稿；同群不同人；切群；旧卡片；重放/CAS；模型超时；后台完成前重置；投递失败重试；Mock与真实状态区别。所有连续测试消费真实前轮持久状态，不按金标重建状态。详细发布测试结果以交付分支的发布说明为准。

2026-09-12名称专项还须覆盖：用户明确命名与默认文案相同；旧legacy名字保留；名称含Agent/删除/确认/数量词；新名与另一草稿同名；40与41字符边界；超长名称＋人选＋复杂余项的逐项恢复；显式起名授权与未授权生成值。完整带引号命名可走确定性解析，旧内部“必须LLM”的路径断言由正确字段/来源/无副作用断言替代；业务安全要求和冻结数据不变，见 [GF-13](group-formation-regression-contracts.md#gf-13-群名值来源与失败保留2026-09-12)。专项结果以对应测评报告为准。
