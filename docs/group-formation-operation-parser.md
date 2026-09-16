# 一句话建群：紧凑语义操作解析器

2026-09-16 GF-32 最终 V2：基础提示词 1,794 字符、紧凑生成 schema 1,410 字符；默认输出预算仍 256 token。限定规范 target/ask 生成值，旧别名继续读取但不纠正模型错误；补充完整 query JSON、非空证据、remove/preserve/add 对照，以及真人目标不改变 Agent 策略、未满足条件不执行的示例。仅出现待办时追加 431 字符恢复指令，明确查询顺序和暂留其他待办不等于暂停；输入还包含真实草稿，字符数不等于实测 token 用量。新 `resolve_pending` 与版本/ID/执行结果绑定见[协议说明](group-formation-pending-lifecycle-gf32.md)；V1 与 V2 的真实结果均保留在[测评](../reports/20260916_gf32_evaluation.md)。typed 的 preserve_people 机械映射为 members/preserve，不再依赖隐藏 keep 标志。

2026-09-16 当前生效边界：[GF-31](group-formation-objective-boundary-20260916.md)。不再按原句动词、否定、数量关系、角色或选择词复判模型；保留客观协议/身份/状态校验。members/preserve 与 keep-only 分开，字段保持必须模型显式表达，失败文本不解析为动作。以下旧文中的授权词表、证据语义重判与恢复逻辑只作历史背景。

2026-09-14 第二轮：[提案与执行协议对齐](group-formation-proposal-execution-20260914.md)同步 legacy/typed 的 `control/defer`、`count/clear_target` 与来源上下文；原始提案仍不可改写。legacy 提示词 1,799 字符，输出预算 256 token 不变。旧文中“先别建=pause”被本轮定义取代。

2026-09-14 决策权修订（优先于本文以下历史增量）：[LLM 决策保真边界](group-formation-decision-fidelity-20260914.md)。不再由规则把 unrelated/ambiguous 改成编辑、交换替换方向、修补字段/数量、删除查询或控制后执行剩余动作。冲突整体拒绝，合法提案原样编译；新增可选 decisionAudit，不改 HTTP 端点、通用意图和默认协议。当前仍为回归未通过的开发候选，不能因同步就上线；见[本轮验证报告](../reports/20260914_decision_fidelity_validation.md)。历史文中的语义恢复例外已撤销。

更新：2026-09-12。适用于启用了 `GM_PARTICIPANT_FORMATION_ENABLED` 的统一真人／Agent／混合建群模块。它替代续聊 LLM 的全量字段补丁协议，不替换普通意图识别模块，也不替换 Agent 目录与推荐服务。

最新增量：[格式容错、替换角色与追问恢复](group-formation-format-recovery-20260912.md)，补充无损格式归一化、原始提案审计、替换新旧角色校验、暂不确认与暂停的区分。上一轮[语义执行一致性](group-formation-consistency-20260912.md)的数量契约及200轮集保留。内部操作和HTTP端点不变；剩余失败以最新验证报告为准。

2026-09-12 增量：支持经过证据顺序验证的“先修改、后查询”，当前问题的用途／同名人选回答，以及待处理要求逐项撤回。详细行为与 API 见[连续交互与逐项恢复](group-formation-recovery-20260912.md)。下文保留早期改造背景；最新测评与限制以该增量说明和关联报告为准。

本日模拟回归增量：支持“黄挺和查勇不用拉了，拉韩舟和程雨”的同句删除／添加；校验依然要求人选与动作位于同一个授权分句，不能截短证据绕过否定。输入新增每份草稿的 `quantityTargets`，只由可信近期数量操作或本人历史生成；唯一对象允许“改成3个吧”省略主体，多对象必须澄清。维持默认输出256 Token、单次3秒、零重试。路由、重置及强归属失败处理见[续聊设计](group-formation-conversation-continuation.md)。

定向诊断集：`group_formation_eval/participant_simulator_repairs.json`，使用 `scripts/evaluate_participant_operations.py --cases ...`；`--live` 才调用模型。`draftAgeSeconds` 仅为测评物化相对时间锚点，不是产品请求字段。该集是开发回归，不作为盲测验收集；完整九句状态链见 `tests/test_participant_simulator_run_regression.py`。

## 边界与处理顺序

明确且已完整解析的请求仍可走确定性快速路径；只有需要语义理解的关联消息调用小解析器。规则只匹配到“Agent”等局部词、没有理解数量或复合操作时，不能宣称解析完整。

小模型一次返回消息归属与操作列表。程序验证证据、身份范围、当前方案、数量口径和版本，再生成一次草稿更新。模型返回创建请求不等于绕过执行权限。

1. 入口按发起人、来源群、活跃窗口、可信引用筛选候选草稿。
2. 程序构建短上下文，无额外摘要 LLM。
3. 小模型返回 `participant-operations/1` 操作列表，禁止输出解释或完整草稿。
4. 只读编译器将操作转为内部编辑；任何非法或歧义操作均不执行部分修改。
5. 查询读取已有依据；编辑需要推荐时调用推荐服务；最终以草稿 CAS 与消息幂等保存。
6. 只有明确请求创建、名单完整且校验通过时，才执行当前 Mock 创建。未知成员、旧卡片、推荐刚重新生成等情况仍会阻止创建。

暂停或超过隐式续聊窗口后，普通弱关联消息不再调用该模型。明确返回草稿的自然表达仍能进入解析。原通用意图流程在特殊场景未处理时继续运行。

## 内部操作协议

此协议是模型与建群模块间的内部接口，不要求 IM 宿主生成它。模型输入中的草稿编号、人员 `p1` 等引用由程序临时分配，不能作为跨请求身份或授权。

2026-09-11：小解析器的顶层 `text` 只含当前消息，放在结构化状态之后。历史对话不再原文拼入，只保留受限的人员引用摘要；数量省略仍使用宿主提供的当前数量基数及对象，不从历史句子复制命令。编译器仍要求 `evidence` 是当前消息原文，不能把上一轮相似语句当作当前授权。

```json
{
  "route": "related",
  "draft": 1,
  "ops": [
    {"op":"count","target":"agent","mode":"max","value":4,"evidence":"Agent的数目上限改为4"}
  ],
  "ask": null
}
```

根字段：`route=related|unrelated|ambiguous`、可空的草稿编号 `draft`、最多8项的 `ops`、可空澄清原因码 `ask`。每项操作固定包含 `op/target/mode/value/evidence`；不使用的参数为真正的 JSON `null`。输出必须满足严格 Schema。

`ask` 仅允许 `draft/identity/count/count_base/evidence/proposal/mixed/too_complex/query/control`，不让模型生成长篇澄清文案。`related` 同时带 `ask` 时整批拒绝，不执行“先加一部分，再询问剩下的人”。人员政策可写值为 `requested/forbidden`；`not_requested` 是初始状态，不能把“不要改 Agent 数量”解释为重置政策。

多个草稿同时候选时，模型选出的 `draft` 编号必须与当前用户明确提及的唯一群名／真实 ID，或宿主验证过的当前版本引用一致；“就第二个吧”不能同时被猜作第二个草稿和第二套方案。

| op | 主要语义 |
| --- | --- |
| `set` | 设置用途、群名、是否需要 Agent |
| `members` | 添加、移除、成对替换、仅保留人选；未知姓名保留，不虚构身份 |
| `count` | 区分真人／Agent／总成员，区分上限、目标数量、增减量与取消偏好限制 |
| `recommend` | 首次推荐、更多方案、换一批；可选整数 `value=1..5` 是方案套数，不是每套 Agent 数量 |
| `select` | 选择当前方案，支持短编号与唯一能力指代 |
| `query` | 原因、比较、名单状态、候选信息等只读追问 |
| `control` | 新建草稿、请求创建、暂停、恢复、取消意向 |

接口及校验的权威定义在 `gmagent/group_formation/participant_operations.py`；不要在宿主中复制另一套宽松解析器。历史 typed `ParticipantEdit` 的内部兼容路径不用于解析新模型 JSON。

## 数量与推荐

- “上限4个”表示不得超过4个，不表示必须凑满4个。
- “增加到4个／恰好4个”表示目标数量4；Agent 推荐时使用对应目标约束。
- “再加2个”以明确目标或已选人数为基数；尚未选定时澄清，不能把旧上限当作当前人数。
- 模型输入的 `agentBase/humanBase/totalBase` 与编译器共用计算逻辑；已设置明确Agent目标时，即使尚未选方案也不能再标记为“基数未知”。
- 后续降低上限会清除超出新上限的旧数量目标，不制造历史偏好冲突；明确点名的人仍不能擅自删除。
- 取消 Agent 自定义上限不等于绕过产品最大8个的安全边界。
- 已验证的草稿人数约束是推荐输入的权威值，不能再被历史文本中的旧数字压回。
- 已有推荐时，仅修改数量的语义操作也复用已有需求理解，仅根据新约束重新组合候选，不重复调用大推荐模型。首次推荐、同时更改用途或能力需求时仍重新理解；当前明确的新用途会传入推荐请求，不能被历史用途覆盖。
- “更多”先增加方案数量至最多5套，再分页；“换批”推进候选页。复用当前需求与语义评估，不重新让大推荐模型解析相同目的；仍重新进行目录过滤和组合计算。可用组合不足时不承诺每次都有新方案。
- “给两套方案，每套三个 Agent”是独立的两种约束：`recommend.value=2` 与 `count.agent.exact=3`。新数量保存在推荐 brief 的 `maxRecommendations`，内部 `ParticipantEdit.maxRecommendations` 传递该值；不是新的 IM API 参数。
- 用途确实发生变化时，业务状态机使旧推荐和旧选择失效，即使解释器漏发 `refreshAgents` 也不能使用旧选择创建。重推只传当前用途及已验证的安全／费用约束，不把旧用途文本再次拼回为有效需求。
- 2026-09-11：对于明确指定 Agent 目标人数、需要多套方案的参与者草稿，推荐桥接启用内部 `preserve_alternatives`。在最优组合之外保留同人数、同等能力覆盖的真实备选：新增组合评分距最佳不超过 5 分，费用不超过最佳的 1.5 倍，仍须满足全部硬约束。不保证凑齐卡片数量，不复制同一组合；默认独立 Agent 推荐仍使用原 Pareto 筛选。此参数不是 IM API 或用户授权字段。

草稿继续使用 `participant-draft/2`，新增可选 `targetAgents/targetHumans/targetTotalMembers`，与 `maxAgents/maxHumans/maxTotalMembers` 分开。人类和总成员计数包括发起人。

## 查询、复合操作与反馈

只读查询不增加持久化草稿版本、不刷新续聊时钟，也不重推方案。解释／比较使用已有推荐依据；模型只识别查询意图，不生成长篇回答。回执中的 `operationNotice` 展示本轮结果，查询回执是只读展示快照。

`query/why` 与 `query/compare` 的 `value` 可以是本句明确提到的方案编号数组（如 `[2]`、`[1,3]`）；`status/candidates` 通常为 `null`。编译器可从同一条已验证查询证据补全遗漏编号，但不能借用旧方案或历史编号。无效编号继续拒绝；能够唯一绑定草稿时，反馈会说明当前实际可选编号，不替用户自动选择其他方案。

完整的“查看当前名单”等只读命令可直接返回，不必调用小模型；夹带加人、删人或创建的复合句不走这条快路径。状态回答展示真人／Agent／总成员三个口径的目标与上限，标明包含发起人，并列出待核对人选及未处理要求。

口语只读快路径按完整分句校验：可以组合“名单先别动”与“给我看一眼”，或核对明确人名是否在名单；只要有未覆盖的增删改、恢复、创建或未知尾句，就整句交给语义层处理。不会因为出现“看看”而丢弃后半句指令。

“选方案03，建群吧”可编译为选择和请求创建。程序先验证当前候选、全部人选及同轮修改，再决定是否创建；存在未知人选时明确反馈“已选择，尚未建群”。这次未完成的确认不会被保存为以后补全人员后自动创建的授权。

解析失败时反馈具体缺口，不把数量问题统一解释为缺少姓名。引用、假设、注入等无执行依据的拒绝，只生成临时澄清展示，不修改原草稿、版本或 TTL。

明确提出、但解析器以 `identity/count/count_base` 返回未决的成员／数量修改，保存为 `pendingRequirements` 创建阻断项。它记录原句、消息来源和缺口，不是人员身份，也不能直接成为邀请依据。选方案、看名单、恢复会话和服务重启都不能清除它；通过可信编辑逐项解决，或在只有一条未决要求时明确说“撤回刚才的修改要求”。同一原句涉及多人时，撤回其中一人不代表撤回其他人。清除阻断项后仍需本轮新的确认，不能沿用此前受阻的建群授权。

`pendingRequirements` 是 `participant-draft/2` 的向后兼容可选字段，旧草稿缺省为空；宿主可通过现有 `issues/pendingQuestions` 展示，无需改动普通意图模块。IM 异步入口与回执协议不变。

当前限制：`mixed/too_complex`、提供方异常或超时仍按“本次未应用”返回，尚未统一转换为持久未决要求。不能笼统宣称所有解析失败都获得跨轮创建保护。无法可靠拆解的未决要求保持保守阻断，可能需要整条撤回后重新描述。

“继续建群，加入某人”可以一次恢复并编辑；“暂时不建”和“取消这个群”分别对应暂停与取消。暂停后明确查询名单不会恢复草稿或延长续聊期限。2026-09-12 起，已有草稿可将“拉上何嘉，然后给我看看名单”原子编辑后再回答，内部标记 `queryAfterEdit`；查询不产生第二次 revision。顺序取自本轮原文证据，而非模型数组顺序。先查后改、查询混入创建／暂停等控制仍澄清；重新推荐后的查询仅支持状态，不能拿旧方案编号解释新推荐，不宣称所有复合语言都能一次完成。

待处理要求新增稳定 ID。多个待办可明确说“撤回第2条待处理要求，其他保留”，或通过卡片使用 `withdraw_requirements` 提交实际 `requirementIds`。这条确定性命令不增加模型操作类型、不自动执行历史要求，仍需作用域、发起人、revision 与幂等校验。旧项不批量迁移；无 ID 的旧卡片可通过明确编号续聊撤回。

## 调用预算与诊断

- `GM_PARTICIPANT_OPERATION_MAX_OUTPUT_TOKENS=256`：本模块逐调用输出上限，支持128–1024；未修改其他调用方的默认输出预算。
- `GM_PARTICIPANT_CONTINUATION_TIMEOUT_SECONDS=3`：现有小解析器等待预算，外层0.25秒余量；不自动重试。
- DeepSeek 当前适配路径关闭 thinking。其他提供方对输出／推理预算的口径须独立验证，不能直接套用本次模型实测。
- 输出截断在解析前拒绝；不会执行残缺 JSON 或截断的操作列表。预算耗尽时保留草稿并提示拆句。

`GET /api/v1/special-scenarios/gateway` 的 `participantContinuation` 增加 `inputTokens/outputTokens/usageSamples/rejectedOperations` 和失败类型诊断。缺失用量不是零消耗。计数仅覆盖当前进程，重启清零，不包含独立 Agent 推荐服务的模型用量。

回执 `analysis.groupDraft.routingTrace` 可带协议、预算、实际用量、操作摘要和拒绝原因码。不要把该诊断字段视为授权凭证，也不要为诊断默认记录完整企业通讯录或未脱敏 Prompt。

## IM 接口与验证

继续使用原接口：`POST /api/v1/special-scenarios/group-formation/events?fallbackToCore=false`。异步受理、receipt、SSE、outbox 的交付方式不变。宿主应等最终 `handled` 再决定是否送入旧普通意图模块，HTTP202不表示业务已处理。

详细接入见[多轮续聊说明](group-formation-conversation-continuation.md)与[独立 IM 集成指南](group-formation-standalone-im-integration.md)。

```powershell
# 离线编译与指标测评；不代表真实自然语言准确率
.\.venv\Scripts\python.exe scripts/evaluate_participant_operations.py --output reports/participant-ops-offline.json
# 真实小解析器；无数据库、无推荐调用、无建群邀请
.\.venv\Scripts\python.exe scripts/evaluate_participant_operations.py --live --env-file .env --timeout 3 --output reports/participant-ops-live.json
# 完整异步模拟，仅本地3031开发服务，实际建群仍为Mock
.\.venv\Scripts\python.exe scripts/smoke_participant_operations.py --live-llm --output reports/participant-ops-im.json
```

语义测评集包含公开开发用例与独立编译安全用例；最终测评需区分已见开发集、未见表达、纯模型理解、入口路由、实际落库和 Mock IM。少量样本的P95不是生产SLA。当前仍未接入真实通讯录、真实邀请执行或跨用户共同编辑。

本轮实现、真实用量、失败样例及验收缺口见[2026-09-10测评报告](../reports/20260910_participant_ops_validation.md)。
# 2026-09-11：首次加入 Agent 的零基数修复

数量计算统一由 `_base_count()` 提供给模型上下文和操作编译器。`agentBase=0` 是已知零，`agentBase=null` 才表示未知。纯真人、未请求Agent且无候选的草稿收到“加入两个Agent”，以0+2得到目标2并请求推荐，不自动选择或创建。已有目标/选择沿用其数量，待选推荐仍保持未知，不把上限或推荐套数当人数。

旧版本因零被误当未知而留下的明确数量 `count_base` 待办可重试恢复；对应数量修改验证成功后才解除该待办，其他成员/数量要求保持原有门禁。无需迁移数据库或修改通用意图识别。
