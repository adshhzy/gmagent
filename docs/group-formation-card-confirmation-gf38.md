# GF-38：卡片确认是唯一创建入口

2026-09-20。用户明确修改产品策略；此文优先于历史“回复确认建群即可执行”的说明。同步代码不代表已经部署或重启服务。

## 功能及流程

自然语言仍用于发起、改名、用途、成员和 Agent 推荐、选择方案及继续编辑。模型可以提议 create，但后台不据此创建，只在 IM 提示 **“请在卡片上点击确认建群”**，附当前卡片。

合法“改名为复盘群并创建”保存改名，create 单列待确认；完整复合提案若有非法兄弟操作仍整批拒绝。纯确认不改草稿版本/TTL，也不清待办。真人、Agent、混合草稿和旧 Agent 方案均须点击卡片。卡片点击不调用 LLM，也不进入通用意图识别。

```text
自然语言 → 模型/确定性解析 → 原提案完整保留
                              ├─ 准备操作：验证后原子保存、更新卡片
                              └─ create：待卡片确认、群内提示、零注册
人工核对最新卡片 → 点击确认 → 宿主验证点击者 → 专用回调
    → 指纹幂等/群与发起人/目标与版本/业务就绪校验 → 注册 → 持久结果 → IM 卡片/Outbox
```

“确认建群”是确认类问题，不应因此隐藏按钮；身份未决、数量冲突等实际问题仍需先解决。UI 禁用历史、非本人、暂停、过期和终态卡片。等待中防连点，网络不确定时保留同一 operationId；草稿版本发生变化必须刷新后重新核对，不能自动将旧点击应用到新版本。切群或切发言人后旧响应不能回填当前群。

## API

所有路径前缀 `/api/v1`，复用 orchestration Bearer 认证。生产未配置 token 时拒绝服务；开发模拟器沿用无 token 本地约定。

| 场景 | 方法和路径 | 参数 |
| --- | --- | --- |
| 真人/Agent/混合草稿卡片 | `POST /special-scenarios/group-formation/drafts/{draftId}/confirm-card?groupKey=…&requesterId=…` | JSON `draftId`, `expectedRevision`（正整数）, `operationId`（1–128 字符） |
| 旧 Agent 方案/计划卡片 | `POST /group-formations/{sessionId}/confirm-card` | JSON `groupKey`, `actorId`, `expectedRevision`, `operationId`；计划卡另传成对的 `planId`, `expectedPlanRevision` |

示例请求体：

```json
{"draftId":"pgd_example","expectedRevision":7,"operationId":"card-click-unique-id"}
```

返回标准建群事件响应，包含 `analysis.groupDraft` 或旧流程的 `analysis.groupProvisioning`、`emittedOutboxIds`，并新增下方回执。语言方案卡仍使用 `analysis.groupFormation`；IM Outbox 中的计划卡上下文名为 `groupProvisioningPlan`，不要与 API analysis 字段混淆。

```json
{"analysis":{"cardConfirmation":{"policy":"card_only/1","applied":true,
  "created":true,"code":"created","operationId":"card-click-unique-id",
  "expectedRevision":7,"targetId":"pgd_example","authorizationSource":"card_callback",
  "requestFingerprint":"sha256-of-bound-command","message":"建群结果"}}}
```

`applied=true` 表示该卡片操作已受理；只有 `created=true` 才能展示已经建群。旧流程可能是审批待处理或后台排队，不能把 `pending_approval/queued/approved/provisioning` 当作创建完成。旧流程实际成功状态为 `active`。校验失败 HTTP 409，`detail.code/message`；不存在 404；认证不通过 401/403，结构不合法 422。必须处理 `draft_revision_conflict`、`card_confirmation_idempotency_conflict`、`card_confirmation_scope_mismatch`，刷新后由人重新确认，禁止自动更改版本重试。

计划卡的会话版本与计划版本分别校验：`expectedRevision` 是 session revision，不是 plan revision。计划卡必须提交正在展示的 planId/expectedPlanRevision；缺一项为 422。过时计划返回 `card_confirmation_plan_revision_conflict` 或 `card_confirmation_plan_stale`。未绑定 plan 的方案卡若遇到计划自定义群名，返回 `card_confirmation_plan_review_required`，须先展示计划卡再确认；不能替用户创建看不见的旧计划。审批改变计划版本后，下一次明确点击使用新 operationId；网络不确定重试同一张卡仍复用原 operationId。

旧直接执行端点 `/group-provisioning-plans/{id}/execute`、`/enqueue`、`/reconcile` 以及 `approve` 的 `executeImmediately=true` 现在返回 409 `card_confirmation_required`。创建计划、读取、取消、仅审批保留；之后从卡片继续执行。专用旧卡片回调可继续已审批/失败计划，未知结果通过既有核对队列恢复。已入队任务按其既有幂等状态继续，本次不删除历史任务。此限制仅自然语言建群模块，不变更一般群管理 API。

高风险审批按钮现在是“审批通过（不创建群）”，不会借用发起人的身份代点创建。发起人随后在新的计划卡上确认。一次卡片点击只执行一轮，不因本次返回 failed 立即自动再执行；后续恢复必须是新的明确卡片操作。409 或网络中断不证明外部绝无副作用，须查看计划结果，未知结果走核对流程。

## 信任与审计边界

宿主 IM 网关**必须先校验平台卡片回调签名/登录态，并将真实点击者绑定为 requesterId/actorId**。模块校验此人当前确为来源群人类成员及草稿发起人，但共享服务 token 不能证明一个物理点击；持 token 的可信宿主可以调用回调。不要把服务 token 暴露给非可信聊天消息、LLM 或终端用户。普通 `/events`、metadata、model mode 都无法生成内部卡片授权对象。

Python 嵌入接入：语言提案继续 `ParticipantFormationService.apply(...)`；仅可信卡片处理器调用 `confirm_from_card(context, draft_id=..., expected_revision=..., operation_id=...)`。不可从模型 create 自动调用此方法。

`routingTrace.creationGate` 区分 `awaiting_card_confirmation/registration_pending/validation_blocked/created`；`routingTrace.executionAudit` 区分 `compiledOperations/approvedOperations/executedOperations/deferredOperations` 和 `executedActions`。原 `decisionAudit.proposedOperations` 不改。成功后持久 groupKey 和实际执行回执；草稿 status=created 但 registration_pending 不表示外部完成。

成功重试不重新注册。外部注册成功与本地提交之间存在跨系统崩溃窗口，外部 registrar 仍必须使用确定性 external_group_id 幂等；不承诺物理调用 exactly-once。复用原有持久表，不新增数据库表；卡片指纹使用单独幂等命名空间。生产外部 IM、多副本和平台签名须由集成方另行验收，本地 Mock 通过不代表这些已测。

## 测评调整

- **语义层**：原始提案与语义金标比较；不要求 LLM 把 create 改成别的动作。多余 create 仍错，安全门禁不能抵消模型错误。
- **执行策略层**：所有语言轮实际注册为零；提议 create 时正确提示及待卡片确认，明确准备操作完整持久化。
- **卡片层**：就绪且授权点击才创建，最终群名/用途/成员与用户核对的版本一致；身份/作用域/CAS/重试/失败恢复分别评价。
- **连续交互层**：每轮消费真实 SQLite 持久前态；卡片和语言分开标记，不按金标重置草稿。

新增 `scripts/evaluate_participant_card_confirmation_gf38.py` 和独立 GF38 数据集；默认离线，`--live` 才调用真实操作解析器。协议负例不是模型正确输出金标，实测时显式排除并披露。报告分 raw strict、无损 ID 绑定、workflow、fixture 自检；不能将注入 Mock 提案的 100%工作流结果叫做 LLM准确率。输入保留 1024 token预算/3秒/零重试，未改默认 prompt/schema。

旧冻结集/金标/报告保留原定义，不为了 card-only 修改历史成功与失败。`scripts/inventory_participant_card_contract_gf38.py` 输出需要评审迁移的旧创建依赖；不能自动插入点击掩盖模型错误。旧门禁的新增失败及业务契约变化与新指标分别披露，见 [本轮验证](../reports/20260920_gf38_validation.md)。
