# I1.1 可信执行授权契约（2026-09-16）

## 修复范围

`new_intent` 是 LLM 的语义分类，不是所有权凭证。此前未解析到既有 Candidate/Task 时，该分类会被当作新任务自有权限；若上一轮漏建 Candidate，无批准用户就可能执行他人的任务。本轮移除此隐式授权，不修改模型的动作、目标、内容或关联，也不补建 Candidate。拒绝返回现有 `NEEDS_APPROVAL` / 修订流程，由 LLM 决定下一步。

安全校验两臂共用：`LEGACY_I11_GUARDS` 是关闭入口但启用新安全校验的对照，`I11_PC1` 启用 I1.1 入口及相同校验。它们都不是旧提交 `75e1489f` 的逐字节基线。原冻结合同、群成员、金标和测评证据未改写。

## 可信权限来源

只从 IM 可信群成员目录读取，不从聊天文本或模型提案读取。`decision_authority: false` 常由适配器在缺省时生成，不等价于显式禁止；`intern` / `member` 等身份也不被猜测为禁止。已有决策权限或任务所有权继续按原精确 ID/目录规则校验。

可选字段为 `member.metadata.execution_authority`：

| 值 | 作用 |
| --- | --- |
| 未提供 | 保留原管理权限与可信既有任务 owner 权限；不因 new_intent 自动赋权 |
| `own_requests` | 额外允许该真人发起新的单 Agent、内部可逆请求；不授予他人已有任务、图执行或外部副作用权限 |
| `none` | 显式禁止执行，优先于角色、管理权和既有 owner；仍允许提出审批请求 |
| 其他值（包括布尔、null、拼写错误） | 明确配置但非法，按禁止处理，不猜测/清洗为授权 |

新授权字段只在显式配置时无损投影到 compact directory 的 `execution_authority`。未配置的目录 JSON 不新增字段。旧 Observer / Action Arbiter prompt 未修改。

部署端必须保证成员 metadata 来自已鉴权目录，不能信任群聊消息自行声明的权限。若产品需要让普通成员发起自有低风险任务，应由可信目录显式授予 `own_requests`，而非用自然语言或职位推断权限。

## 不变与边界

- 已有 owner 的内部可逆任务、管理批准路径、申请授权和普通任务状态记账保持原机制。
- 任务记账与执行是不同权限；本轮没有收紧 `state_authority` 的普通任务入库。
- 单次文本任务运行时和旧执行校验共享上述授权 helper。前者仍要求 `formation_policy=auto_authorized`、真人闭集身份、真实 Agent ID、能力和证据校验。
- 禁止值会拒绝派发、图执行、拆解、invoke 和 stop。请求审批不是执行，因此保留。
- 本轮不声称解决了所有语义归属错误：已有状态的正确关联仍由 LLM 负责，目录可信性仍由接入层保证。

## 验证与既有测试契约变化

新增 `tests/test_i11_execution_authority.py` 覆盖无授权新任务、既有 owner、正面授权、跨 owner/图/外部越权、显式拒绝优先级、非法配置、目录不变及 runtime 原子拒绝。测试断言校验器不修改提案、上下文或 Delta。

三个旧架构正例以前省略授权，却期待新任务直接执行，已显式修正其授权夹具，而非放松新安全边界：

1. `test_v65_compiles_explicit_state_and_execution_without_rewriting`：添加 `own_requests`。
2. `test_authorized_start_is_independent_from_candidate_lifecycle`：添加 `own_requests`，继续检验 Candidate 与执行独立。
3. `test_calendar_execution_does_not_require_formal_task_promotion`：添加决策权限，继续检验日程执行不依赖正式任务晋升。

对应的无权限拒绝反例保留在新增测试中。这是有意收紧的安全契约，不应报告为旧无权限派发能力无变化。运行时策略版本升级为 `v6.5-single-action-authority-1.2-i11`，以区分计划摘要与审计证据。
