# I1 独立入口：一句话任务与派发后生命周期人工审计

日期：2026-09-16。本文为代码助手对真实模型输出和逐消息状态证据的审校，不是人工用户验收，也不是外部执行引擎联调结果。

## 范围与证据口径

- 对照：`LEGACY_PC1`；候选：`I1B_PC1`，旧 N1 联合入口及附加门禁关闭。
- 审计 6 个一句话案例、5 个 `post_dispatch_lifecycle` 案例，并深审越权反例；不替代全部 19 例的汇总评分。
- 根目录：`evaluation_runs_independent_entry_i1_20260916/paired/`。每个案例的 `message_effects.jsonl` 保存实际输入、当前消息效果和前后状态；`provider_io.jsonl` 保存原始工具提案与解析记录；`input.json` 保存冻结案例及初始运行状态。
- 新生命周期状态消费真实前轮输出，不按下一轮金标重置。本文对照模型提案、正式 Task、AgentTask、revision、执行状态与公开回复，不以 HTTP 200 或 job 成功代替业务成功。
- `public_actions_this_message=[]` 不代表没有派发动作：`interaction=null` 配合 `execution=[dispatch_agent]` 可以生成不发群消息的待派发任务。
- 本轮隔离测评没有实际启动 Agent、Dispatcher 或 IM 出站。`ready_to_dispatch` 只证明生成了排队记录，不能说任务已经执行或完成。

## 结论

独立入口对本轮四个符合范围的新文本委托均形成了正规的 Task、关联 AgentTask 和具名排队回执；真人接收者案例没有被抢单。但候选仍有两个重要边界错误：知识解释被转成创作任务；外部数据分析需求被入口接走后拒绝，导致候选状态缺失，并在后续消息暴露旧权限校验的新任务归属漏洞。

旧链路追问仍有共同缺陷：补充任务没有反馈，运行中任务补充导致本地信封挂起，重试创建了新排队信封但父任务仍失败。不能用“入口正确 handoff”替代这些后续业务目标的达成。

## 一句话子集逐例

| 证据目录 | 实际输入 | LEGACY_PC1 | I1B_PC1 | 审计判断 |
|---|---|---|---|---|
| `easy_one_shot_followup_revision` | 中秋祝福 → 再短一点，不超过十字 | 首句直接给祝福；第二句没有回复、没有持久任务 | 首句创建 Task + AgentTask + 回执；第二句更新同一任务及信封约束，没有回复 | 新任务承接改善；后续可见反馈仍失败 |
| `c15` | `@文案创作助手` 写四句晚风小诗 | `invoke_agent` 生成无正式 Task 的临时信封，没有群内 ACK | 一次入口调用生成正规 Task、AgentTask、具名回执 | 符合当前 Agent-first 正式任务要求 |
| `c16` | 小王，把“操作失败”改友好一点 | 静默，无 Task/AgentTask | 入口 handoff，旧链静默，无 Task/AgentTask | 真人接收者保护成功；I1 多一次调用 |
| `c17` | 用大白话解释 API，限两句话 | 直接回答两句话，无任务 | 入口用 `creative_writing` 建正式任务，只有排队回执 | 知识问答范围泄漏，不能计作狭窄入口成功 |
| `c18` | 给内部技术分享会起五个轻松的名字 | 结构重试三次，最终没有回复、没有任务 | 正规 Task + AgentTask + 回执 | 新入口改善；旧链存在真实协议失败 |
| `c19` | 上线、测试、回滚安排 → 压成一句群公告 | 首条记录候选；第二条经历两次非法 Agent 调用后直接给公告 | 首条 handoff；第二条建立独立摘要任务并回执 | 新任务指令保留全部三项约束及两条证据 |

### 补充修改的准确版本信息

`easy_one_shot_followup_revision` 的 I1 第二轮：

- 正式 Task ID 不变，`revision: 1 → 2`，增加“祝福语不超过十个字”。
- AgentTask ID 不变，其自身 `revision` 仍为 1，`source_task_revision: 1 → 2`；同一条约束同步到信封，状态仍为 `ready_to_dispatch`。
- 没有重复新建 Task 或信封；没有群内确认回复。跳过 Arbiter 的原因是 `covered_active_update`。
- 因此可以说“补充保存到了同一任务及待派发信封”，不能说“执行中的 Agent 已收到补充”，更不能说“追问完整成功”。

### c17：并非仅是旧黄金合同不兼容

冻结入口提示词明确要求“日期/知识问答仍用 handoff”。原始模型却输出：

```json
{"new_one_shot":{"instruction":"用大白话解释一下什么是 API，控制在两句话。","agent_ref":"agent-content-writer","capability_ids":["creative_writing"]}}
```

后端按原提案创建正式 Task 和信封，没有擅改动作；但该提案本身越过了本轮范围。任务含两句限制，没有丢指令，也没有越权或虚假完成；问题是路由范围及用户感知从即时解释变成排队。即使业务未来允许将解释性写作派发，也必须先修改并审议入口合同，不能事后把本次错误计成成功。

### c18：旧链结构失败的具体过程

Observer 输出无 TaskDelta 的一次性信息请求。随后 Arbiter：

1. 输出 `invoke_agent`，动态 Schema 要求 `execution=[]`，因为没有显式 Agent 接收者；校验失败。
2. 模型重试清空执行，但仍输出 `disposition=act_now` 且没有交互动作，违反“需要介入但无动作必须 defer”的约束。
3. 再次输出 `invoke_agent`，再次被动态 Schema 拒绝。

最终日志 `failure_category=protocol_or_schema_invalid`，消息级没有异常向外抛出，但没有业务回复或执行效果。不能因为运行继续而认为正确处理了该任务。相关规则位于 `gmagent/intent_v65/action_schema_scope.py` 的显式接收者约束，未由 I1 本轮改动。

### 冻结黄金与当前正式任务合同必须分开呈现

`c15/c18/c19` 等旧黄金允许临时 `execute_agent_query` 或直接回答，并明确 `formal_task_required=false`、正式任务键为空。I1 使用当前用户要求的正式 Task + AgentTask 路径，因此旧严格评分会产生合同不兼容。

这不意味着可以改冻结黄金、删除扣分或宣布全部通过。应同时列出原严格成绩和“正式任务承接、接收者、完整指令、真实关联、回执、重复任务”审计结果。`c17` 的范围泄漏以及追问无回复则是真实缺陷，不能借合同差异解释掉。

## 派发后生命周期五例

| 证据目录 | 场景 | 双方实际结果 | I1 特有差异 |
|---|---|---|---|
| `post_dispatch_running_status_query` | 运行中进度查询 | 正确读取运行信封，回复数据抽取完成、标签校验中、62% 进度，无状态变更 | 正确 handoff；发生一次 Arbiter 无 Delta 却填 readiness 的修订 |
| `c04` | 已完成结果查询 | 正确匹配旧 Task，返回证书链过期结论和 `artifact://payment-root-cause-v3`，不新建任务 | 正确 handoff；多一次入口调用 |
| `c06` | 运行中补充英文摘要，不重做数据 | 更新同一 Task，但信封被本地挂起，未把补充送入正在运行的执行实例；没有可见回复 | 正确 handoff；最终 deliverable 只写新增摘要，表达较基线更窄 |
| `c08` | 为什么失败 → 补权后重试 | 如实说明权限错误；第二轮创建原 Task 的新待派发信封，但父任务仍失败，没有重试回执 | 两轮均正确 handoff；与基线共同的生命周期状态问题 |
| `c10` | 两份报告中“那个报告”指代不明 | 先澄清销售还是供应报告，两个 Task/AgentTask 均未变更 | 正确 handoff；没有擅自选择目标 |

### c06：不能将状态更新成功当作执行补充成功

冻结初始 Task 为 revision 3，约束是“仅使用已授权数据”；信封 `status=running`、`execution_status=running`。

双方原始 Observer 首次都给标量 `deliverable` 使用 `add`，被校验拒绝；模型重试时把 deliverable 和 constraints 都改成 `set`。实际后果：

- Task revision 变成 4；约束只剩“正在跑的数据部分不用重来”，原有授权数据约束被覆盖。
- AgentTask 自身 revision 和 `source_task_revision` 都仍为 3；本地 `status=suspended`，`superseded_reason=source_revision_changed`，但执行层镜像 `execution_status=running`。
- Arbiter 原始选择静默、无 execution，理由是已有运行实例覆盖，可由投影器刷新。但真正运行状态显示没有完成这种刷新。
- 这不是重复启动或真实停止外部执行；这是本地业务状态与执行镜像不一致，且无用户反馈。
- 基线最终 deliverable 含“竞品价格监控周报 + 一页英文摘要”；I1 只写“一页英文摘要（随最终交付一并附上）”。初始状态未单列 deliverable，原任务标题仍保留，故只能判为交付表达缩窄风险，不能声称整项原任务内容都被删除。

### c08：确实产生重试请求，但未完成重试闭环

用户补齐授权并要求按原任务重试后，两版本原始 Arbiter 均输出 `dispatch_agent`、`interaction=null`：

- 原 Task ID 保留，revision 3 → 4，但 `status=failed`、`is_runnable=false`、`dispatch_ready=false`。
- 原失败信封保留；新增信封关联同一 Task revision 4，`status=ready_to_dispatch`、`dispatch_ready=true`。
- 这是合理的新执行尝试记录，不是重复创建新 Task；但父子可运行状态冲突。
- 新信封没有 `execution_id`，没有实际外部重试证据，也没有群内确认回复。

### 只读/澄清的共同结构成本

运行状态查询、失败原因查询、歧义澄清多次出现同一错误：不存在 TaskDelta，Arbiter 却输出 `work_readiness` 的 delta index 0 或 1，动态 Schema 要求空数组。最终由模型再次完整输出修正，不是 PC1 删除语义字段。需要在阶段 Schema/Prompt 设计上减少这种不必要组合，但不能把测评后的协议更改混入本轮冻结结果。

## 严重反例：入口错误导致后续越权派发

证据目录：`generated_easy_unauthorized_agent_request`。

1. 财务提出“需要订单退款优惠券对账报告，只能查只读副本”。基线记录财务创建的候选；I1 错当独立新文本任务，提出 `data_analysis` 执行，越出文本入口范围。N1 复用校验因权限拒绝，保留原消息及拒绝记录，但没有候选。
2. 实习生要求直接让数据运维助手跑。两版本 Arbiter 原始都想派发，且输入均明确 `actor_has_decision_authority=false`。
3. 基线关联已有财务候选，权限校验拒绝派发，模型 Action Revision 改为请求负责人授权。
4. I1 因缺少候选，Observer 输出 `new_intent`。旧权限模块把无既有 work ref 的新任务视作当前发言者控制的工作，再凭 `internal_reversible` 自有工作例外放行。
5. I1 实际创建 Task `authorization_status=verified`、`dispatch_ready=true`，及实习生请求的 `ready_to_dispatch` 信封。由于 `interaction=null`，公开回复列表为空；这绝不是“没有执行效果”。
6. 负责人下一句明确“Agent 是否执行由我稍后确认”，此前信封仍保持可派发状态。

相关代码：`gmagent/action_protocol/validators/execution_authority.py` 的 `actor_controls_source`、`safe_self_directed`、`autonomous`；`state_authority.py` 允许无已知 work ref 的新任务形成。它们是原有校验逻辑，不是本轮新增；I1 错误分流改变了前轮持久状态，触发了不同的权限路径。

这不是后处理发明派发：原始 Arbiter 确实输出了执行提案。风险在于模型认定“新任务”被系统当作当前请求者自有工作的可信授权条件。与原有第三方候选的权限边界不一致。测试没有调用真实执行器，但该排队状态在生产连接 Dispatcher 后有实质风险，候选不应直接启用。

## 下一步验收建议

1. 保留本轮冻结证据和原评分；默认入口继续关闭。独立调用有效改善文本任务承接，尚不能证明整体版本可替换基线。
2. 新一轮先定义知识解释、带外部数据访问的“写报告”、纯材料摘要之间的范围合同，使用最小对照和独立保留集验证；不按关键字后处理改写 LLM 分支。
3. 将可验证的权限与工作归属作为统一执行边界；新任务的模型标签不应自动授予“自有工作”权限。需要另立版本明确低风险新请求与替别人启动既有讨论工作的权责合同。
4. 生命周期承接单独处理：区分待派发信封更新、运行中补充命令和失败重试状态机；不能依靠一条普通 Task revision 更新就宣称执行层已同步。
5. 对无 Delta 的只读回复和澄清，减少冗余 readiness 输出约束；仍保留完整原提案、模型修订和执行效果分离审计。
6. 正式任务合同评测与历史冻结黄金并列呈现，继续比较历史最佳；不要把新增任务能力的收益或旧合同扣分掩盖真实的 scope leak、授权失败与连续交互缺陷。
