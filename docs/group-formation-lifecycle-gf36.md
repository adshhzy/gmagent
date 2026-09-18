# GF-36：生命周期入口、独立生成实验与可归因测评

日期：2026-09-18。基线 `e63990096fb326014e870a0e41a4e48b5c8737b6`。本轮只交付开发候选，不部署、不重启、不合并主干。最终结果和退化清单以[验证报告](../reports/20260918_gf36_validation.md)为准。

## 入口修正 R

既有入口会把“先给我看看刚才暂停的那个建群草稿”中的“建群”识别为新请求，再因为存在草稿而直接澄清，模型根本没有机会理解查询。

现在仅在当前租户、平台、来源群与发起人作用域内恰有一份未结束草稿，且命中原有 `fresh + active` 冲突分支时，进入已有 `weak → interpret → preparedEdit → handle`。一个模型调用同时给出归属和操作，不增加独立路由模型。不扩展普通聊天旁路，不猜多草稿目标；无明确指代的过期“建群”仍澄清。卡片归属、旧版本、权限和既有容量检查保留。

`routeReason=single_draft_start_collision` 只是入口诊断，不是模型的语义答案。模型可以给出 query/resume/start/create/unrelated/ambiguous；后端不得根据原文再替换这些操作。明确 unrelated 可交回普通流程；模型超时、解析失败和未调用模型的 mock 模式不可冒充 unrelated。mock 冲突分支返回澄清、不写草稿。

该冲突分支若返回 clarify 且尚无编译绑定的 targetDraftId，只返回有审计的未执行澄清，不因候选只有一份就把 opaque 待办写入旧稿。这里争议的正是“旧稿还是新请求”，不能用候选数量替代归属。强关联到草稿的既有编辑失败仍保留原待办逻辑。

模型首次 start 后只复验客观容量与当前作用域，不再调用语言路由器重判原文。旧进程内 ParticipantEdit 适配器同样不能把 start 改成 edit，或给仅有 edit 的提案补 start。缺少初始 start 时不新建、不改旧稿。既有确定性、模型前快捷入口不属于模型后改写，仍保留。

## 生成实验 L：默认关闭

`GM_PARTICIPANT_LIFECYCLE_GUIDANCE`：

| 值 | 行为 |
| --- | --- |
| 未配置或 `baseline` | 保持 GF-35 的生成提示字节：无草稿/暂停局部说明，普通活跃草稿不增加说明 |
| `gf36_candidate` | legacy 小解析中，存在草稿时使用 active/paused 共用生命周期说明；无草稿仍用既有说明 |
| 其他值 | 解析配置错误，返回未执行澄清，不隐式选择另一套提示 |

此开关不影响 typed/typed_repair 提示，不更换模型，不改变 1024 token、3 秒、零重试，也不自动部署到服务。候选指令仅根据客观草稿状态选择，不读原文关键词决定“正确答案”。基础 prompt、schema、成员/数量/待办协议均不改。待办和长证据局部说明继续叠加。

固定输入专项正信号不能代表全量通过；不要仅据专项分数在生产启用 L。R、L 分别测评，组合是否进入默认以完整回归和风险审查决定。

## 宿主接口与审计

无新 HTTP 端点，无 SQL 迁移，无卡片字段改版。继续使用[现有 API](group-formation-api-current.md)，事件必须带当前来源群、发起人、名录和有效引用；不要把旧卡片的确认自动重试到最新名单。

在“首次提案缺少 start”或“模型返回后活跃草稿容量不足”的未执行响应中，兼容负载可增加可选 `participantDecisionRejection`：

```json
{
  "schemaVersion": "participant-host-rejection/1",
  "rejectionCode": "initial_start_required",
  "proposedAction": "edit",
  "proposedRoute": null,
  "proposedOperations": [],
  "proposedLegacyEdit": {},
  "approvedOperations": [],
  "executedOperations": [],
  "noEffectOperations": [],
  "derivedEffects": [],
  "outcome": "rejected"
}
```

其他拒绝码为 `active_draft_limit`、`unbound_start_collision`。上例仅说明形状；真实原始 operations/legacyEdit 按收到的提案记录，不伪造空原始提案。`approvedOperations` 与 `executedOperations` 为空，不能将编译成功当成已经执行。该字段不授予任何新权限，不改变原有 `needs_clarification` 结果。

## 测评与复现

- 固定输入：`group_formation_eval/lifecycle_fixed_gf36_20260918_v1.json`，40 例。两组相同基线 A1/A2 与候选 L 交错请求，预先固定重复次数，共 495 次。普通例 3 次，关键例 10 次，不稳定活跃恢复 20 次。无草稿持久化或注册。
- 连续交互：`group_formation_eval/conversations_lifecycle_gf36_20260918_v1.json`，10 段 24 轮。仅开头初始化临时 SQLite，续轮必须读实际前态；注册和推荐使用合成 stub。
- 旧 225 轮、GF-34 长字段/零目标、GF-35 生命周期金标不改，分别对照 R 与 L，不把总分提升抵消逐轮退化。
- 固定输入的 `rawSemanticScore` 是严格原始提案匹配诊断，含 JSON/协议正确性和完整操作检查，不是全模块的独立语义准确率。证据片段可以不同，但需是本轮原句连续片段；不能额外操作、漏用途或靠后处理通过。存在表达等价争议的例子单独披露，原成绩保留。
- 回放新增实际 `instructionsSha256`、`schemaSha256`（每次 semanticAttemptRecords）及 `routeReason`；只增加诊断，不改原评分与冻结门禁。

```powershell
python -X utf8 -m pytest tests/test_participant_lifecycle_routing_gf36.py tests/test_participant_lifecycle_experiment_gf36.py -q
python -X utf8 scripts/check_group_formation_regressions.py --output reports/NEW-gf36-gate.json
python -X utf8 scripts/evaluate_participant_lifecycle_fixed.py --output reports/NEW-gf36-fixed.json
```

固定输入脚本默认仅离线预检；显式 `--live --env-file <私有配置路径>` 才付费调用，拒绝覆盖已有报告。配置只允许读取供应商字段、关闭 I/O 日志。真实模型测试不得使用生产通讯录或用户会话。新实验需使用新报告名，不能覆盖本轮证据。

## 已知边界

无草稿时“恢复刚才的建群草稿”仍可能被旧确定性路径新建为空稿，本轮新增完整回放明确保留该失败；不能用模型直测正确掩盖入口错误。成员、数量关系和待办关联仍有既有错误。本轮容量测试覆盖模型等待期间的容量变化，不等于已完成多副本并发上限证明。真实 IM、推荐质量和异步卡片 SLA 不在本轮合成回放验收范围。
