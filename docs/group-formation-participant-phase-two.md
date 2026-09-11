# 自然语言成员建群第二阶段：岗位查询与混合群

更新时间：2026-09-09。特殊场景版本 `1.2.0`，草稿版本 `participant-draft/2`。
沿用 `GM_PARTICIPANT_FORMATION_ENABLED=true`。新服务能读取第一阶段的 `/1` 草稿，旧 Agent-only API 不变。

多轮回答、闲聊后恢复、暂停／休眠和多草稿路由见[一句话建群：多轮续聊与有界语义路由](group-formation-conversation-continuation.md)。草稿长期保留不代表全群所有消息常驻额外 LLM 识别。

## 已实现

1. 通过当前宿主可见名录中的岗位信息解析“财务负责人”“供应链同事”等引用。唯一候选加入待确认名单；同岗多人展示候选，回复完整显示名或 ID 消歧。不按模型推断任意找人。
2. 支持 `Aurora项目的财务负责人` 这样的项目限定查询。必须有宿主提供的 `metadata.projects` 关系；没有项目资料时明确未找到，不自动放宽为全群／全公司。
3. 混合草稿复用原 `GroupFormationService.recommend_async` 的 LLM 理解、能力推荐与硬过滤。Agent 推荐独立于真人身份解析，先展示候选方案；用户选择后加入待确认名单，再确认创建。
4. 独立真人上限、Agent 上限、总成员上限；Agent 推荐考虑总名额余量。更新推荐清除旧选择，必须重新选。人或 Agent 超额时提示修改，不擅自删指定成员。
5. “不要Agent”清除推荐、选择和 Agent 成员，退回纯真人草稿；后续可以重新加入 Agent。
6. 确认时重新检查 Agent 目录版本、可见范围、权限、当前可用性、安全条件与预算；名录变化不沿用旧授权。人类与 Agent 的身份 ID 冲突时禁止创建。
7. Mock 群中同时注册 human / agent 成员，Agent 的执行配置来自可信 Agent 目录，不来自 LLM。该操作不自动下发业务任务。
8. 卡片分别展示真人与 Agent、岗位匹配依据、推荐理由、费用和能力缺口。历史草稿折叠并标记“以最新卡片为准”，防止误认旧方案为当前结果。

## API 和新增字段

保持同一接口：

`POST /api/v1/special-scenarios/group-formation/events?fallbackToCore=false`

仍使用 `IMMessageEvent`，默认202异步受理，receipt/SSE/outbox交付方式不变。主干旧版意图识别只处理 `handled=false`；不能二次处理模块已认领的澄清。

新字段位于 `analysis.groupDraft` 和 IM outbox `payload.groupDraft`：

| 字段 | 说明 |
| --- | --- |
| `schemaVersion` | 新建／更新为 `participant-draft/2`；读取兼容 `/1` |
| `maxAgents` | 0–8，默认3；与 `maxHumans`、`maxTotalMembers` 分开 |
| `agentRequest` | 用于解释推荐的 Agent 请求上下文 |
| `agentRecommendation` | 原 `GroupRecommendationResponse`，包含方案、理由、能力缺口、费用、过滤摘要和解释轨迹；null表示未生成 |
| `selectedAgentIds` | 从已展示、已选方案取得的可信目录 ID；不混入真人 ID |
| `selectedAgentRecommendationId` | 当前选中的 Agent 方案 ID |
| `agentRecommendationError` | 无可用方案／名额不足／推荐不可用的可见提示 |
| `participants[].source` | 新增 `directory_role`、`selected_recommendation`，保留 requester/named |
| `participants[].reason` | 名录匹配依据或方案中的推荐理由 |

`agentRecommendation` 只是候选；未选择前 `participants` 不包含那些 Agent。`created` 仍需搭配 `executionMode=mock`，不能向用户呈现成真实 IM 邀请成功。

SDK调用混合推荐需使用模块的 `handle_async`（或上述事件入口）；同步 `handle` 不运行异步语义推荐，未提供候选时只会提示重新推荐，不可作为完整混合推荐入口。

2026-09-11 入口修订：开启 `GM_PARTICIPANT_FORMATION_ENABLED=true` 后，自然语言新建请求统一使用 participant 草稿，包括明确指定 Agent-only 的请求；规则命中和语义兜底都输出 `groupDraft`，不再因“Agent”“机器人”等用词切换旧卡片。“帮我建个Agent协作群 → 拉上韩舟 → 选择第1个Agent方案”延续同一草稿、群名和用途。

兼容边界：旧 Agent-only 直接 API 及关闭新版开关的行为不变；升级前已经产生的旧会话和历史消息不自动改写或迁移，原有旧会话操作仍兼容。要体验统一流程，请发起新的建群请求；历史卡片不会因刷新而变成新卡片。存在新版草稿时，已验证的新版续聊认领优先于旧会话。真人与 Agent 之间切换不修改通用意图 Prompt 或任务执行策略。

## 人员名录接入

第一实现的解析范围是宿主传入的 `members`（或来源群已存储的名单），不是全公司通讯录搜索。

2026-09-11 名录修订：优先读取宿主 `members[].aliases` 和 `metadata.personName/realName/fullName`，同时兼容“韩川-仓配”和“仓配-韩川”等可识别岗位布局。岗位不是姓名别名；同名候选必须消歧，仍受可见性与邀请权限过滤。特殊显示名请提供明确姓名/别名，不应依赖显示名切分。WebUI 保留这些别名随当前群事件发送，不会借用之前群组的名单。

续聊窗口结束后，完整、明确的成员修改（例如“拉上韩川”“把黄挺和查勇拉上”）仍可接回同群同发起人的唯一草稿；多个草稿需指定目标，未知姓名保留核对。180秒窗口只限制弱语义旁路，不删除草稿，也不让明确加人请求落入普通聊天。普通闲聊不因草稿长期存在而常驻额外 LLM 调用。

```json
{
  "id": "u-finance",
  "displayName": "何嘉-财务",
  "actorType": "human",
  "roles": ["finance"],
  "metadata": {
    "jobTitle": "财务",
    "department": "财务",
    "projects": ["Aurora"],
    "directoryVisible": true,
    "canInvite": true,
    "requiredPermissions": []
  }
}
```

岗位匹配依据：`roles`、`role`、`metadata.role/jobTitle/department`、可信显示名的岗位后缀；支持有限的中英文岗位别名（财务、供应链、门店运营、品控、品牌、销售、研发、产品、测试）。不做任意模糊职位推断。

`directoryVisible=false`、`canInvite=false` 或缺少 requiredPermissions 的人员不进入候选。以上字段必须由可信 IM 网关生成；服务间 Bearer token 不替代最终用户身份校验。终端不能自行提交人员权限和项目关系。

`RosterPeopleResolver` 可替换，但新解析器实现需提供 `candidates(context)`、`resolve(reference, context)`、`role_query(reference)` 和 `mentions_role(text)`。外部企业通讯录连接器尚未实现；不要把这些本地查询描述成已支持全公司搜索。

## 推荐与创建流程

用户请求 → 同一特殊场景认领 → 解析真人引用／Agent需求 → 名录核对真人 → 异步生成 Agent 候选 → 用户选择 Agent 方案 → 合并名单与三类上限核对 → 用户确认 → 再校验可见性、权限、目录和预算 → Mock创建 → 回填最终状态。

- 确定性姓名／岗位／计数编辑无需调用成员解释 LLM；自由表述仍使用独立结构化解释器。
- Agent 需求明确时才调用原 Agent 语义推荐服务。只说“分析数据／撰写报告”仍不能凭空引入 Agent。
- 真人引用不会传给 Agent-only 解释器当作能力需求。例如“拉财务负责人建群，加入数据分析Agent”，真人由名录解析，Agent 解释输入保留群用途与“加入数据分析Agent”，不要求模型再找一个“财务负责人Agent”。
- Agent 推荐桥接沿用 `GM_GROUP_FORMATION_TOTAL_TIMEOUT_SECONDS` 的既有预算，额外留2秒完成本地校验（默认合计17秒）；不会提前打断原服务的超时降级。超时不执行建群，保留真人名单并提示重新推荐。继承原推荐服务的解析／降级策略，查看 `agentRecommendation.brief.interpretationTrace` 区分 LLM、Mock 与降级，不能把所有推荐算作真实 LLM 成功。
- Agent 硬过滤复用原逻辑。能力缺口会展示，不把群的业务成果已完成作为创建条件；创建群不表示所有工作已有负责者，也不会自动触发任务。
- 成员解释、推荐都在数据库变更事务之前执行；CAS防止生成期间的旧结果覆盖新的草稿。
- 确认不重新调用 LLM 推荐，不自动选择第一方案。重复确认不重复创建。
- 选择当前 Agent 方案也支持“选第一个方案”“就用第一套”“第一套就行”。只有当前确有候选方案时才解析为选择，不把看方案等只读请求当确认创建。

## 演示

在3031模拟器载入Aurora测试群，以梁清发言：

1. `拉财务负责人建一个销售复盘群，加入数据分析Agent`
2. 展开卡片中的 Agent 方案，查看理由和名单。
3. `选择第1个Agent方案`
4. `Agent上限改为1`
5. 再次查看方案并发送 `选择第1个Agent方案`
6. `确认建群`

也可以在确认前发送“不要Agent”，观察退回真人名单，再说“再加入数据分析Agent”并重新选择。模拟器项目限定查询需要在名录中补充相应 `metadata.projects`；不会从预设名称猜测项目成员。

自动验证：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_group_formation_mixed_participants.py tests/test_group_formation_participants.py tests/test_group_formation_participants_core.py
.\.venv\Scripts\python.exe scripts/smoke_participant_formation.py --mixed --output reports/mixed-smoke.json
node --test tests/test_group_formation_ui_state.mjs tests/test_participant_formation_ui.mjs
```

## 仍未实现的生产部分

### 2026-09-11 连续对话修复

- 初始请求 `建一个群去／用来／用于……` 可提取用途后缀；是否追问用途由用途内容判断，不再由默认群名代替判断。纯 `另外建一个群` 仍追问用途。提取失败或其他复杂说法不保证全部支持。
- `把程雨和黄挺拉上` 支持后置动作词，并保留目录外姓名；未知姓名和多个匹配人选分别说明，不能将未知人自动丢弃。
- `推荐3个Agent入群` 表示 Agent 目标数量。若模型重复把同一数量填到推荐操作的 value，仅在同分句明确 Agent 数量且没有方案／上限／增减歧义时纠正为人数操作，随后仍执行权限、否定、证据和数量校验。不会执行邀请。
- 语义解析超时不再返回 unrelated/ignore；由建群模块给出解析不可用提示，不串行落入普通意图并口头承诺邀请。正常模型判定 unrelated 的闲聊仍放行。弱关联消息在解析器故障时也可能收到一次不可用提示，这是保守降级，不代表已识别其业务意图；无明确修改证据时不更新草稿或续期。
- 明确但失败的人选／Agent 数量要求可保存为非执行的 pendingRequirements；其他名单修改不能悄悄清除它，确认创建仍需解决或明确撤回。
- `groupDraft.routingTrace` 增加 `proposedOperations / proposedRoute / proposedAsk`，区分模型提案、最终操作和 rejectionCode。最多沿用协议 8 项操作及每项 120 字符证据，不增加模型输出预算。错误类型保留在 failureCategory。

回归文件：`tests/test_participant_procurement_run.py`。实测结果与限制见 [采购研讨运行修复验证](../reports/20260911_procurement_run_repair.md)。

仓库当前只有Mock provisioning实现，缺少可用的真实IM邀请适配器。真实IM创建／邀请、逐成员回执、部分成功与超时核实、企业通讯录连接器、现有群补邀、多副本真实执行验收仍未实现，生产环境继续禁止Mock创建。

接入真实IM前必须提供：可信身份与人员可见范围、项目关系接口、创建群与邀请成员API、幂等键语义、邀请状态查询／回调、权限及审批策略。不能只替换Mock registrar为HTTP请求就宣称支持生产执行。
