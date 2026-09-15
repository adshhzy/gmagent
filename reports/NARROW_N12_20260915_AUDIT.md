# N1.2 调度边界最小修复：独立审计

日期：2026-09-15，Asia/Shanghai。工作区为隔离的 `gmagent-v696-narrow-20260915`。本审计不改运行时代码、模型提案、冻结输入、金标或原评分；不调用 LLM、不执行外部 Agent、不操作其他 checkout 或服务。

## 1. 独立代码审查

审查对象为新增 `gmagent/oneshot_entry/action_boundary.py`，以及 `intent_v65/action_arbitration_gate.py`、`action_schema_scope.py` 两处接入。并检查了 no-op、活动执行、动态 Schema、完整修订、动作校验和原 Arbiter Prompt 的相邻约束。

- 新函数仅在 `GM_AGENT_ONESHOT_ENTRY_VERSION=n1` 生效。`execution_commitment=agent_handoff` **或** `commitment_evidence` 含 `explicit_agent_handoff`，开放已有 Arbiter 的仲裁机会；不再让 `delivery_coverage=fully_covered` 与 `requested_service` 的细分类抢先决定跳过。
- OR 是刻意的调用边界，不是“两字段均已确认”的证明。单字段也可触发，比既有 `has_explicit_agent_handoff` 的 AND 条件宽。它不构造执行、不授予权限、不改服务枚举，也不保证一定回复或执行。没有把所有 `explicit_start_request` 提到 no-op 之前，避免扩大普通真人工作的介入范围。
- `compatible_update` 必须通过既有 `has_active_agent_execution`，与运行时活动执行的精确工作引用相交；仅有其他任务活动、目录中存在 Agent 或旧聊天提过 Agent，不足以命中。
- 门禁与 Schema 使用同一谓词：命中 Agent 请求时保留 `request_authorization`；命中上述边界时不施加 covered-active-update 的 `interaction=null / participation=silent`。若只修调用门禁而仍保留这项 Schema 强制静默，就无法真正把选择权交给 Arbiter。
- 原执行权限、精确目标、重复活动执行、单一动作一致性及修订检查保留。Schema 对全部 Delta 已活动执行时仍排除新的持久执行；混合消息的新独立 Delta 不能被消息级 compatible-update 一并抹去。
- `action_noop_scope` 不必新增规则：其运行时消费者是仲裁门禁及跳过说明，门禁在新边界处提前返回即可。没有发现另外一个 covered-update 校验器继续强制普通交互为静默。

结论：这是有限的调度/可用动作范围修复，不是语义后处理。它恢复 LLM 的决定机会，而不替 LLM 选择另一项动作。通过离线测试只能证明该机械边界，不能证明真实模型行为恢复或整体主动协作不退化。

## 2. 明确的冻结合同差异

N1.1 的冻结范围原本包括上述两个 gate/Schema 文件。本轮明确接受其中 **N1 opt-in 调度接入** 的差异，不能继续声称这两个文件逐字不变。

`tests/test_oneshot_entry_isolation.py` 应只剥离列明的精确接入片段，再核对原 `fb1451c1` Git blob；原 hash 不重生成，其他字节和所有原 Prompt 保持冻结。OFF 的运行行为还需专门等价测试，单靠剥离后 hash 不能替代运行验证。测试若失败，不能通过重写旧金标或扩大可剥离范围自动接受。

## 3. 不能承诺兼容续改必有回执

原 `action_arbiter_prompt_v65.py` 第107–110行明确要求：同一活动工作状态/范围/交付物/格式更新由状态投影器刷新执行信封，`participation=silent/no_added_value`、`interaction=null`，并禁止用群消息复述“将同步给现有 Agent”。`action_lifecycle_prompt.py` 也写 compatible-update “通常静默”。

本轮保留这些原 Prompt。因此，新版即使真实调用 Arbiter，模型仍可能选择静默。应分开检查：

1. 是否真正发生 Arbiter 调用，是否由模型输出静默，而不是调用前被规则吞掉。
2. 实际同一 Task/AgentTask 的新约束、revision 和执行信封是否正确更新，无重复、错绑或丢失旧要求。
3. 是否有真实受理反馈，以及是否仅刷新待派发封套、尚未产生新执行尝试。

第一、二项成功不能冒充第三项完整通过。若继续静默，记录原策略下的交互欠账；不在后端强加回执，也不把它混同上一轮的门禁遗漏。

## 4. 应覆盖的负向边界

- N1 关闭时门禁和 Schema 与原版等价；N1 开启不修改输入 Observation。
- 真人承接、普通更新、仅推荐 Agent、无当前 Agent 交接时，不借新边界扩大执行。
- `agent_handoff` 与 `explicit_agent_handoff` 的单字段情况只开放仲裁，缺权执行仍拒绝。
- compatible-update 只有其他工作活动、目标已完成或无可信活动引用时，不冒认精确运行中执行。
- 精确活动工作可仲裁，但不重复持久派发；混合消息中新的独立工作仍保有其合法动作空间。
- 无权限请求可以输出授权说明，不能把允许说明理解成获得派发权限。

## 5. 真实评测审计状态

本段尚未填写新一轮真实测量。上一轮 N1.1 的失败、合同差异和停止记录原样保留；不能用本次代码审查或离线门禁代替新一轮模型准确率、回执送达或外部执行验收。
