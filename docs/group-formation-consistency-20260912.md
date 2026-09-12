# 建群语义执行一致性迭代（2026-09-12）

本轮只改统一建群领域、测试和文档，不修改通用意图识别、HTTP 请求协议、宿主鉴权或真实 IM 执行适配器。本增量纳入 `codex/group-formation-integration-20260911` 交付分支，状态为语义验收未通过的开发候选，详见[同步记录](group-formation-sync-20260912.md)。未重启模拟器；源码测试通过不等于运行中的服务已加载。

## 1. 本轮处理的问题

| 输入及前置状态 | 正确行为 | 约束 |
| --- | --- | --- |
| 拉两个合适的Agent | 设置目标2，按现有流程推荐 | 不把2当成方案套数；不要求用户先点名Agent |
| 每套两个Agent，来三套方案 | 目标2、方案套数3分别设置 | 模型返回错类型时仍校验，不机械互换任意数字 |
| 真人最多四位，总成员最多六位 | 真人上限4、总成员上限6 | 两者包含发起人，不能由快捷入口后句覆盖前句 |
| Agent上限还是五个，实际数量减一名 | 保留上限5，按真实数量基数减1 | 前句只能提供已验证的对象，不提供本轮操作数字 |
| 黄挺不用拉了，换成何嘉 | 成对替换 | 否定作用域不跨分句误伤“换成”；整批原子 |
| 查勇先留着，黄挺这轮不用进来了 | 仅移除黄挺 | “留着”不等于“只留下查勇” |
| 群就叫发布对齐小组 | 写入显式群名 | 用途、人数和名单不受影响 |
| 现在目标几名、最多几名，给我说清楚就行 | 查询真实目标和上限 | 不保存待修改要求，不续期，不重推 |

这里是已覆盖的语义类别及代表句，不是允许用户只能照抄的命令菜单。完整、可证明的表达走快捷路径；其他关联消息继续交给小解析器。模型、编译器、真实连续状态机分层测评。

## 2. 内部职责

- `participant_quantities.py`：共享数量关系（上限/目标/增量）、当前数量问题、严格的数量澄清槽和回答桥接。此 helper 不写数据库、不选身份、不执行创建。
- `participant_operations.py`：保留 `participant-operations/1`，校验当前原文证据、数量主体和关系、人选身份与操作原子性。增加有界等价归一化，原模型提案和实际编译操作分别留痕。
- `participants.py`：快捷入口复用数量主体判断，按当前问题识别回答；仍经原编译器、CAS、幂等及持久化服务执行。
- `continuation.py`：在唯一作用域草稿、当前有效问题和近期窗口下，将完整数量回答确定性接回草稿，不再交给弱关联LLM二次猜测。无对象的裸回答不能唤醒暂停/超时会话，也不能选择多个草稿。
- `participant_pending.py`：保留未执行要求；只在明确回答对应缺口后逐项解除，设置上限不能清除目标/增量问题。
- `participant_names.py` / `participant_recovery.py`：口语显式命名及用途完整值恢复，保留名字/用途独立性及名称中的动作值隔离。

归一化只覆盖可证明等价的情形。例如当前原文“拉两个Agent”被模型标为正 `delta=2`，且原文没有“再/增加/否定/复合分句”，可以按明确配置关系归一为 `exact=2`；仍重新校验数字、对象和全部原文修饰。不会将“再拉两个”改为总共两个，不以推荐上限充当已选数量，也不自动删除非法模型操作来让其余操作勉强通过。

## 3. 数量缺口的跨轮恢复

目前是窄范围的结构化恢复，不宣称所有澄清都可自动补全：完整的“来两个Agent/给我来两个Agent/弄两个Agent”等请求，如果最终因数量关系未明确而拒绝，会保存非执行待办：

```json
{
  "id": "pqr_example",
  "reason": "count",
  "text": "来两个Agent",
  "repair": {"field": "agent_count", "missing": "relation", "value": 2}
}
```

这是服务端生成的状态，不是对外允许用户提交的操作。只有唯一一条数量待办、且存在这一结构化槽时，`pendingQuestions` 增加当前问题：

```json
{
  "id": "pgd_example:9:agent_count",
  "field": "agent_count",
  "revision": 9,
  "requirementId": "pqr_example",
  "prompt": "你需要总共2个Agent，还是再增加2个？请明确回复总数或增量；尚未修改或建群。"
}
```

用户回答“总共两个/再加两个”时，必须有当前 revision 的真实问题、匹配的待办 ID 和本轮明确数字；经原编译器验证后才修改。不凭“总共/就这个”从历史待办抄数字，不使用过期问题，不猜多条数量待办的归属。

中间改名、设置上限、卡片加人都保留这一要求，并生成新 revision 的问题。后续回答只解除对应数量待办，不清除未修正群名、未知人员或复杂余项。之前受阻的“确认建群”不会被重放；补齐后仍需新的明确创建授权。

条件、转述、否定、名称值中的动作，以及“来两个Agent，另有未解析要求”的复合句不能套用这个槽，避免遗失余项。旧记录无需迁移；不具备结构化槽的旧待办保持既有保守行为。

## 4. IM / WebUI 集成影响

继续使用 `POST /api/v1/special-scenarios/group-formation/events?fallbackToCore=false`，异步 receipt/SSE/outbox 与卡片 actions 不变；无需修改旧版通用意图识别。请求/响应、认证与生产限制以[当前 API](group-formation-api-current.md)为准。

宿主展示最新 `analysis.groupDraft.pendingQuestions` 即可看到具体追问，问题依附当前卡片版本。新 `repair` / `requirementId` 是向后兼容扩展，不是权限令牌。`expectedRevision` 冲突仍必须刷新，不能自动覆盖。

小解析器 Prompt 继续小于1800字符，输出上限256 Token、单次3秒、0自动重试。本轮没有增加第二次语义判别调用，也没有新增为每条闲聊串行调用模型的入口。Prompt 强调只输出必要操作、方案套数必须来自本句、同名人员问题不能当作Agent方案选择。实际输入 Token 包含上下文和协议，不能把 Prompt 字符数等同整次请求 Token。

## 5. 数据、测评与已知边界

新增 `conversations_consistency_20260912_v2.json`：8类轨迹，每类5种表达，每段5轮，共40段200轮。覆盖数量、独立上限、改名用途、成员替换、数量修复、否定和名称字面量、方案套数、同名消歧。使用合成人物、每场景临时 SQLite、实际前轮状态、Mock 创建。它是公开开发回归，不是独立盲测，也不是200项独立业务任务。

保留 v1 及第一次失败报告。v1 的5条方案初始轮漏写 `expected.fields.recommendationMode=first`，而作者已写的 `offlineOutput` 明确请求 `recommend/first`；v2只修正这一金标漏项，记录 `annotationCorrections`。未改业务状态金标、旧集、冻结基线或评分豁免，不能将该修正计为代码效果。

新增 `compare_participant_evaluations.py` 核对同数据集、同配置、模型、行集及稳定代码指纹，逐项输出 pass→fail、fail→pass、旧失败变化与上游污染。总分提升不能抵消旧通过项失败；单次真实模型回归候选需要进一步复跑分析，不能直接归因代码或忽略为随机性。

复跑（真实模型命令消耗调用，只使用合成测试数据）：

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/build_participant_consistency_dataset.py --check
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/test_participant_semantic_consistency.py tests/test_participant_consistency_evaluation.py -q
.\.venv\Scripts\python.exe -X utf8 scripts/check_group_formation_regressions.py
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_consistency_20260912_v2.json --output reports/consistency-offline-rerun.json
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_consistency_20260912_v2.json --live --env-file .env --concurrency 1 --output reports/consistency-live-rerun.json
```

最终分层结果、真实模型失败与未完成验收项见[验证报告](../reports/20260912_consistency_validation.md)。冻结门禁的 `noRegressions=true` 不等于 `allSuitesPassed=true`，也不代表真实 IM 或多副本环境通过验收。
