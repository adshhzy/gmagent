# 建群草稿成员编辑 v1

2026-09-16 增量：用途尚空也允许打开 Agent 候选目录。仅使用标记为 `system_manual_directory_without_purpose` 的内部中性 brief 进行权限/安全过滤，不推断用户用途、不落库假用途、不展示虚构覆盖率。自然语言后处理遵循 [GF-31](group-formation-objective-boundary-20260916.md)，手动成员命令仍走结构化 ID、版本与幂等校验。

更新日期：2026-09-11。面向真人群、Agent 群和混合群的统一 participant 草稿；不修改通用意图识别，也不恢复旧 Agent-only 卡片入口。

## 使用方式

在 `/chat-simulator` 的最新建群卡片中，以草稿发起人身份操作：

- “拟邀请成员”右侧 **添加成员** 打开独立弹窗。
- 真人/Agent 两个页签支持搜索、分页、多选。真人来自当前来源群可见且允许邀请的宿主名录，尚不是企业全量通讯录。
- 已选成员在底部显示，可取消勾选或点击选中标签的 ×；发起人不可移除。不可用 Agent 虽不会显示在可选目录中，仍可从底部已选标签移除。
- 点击“保存修改”一次提交本地增删差异；取消、关闭和搜索均不保存。
- 最新卡片每个非发起人成员右侧有“移除”；未知姓名有“移除要求”，仅撤回对应引用。
- 历史、已创建、已取消、blocked 卡片只读；非发起人不显示编辑入口。模拟器切换发言人会刷新入口权限，不自动替换为发起人。

本版“移除 Agent”仅移出本次已选名单，不代表“永远不推荐此 Agent”。推荐候选与已选名单分别展示。没有实现永久排除、企业组织树、批量跨群邀请。

## 前后端关系

```text
卡片 / 成员弹窗
  ├─ GET candidates → 当前来源群名录 + Agent 目录权限过滤
  └─ POST actions → 建群专用场景（确定性命令，无 LLM）
                    → member_editor.update_members
                    → 作用域 / 身份 / 幂等 / revision 校验
                    → 同一事务修改 participant 草稿
                    → 共享 _resolve / _questions 校验
                    → 既有 core 消息与 outbox 卡片投影
自然语言续聊 ───────→ 同一份 participant 草稿与最终确认校验
```

编辑使用 existing repository 的同群、同租户、同平台、同发起人作用域，以及 revision CAS、消息回执和 reset generation。无效身份、无权限或身份冲突导致整批拒绝，不允许部分保存。终态不可复活。

手工选择 Agent 写入 `agentSelectionMode=custom` 与 `selectedAgentIds`，清除整套方案 ID。`manualAgentBrief` 保存用于校验的约束，`customAgentSummary` 根据真实已选成员重新计算成本、能力覆盖和缺口。没有已有 LLM 推荐时，采用既有确定性 brief 提取，不声称做了 LLM 推荐或充分理解全部自然语言约束。已有推荐时复用其已解析的安全/预算约束。

自然语言改名、改人以及重新推荐不会清除自定义已选 Agent；明确选择另一个完整方案会回到 `proposal` 模式。说“不要Agent”会清空 Agent 状态。确认建群时再次查最新目录、权限、预算和完整名单，而不是直接使用前端展示的快照。

### 数量与待办

普通 Agent 数量需求（如“加两个Agent”）用于生成推荐；之后手动增删 Agent 时，`targetAgents` 跟随最新已选名单，原值保存在 `agentTargetHistory`（最近20次）中，不能再用过时推荐数量阻止建群。`agentTargetPolicy` 区分 `ordinary / strict / legacy`。明确的“必须、恰好、不多不少”等严格要求仍需满足；识别规则只分类已经通过校验的数量修改，不负责授权新操作，也不声称覆盖全部自然语言。

严格或无法还原来源的旧目标与自定义名单不一致时，卡片提供“以当前 N 个 Agent 为准”。该动作只明确修改 Agent 目标，不创建群；之后仍需确认建群。新提出的语言数量要求不能被更早的手工名单覆盖。

真人目标、总成员目标、人数硬上限、安全和预算限制均不自动放宽。例如目标真人3位时删除到2位：删除保存，状态变为 `needs_input`，提示补齐或明确调整目标，不偷偷补人。硬产品上限8个Agent不可突破。原有 `pendingRequirements` 保留，不因点击按钮而被清空；移除一个未知引用不等于撤回其他未完成要求。

旧草稿仅在同群、同租户/平台、同发起人的持久回执与完整原话能证明“普通数量要求之后手动修改了 Agent 名单”时，在用户再次确认时兼容对齐。证据不足则保留约束，不批量改库、不自动创建。唯一近期未结束草稿且已含多名成员时，“建群/建吧/创建吧”可以作为续聊确认；无草稿、多草稿、过期与否定表达不能借此直接创建。

## API

2026-09-12 增加 `withdraw_requirements` action：复用本节 actions 接口，以 requirementIds 撤回指定未执行要求，不混入成员差异，不顺带建群。卡片按钮仍使用当前 revision、稳定 operationId 与宿主可信身份。[详细协议及示例](group-formation-recovery-20260912.md#api复用现有-actions)。

统一前缀：`/api/v1/special-scenarios/group-formation/drafts/{draftId}`。

两接口均沿用 `GM_AGENT_ORCHESTRATION_TOKEN` Bearer 鉴权。`requesterId` 是可信宿主代传身份，**不是客户端自证登录**：主干 IM/BFF 必须把当前登录用户映射到该身份并限制可访问的来源群。不能将带共享 token 的接口直接暴露给任意前端用户。无 token 的开发配置只适用于本机模拟器。

### GET /candidates

必填 query：`groupKey`、`requesterId`。

可选：`kind=human|agent`（默认human）、`query`（最长100字符）、`cursor`（非负偏移量，默认0）、`limit`（1–100，默认50）。

返回 HTTP 200：

```json
{
  "draft": {"id":"pgd_example","revision":4,"status":"ready","participants":[]},
  "items": [{"kind":"human","id":"qa","displayName":"演示品控","description":"品控","selected":false,"locked":false}],
  "nextCursor": null,
  "total": 1
}
```

`draft` 为完整当前草稿，示例仅展示部分字段。目录请求不修改 revision 或续期。身份可见性、Agent租户/平台/可用性/安全策略均在服务端过滤；提交时重新验证，不把搜索结果当授权凭证。

### POST /actions

Query 同上，必填 `groupKey`、`requesterId`。请求：

```json
{
  "action":"update_members",
  "draftId":"pgd_example",
  "operationId":"member-edit-unique-uuid",
  "expectedRevision":4,
  "add":[{"kind":"human","id":"qa"},{"kind":"agent","id":"data_agent"}],
  "remove":[{"kind":"human","id":"finance"}],
  "removeReferences":["尚未找到的同事"]
}
```

示例 ID 仅示意，必须使用候选目录返回的真实 ID。`add/remove` 各至多100条，`removeReferences` 至多30条；同一身份不可重复或同时增删。

明确采用当前自定义 Agent 数量时，使用同一接口、作用域、幂等和 revision 校验：

```json
{
  "action":"align_agent_target",
  "draftId":"pgd_example",
  "operationId":"member-edit-another-unique-uuid",
  "expectedRevision":5
}
```

该命令不接受同时增删成员或撤回引用，只适用于 `agentSelectionMode=custom`。服务器根据当前已选 ID 计算数量，客户端不能自行传入目标数；其他限制与待办继续校验。

这是短时同步确定性操作，返回 HTTP 200，不经过推荐队列，也不调用小解析 LLM。返回沿用建群事件 envelope，包含：

- `analysis.groupDraft`：完整后端草稿。
- `analysis.memberEdit`：`applied`、`operationId`、`revision`。
- `emittedOutboxIds`：宿主沿既有 outbox 转发卡片。

200 + `applied=true` 表示草稿已保存，**不表示已建群或已发邀请**；草稿仍可能 `needs_input`。当前 registrar 仍只支持 Mock；本次没有实现真实 IM 邀请。

HTTP 401：token错误；403：发起人不在来源群；404：群/作用域内草稿不存在；409：旧revision、只读、无效成员、预算或其他约束拒绝；422：结构校验失败。revision冲突返回 `detail.code=draft_revision_conflict`、中文 `detail.message` 及 `detail.draft` 当前完整草稿。前置只读/不存在检查可能只有字符串 detail。

同一操作重试必须保持 `operationId` 和整个请求体不变。重复正确请求返回原结果而不再次变更；同操作号不同请求体拒绝。网络结果未知时弹窗保留同一命令，用户可以“重试保存”。有确定冲突时保留本地勾选，但禁止自动覆盖；用户必须点击“载入最新名单（丢弃本地选择）”后重新核对。普通自然语言修改和异步推荐也受同一revision约束。

## 测试与部署

新文件：

- `tests/test_participant_member_editor.py`：事务、身份、权限、并发、幂等、终态、重置、最终创建、API与outbox。
- `tests/test_participant_formation_ui.mjs`：增删差异、同ID不同类型、当前/历史/发起人入口。
- `group_formation_eval/member_editor_conversations_v1.json`：8段23轮公开合成连续回归，含正确反应与持久状态断言。
- `scripts/evaluate_participant_member_editor.py`：消费实际前轮SQLite状态的独立离线测评，不按金标重置。
- `scripts/smoke_participant_member_editor.cjs`：3034独立合成群的真实浏览器端到端验证；传入本机Playwright包路径运行，不访问用户现有群。
- `scripts/smoke_participant_agent_target_ui.cjs`：严格数量目标的真实LLM与卡片按钮联调；显式调整目标不创建群。

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_member_editor.py --output reports/member-editor.json
.\.venv\Scripts\python.exe -X utf8 scripts/check_group_formation_regressions.py --output reports/member-editor-gate.json
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/test_participant_member_editor.py -q
node --test tests/test_participant_formation_ui.mjs tests/test_group_formation_ui_state.mjs
```

部署仅更新本checkout的3034，保留原数据库。旧草稿新增字段都有默认值，无须删除会话或人工改库。页面JS缓存版本升级为 `20260911-agent-target`。成员编辑初版结果见 [初版测评报告](../reports/20260911_member_editor_validation.md)。本次数量策略专项测试在 `tests/test_participant_agent_target_policy.py`，真实LLM合成回归在 `scripts/smoke_participant_agent_target.py`。离线通过不是LLM语言准确率、生产安全或真实IM验收。
