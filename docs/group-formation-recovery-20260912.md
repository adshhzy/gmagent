# 建群连续交互与逐项恢复（2026-09-12）

本轮在统一 participant 草稿上增量优化，不修改通用意图识别，不切换新旧入口，不接入真实 IM 执行。主要是修改后查询、用途/同名人选追问、待处理要求逐项撤回与测评版本指纹。

## 修改后查询

“拉上何嘉，然后给我看看名单”编译为一次编辑和一次提交后的只读投影。先校验本轮所有编辑，原子写入一个新 revision，再根据已写入状态回答；查询不额外续期或产生第二次修改，不会创建群。

内部 `ParticipantEdit.queryAfterEdit=true` 配合 `queryKind` 使用；这不是公开的任意草稿写入接口。LLM 仍返回既有 `members/set/count/.../query` 小操作，不直接决定数据库动作。

执行顺序来自原文证据位置，不是模型数组顺序。若模型把后置查询包含在编辑证据中，只允许按原文唯一、明确分句边界缩短证据，并重新执行实体、字段与数字校验。查询中出现的名字不能授权添加该人。群名值掩蔽、条件、否定、转述、跨草稿与创建授权保持原规则。

当前只允许先修改后查询；先查询后修改、多种不同查询混合、查询加创建/暂停等控制操作仍明确澄清，不重排或执行一半。重新推荐可能改变方案编号，因此更新推荐后只支持状态查询，不基于旧编号解释新方案。

## 追问与有界上下文

- 已有 `pendingQuestions` 带问题 ID、字段和 revision；模型投影保留这些信息，只投影当前 revision 的问题。
- 对当前用途追问，允许“主要是……”“就是为了……”“做……的”等完整回答。受限规范化只移除已证明的语言框架，不截断业务主题、不接受生成的用途。
- 修正“主要是”被子串“要是”误当假设的问题；真正的“要是/如果/他说”仍不可作为执行授权。
- 对当前同名人选问题，姓名加岗位或唯一岗位回答须在全部实际待消歧候选中唯一，例如“叶衡就选研发那个”。不是从全公司猜人，也不能借过期问题获得权限。
- 待办仍最多投影3条、每条100字符，并补充总条数；明确提到第4条时优先投影该项。待办长 ID 和消息来源 ID 不加入模型的待办摘要，卡片/后端保留稳定 ID。截断不代表其他要求不存在。

## 待处理要求与撤回

新产生的待处理项包含稳定 `id=pqr_...`，由草稿和原要求来源派生；部分修正名称或人选后保持该 ID。它只是非执行待办，不授予重新执行历史指令的权限。

自然语言支持：

- “撤回第2条待处理要求，其他保留”。
- “第二条待办不要了”。
- “撤回待处理要求 pqr_...”使用真实返回 ID。

多个要求时不能用“撤回刚才的要求”无差别清空；“第二个不要了”可能指 Agent 方案或其他对象，不走新增的确定性撤回入口。已有唯一待办撤回语法继续兼容。

卡片增加逐项“撤回这一项”，只允许当前草稿发起人操作。历史卡片、结束/blocked 草稿不显示按钮。名称、人选、复杂余项的原有分项恢复不变；无法完整理解的 opaque 内容仍需明确撤回后重新提交，不能自动执行历史剩余要求。本轮没有将所有异常类型都改造为可自动补全的结构化操作计划。

旧待办不批量迁移；自然语言编号撤回会在服务端为旧项派生 ID。旧历史卡片不修改，没有 ID 的旧项可使用明确编号的对话撤回。

## API：复用现有 actions

`POST /api/v1/special-scenarios/group-formation/drafts/{draftId}/actions?groupKey=...&requesterId=...`

```json
{
  "action": "withdraw_requirements",
  "draftId": "pgd_example",
  "operationId": "recovery-example-unique-001",
  "expectedRevision": 9,
  "requirementIds": ["pqr_example_use_actual_returned_id"]
}
```

`requirementIds` 非空、最多30项，不可重复，必须属于这份草稿。不能同时携带 add/remove/removeReferences；其他 action 不能携带非空 requirementIds。前后端仍使用当前作用域、稳定 operationId、CAS 和同一份持久草稿。成功走现有 `analysis.memberEdit.applied` 与 `analysis.groupDraft`，outbox 返回相同新状态。

请求重试保持相同 ID、内容和 expectedRevision；409 不自动提高版本覆盖。未知待办报 `pending_requirement_not_found`；身份解析发生变化报 `pending_directory_changed`，不顺带改变名单。显示名变化不会阻断单纯撤回，也不会因此覆盖原成员显示信息。

旧成员命令的空新增字段在序列化和指纹中省略，保持升级前的请求/回执幂等兼容。仍需可信 BFF 和对象级授权，不能相信终端自报发起人。

## 测试与验收分层

新增 `tests/test_participant_recovery_v1.py`，验证实际 SQLite 前后状态、HTTP鉴权/作用域/CAS/重放/outbox、查询证据隔离、否定与条件、旧幂等指纹和休眠恢复。前端 Node 测试校验按钮归属、历史卡片和文本转义。

新增 `group_formation_eval/conversations_recovery_20260912_v1.json`：7段29轮，属于开发回归而非独立盲测。每轮消费真实前轮状态。旧 core/boundaries、原留出挑战集和冻结回归基线只读使用，不修改金标。

评测代码指纹覆盖全部建群领域文件、场景适配、关键宿主和卡片文件；包含新 helper，不依赖容易遗漏文件的人工短名单。哈希覆盖前端不代表回放执行了浏览器或真实 IM。主严格评分不变；补充 append-only 诊断仅增加对稳定待办 ID 的独立推导校验，不扩大主评分豁免。

复跑：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/test_participant_recovery_v1.py -q
.\.venv\Scripts\python.exe -X utf8 scripts/check_group_formation_regressions.py
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_recovery_20260912_v1.json --output reports/recovery-offline.json
node --test tests/test_participant_formation_ui.mjs tests/test_group_formation_ui_state.mjs
# 下条消耗真实模型调用；合成名录、临时状态库、Mock 创建，无真实 IM 邀请。
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_recovery_20260912_v1.json --live --env-file .env --repeat 3 --output reports/recovery-live.json
```

完整结果与仍有的缺口见 [本轮验证报告](../reports/20260912_recovery_validation.md)。测试通过不代表真实 IM、PostgreSQL 多副本或全体口语表达验收通过。
