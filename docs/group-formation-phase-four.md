# 自然语言建群第四阶段：持久执行、多轮对话和实测评估

本文描述独立建群模块的本轮扩展。模块类型仍是 `collaboration.group_formation`，主干使用专用入口时不依赖本仓库通用意图识别实现。

本轮实际测试范围、真实模型结果与未完成的生产验收边界见[验证记录](../reports/20260906_group_formation_stage4_validation.md)。

## 1. 能力与兼容边界

- 推荐受理继续复用 durable inbox、receipt 和 SSE；确认建群进入独立的 Provisioning Job 队列。
- 同步 `execute_plan` 和原 `/execute` 接口保留；异步执行通过新 `/enqueue` 或审批请求的 `executeAsync` 显式使用。
- 新 `/dialogue` 支持解释、澄清、修改和确认意图；原 `/feedback` 的返回结构仍保持会话模型。
- 解释和澄清写 `dialogue_response` 审计事件，不增加 session/recommendation revision，也不选择方案或创建群。
- 默认平台适配器仍为 Mock。本阶段的 Mock 群和操作回执持久化，可用于跨进程恢复测试，不代表已接入企业 IM。

## 2. 后台建群

```text
用户明确确认所选方案
  → 创建计划 / 按既有策略完成确认或等待高风险审批
  → 计划状态 queued + 持久任务（同一事务）
  → Worker 领取任务并续租
  → 创建外部群 → 邀请 Agent → 欢迎消息 → 登记主干运行时
  → 持久化终态 → 幂等写入 IM outbox → 完结任务
```

| 状态 | 含义 | 宿主展示 |
| --- | --- | --- |
| `pending_approval` | 等待发起人确认或策略要求的审批 | 根据 `approvalMode` 显示“确认”或“审批” |
| `approved` | 已获执行授权，尚未入队 | 可提交执行 |
| `queued` | 已持久受理或等待有界重试 | 等待执行，可继续聊天 |
| `provisioning` | Worker 正在执行或等待恢复 | 按 `steps` 展示进度 |
| `active` | 已完成建群 | 提供 `groupKey` / `externalGroupId` |
| `failed` | 已知失败 | 根据补偿步骤区分已补偿、无需补偿、补偿失败 |
| `needs_reconciliation` | 外部执行结果不能确定 | 展示待核对，不能直接当作未创建并重试 |
| `cancelled` | 计划已取消 | 停止执行 |

Worker 在每个外部步骤前后保存检查点，并使用租约 token 检查写入者身份。恢复时跳过已成功步骤；对于“外部成功、本地检查点未写入”的窗口，先通过适配器核对，或使用适配器明确承诺的同键并发幂等能力。

计划创建时在 `adapterPayload.approvedInput` 持久保存选择时的完整会话快照（含 revision、目标、交付物、约束、必选成员、必需能力、发起人和权限上下文），以及每个已选 Agent 的风险与权限要求基线。后续审批、入队、执行、欢迎消息和登记上下文均使用该冻结输入，不读取最新会话来替换已授权需求。用户在排队期间继续修改会话，只影响后续方案；已确认计划的目标和预算保持原值。宿主可通过 `get_plan_session_snapshot(plan)` 读取冻结输入，默认登记元数据的 `formationInput` 保存其目标、交付物、约束和会话版本。

每个新副作用前仍重新读取目录：校验成员可用性、租户与平台、权限、单成员限制，并复核整队人数、必选 Agent、全部必需能力、统一币种、总预算及必要的联网能力。金额按十进制求和，不隐式换汇；两成员分别花费 4 和 3、总预算为 6 时会被拒绝。成员风险或所需权限高于计划创建时的基线会要求重新生成计划并按新策略确认或审批，不能沿用旧的低风险批准静默执行。

旧计划若没有可证明原始授权输入的快照，不会以最新会话补齐：尚未执行时拒绝执行并提示重建计划；先前步骤结果未知时保持待核对。冻结快照保存的是批准时的身份权限上下文，当前实现的实时权限校验针对目录中的 Agent 访问要求；宿主身份系统的权限撤销仍需由接入方在执行入口或适配器中实时校验。

同步平台调用在线程中运行。超时或取消本地等待并不证明远端调用已终止，因此不能仅凭超时就重复建群或删除已建群。适配器不能确认结果时，任务停在 `needs_reconciliation`。

实际适配器还必须设置自身连接和读取超时：Worker 只能停止等待，不能强制终止 Python 线程。永久挂起的适配器会占用线程池，并可能延迟进程退出；部署时需同时设置宿主退出策略与结果核对流程。

终态通知通过 `GroupProvisioningOutboxNotifier` 写入现有 `gm.collaboration.requested` outbox，去重键为计划 ID 与 revision。任务在通知写入成功后才完成；进程在该窗口崩溃后只补发通知。执行过程进度由 GET plan 获取。

## 3. 新增接口

### 对话接口

```http
POST /api/v1/group-formations/{sessionId}/dialogue
```

```json
{
  "expectedRevision": 3,
  "actorId": "alice",
  "sourceMessageId": "im-message-100",
  "text": "为什么推荐这些 Agent？"
}
```

返回 `session`、`kind`、`content`、`changes` 和 `interpretationTrace`。`kind` 可以是 `updated`、`explanation`、`clarification`、`confirmation`。

- `updated`：已应用修改，使用返回会话刷新卡片；`changes` 描述本次差异。
- `explanation` / `clarification`：显示回复，保持原推荐与选择状态；下一条消息继续提交到本接口。
- `confirmation`：仅表示确认意图。API 不直接产生建群副作用；IM 特殊场景适配层会沿既有已选方案确认流程入队。

同消息重放不再次执行修改：解释、澄清和确认返回原对话响应，已应用的修改沿兼容接口返回当前持久会话。新修改携带旧 revision 时仍返回 409；无权限访问返回 403。模型引用另一方案而当前选择不同，会要求进一步确认目标，不会执行旧方案。

### 持久执行入口

```http
POST /api/v1/group-provisioning-plans/{planId}/enqueue
```

```json
{
  "expectedRevision": 2,
  "actorId": "alice",
  "actorPermissions": [],
  "sourceMessageId": "im-confirm-100"
}
```

返回 HTTP 202 和计划模型，通常为 `queued`。已成功的同消息重放可以返回 `active`；202 表示请求已接收，不表示新群已创建。

也可以在原审批接口提交：

```json
{
  "expectedRevision": 1,
  "actorId": "alice",
  "executeImmediately": true,
  "executeAsync": true
}
```

查询仍使用 `GET /api/v1/group-provisioning-plans/{planId}`。WebUI 自动轮询运行中的计划，并接收终态 outbox 卡片。

`POST /api/v1/group-provisioning-plans/{planId}/reconcile` 使用同样的执行请求体，返回 HTTP 202。该入口只重新提交外部结果核对，保留原步骤和幂等键，不接受调用者直接声明成功。查证仍为 `unknown` 时再次暂停；补偿中的未知结果只恢复补偿流程，不重新正向建群。

## 4. 独立宿主接入

```python
from gmagent.group_formation.notifications import GroupProvisioningOutboxNotifier
from gmagent.group_formation.provisioning_worker import GroupProvisioningWorker
from gmagent.scenarios.group_formation_module import GroupFormationScenarioModule

# formation_service / provisioning_service 由宿主注入目录、存储、平台适配器和群登记回调。
module = GroupFormationScenarioModule(
    formation_service,
    provisioning_service,
    background_provisioning=True,
)
worker = GroupProvisioningWorker(
    provisioning_service,
    on_plan_update=GroupProvisioningOutboxNotifier(provisioning_service),
)
await worker.start()
# 宿主退出时 await worker.stop()
```

当前 `server.py` 默认启动独立建群 Worker。外部宿主必须运行该 Worker 或等价任务消费者；仅暴露 HTTP 入队接口不会自行完成建群。多个进程共享数据库时，租约和 token 负责排他执行及陈旧写入拒绝。

SQLite 和 PostgreSQL 存储契约均增加 `group_provisioning_job`，默认 Mock 增加群数据和步骤回执存储。主干自行实现 `IntegrationStorage` 时需要同步新增方法；只读对话还需要 `append_formation_dialogue_event`，该方法与会话 revision 校验在同一事务内插入事件。`list_formation_events(recent=True)` 限量读取最新事件后按时间顺序返回，`load_formation_event` 按消息 ID 精准重放，避免长会话超过默认 100 条事件后使用过时上下文。

平台适配器可通过 `lookup_operation` 返回 `ProvisioningOperationLookup(status, result)`；状态为 `applied`、`not_applied` 或 `unknown`。`not_applied` 必须表示确认未生效且旧操作不会稍后落地。只有平台能保证相同幂等键的并发调用不重复产生副作用时，才能声明 `idempotent_steps`。宿主群登记回调同样需要显式声明 `registrar_idempotent=True`。

## 5. 对话上下文和候选检索

模型接收有界上下文：最近推荐版本、近期变更、待回答问题和约束来源。权限过滤同样适用于历史目录信息；不会把完整事件日志送入模型。

候选召回在权限过滤后，以必选 Agent 和每项必需能力的代表候选保底，再合并当前方案、语义评估与词面匹配结果。候选仍受预算约束。大目录评测区分“目录没有合规能力”与“目录有能力但召回遗漏”。

## 6. 时延与评测

`GM_GROUP_FORMATION_TOTAL_TIMEOUT_SECONDS=15` 为一次语义解释的总预算，跨结构化重试与模型切换共享；原单次超时配置仍保留。Trace 增加 `executionMode`、`totalLatencyMs`、`budgetMs`、`budgetExhausted`、`stageLatencyMs` 和 `modelAttempts`。

专用受理接口返回 `formationTimings.acceptanceMs`。已完成 receipt 的 GET/SSE 增加首次尝试的 `queueMs`、`latestAttemptMs`、`serverTotalMs` 和 `processingAttempts`。多次任务重试时 `queueMs` 为 null，避免把重试等待误算成首次排队。`cardDeliveryMs` 为 null：服务端处理完成不等于终端卡片已经送达，宿主需另外采集渲染/投递确认。

```powershell
# 确定性单轮评测
python scripts/evaluate_group_formation.py
# 模拟多轮回放，临时数据库，不调用外部模型或创建企业 IM 群
python scripts/evaluate_group_formation.py --multi-turn --force-mock --output reports/formation-replay-mock.json
# 真实模型回放：加载本地配置，不输出密钥；当前进程已设置的环境变量优先
python scripts/evaluate_group_formation.py --env-file .env --multi-turn --limit 10 --repeat 3 --progress --output reports/formation-replay-live.json
# 额外 12 组非固定话术语义回放，指定轮次必须真实调用 LLM
python scripts/evaluate_group_formation.py --env-file .env --semantic-suite --progress --output reports/formation-semantic-live.json
```

评测将真实模型、Mock、确定性路径与 fallback 分开统计，包含约束保留、反馈变更、只读问答的 revision 不变性，以及分段 P50/P95。Token 缺失时保持 null，模拟回放通过不代表真实模型语义质量通过。60 组常规黄金对话共 324 轮；另有 12 组语义对话共 40 轮，在 12 个目标轮核验真实 LLM 调用成功。明确缺少指代对象的短句通过 `requireNoLLM` 校验即时澄清；其后历史角色消歧仍必须实际成功调用模型。支持重复 `--case-id` 参数选择指定用例。模型质量目标和完整上线验收仍以真实数据报告为准。

生产验收还需要主干实际平台适配器、测试租户及可核对的真实群组；本仓库的恢复测试与 Mock 回放不能代替这一环节。

Worker 默认每 0.5 秒轮询，租约 30 秒，执行失败的自动重试门限为 3 次领取；单个外部步骤等待上限 30 秒，终态通知等待上限 10 秒。可分别通过 `GM_GROUP_PROVISIONING_POLL_SECONDS`、`GM_GROUP_PROVISIONING_LEASE_SECONDS`、`GM_GROUP_PROVISIONING_MAX_ATTEMPTS`、`GM_GROUP_PROVISIONING_STEP_TIMEOUT_SECONDS`、`GM_GROUP_PROVISIONING_NOTIFICATION_TIMEOUT_SECONDS` 调整。`MAX_ATTEMPTS` 用于在执行步骤失败时判断是否继续自动重试，不是所有崩溃恢复、存储恢复或通知重放的总次数硬上限。通知失败持续有间隔重试，不重复执行已完成的建群步骤；宿主应对积压和重试次数告警。所有等待上限都不能替代外部结果核对。
