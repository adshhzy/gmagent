# I1.4 模块边界与契约变更

本轮以 `cbeb976c` 为回退点，分支 `codex/v696-lifecycle-i14-20260917`。
仅显式 `GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i14` 启用行为变更；默认与 i13 控制臂不变。
不新增 LLM 阶段，不修改独立入口或 Observer 主提示词，不操作在线服务。

## 已审查职责

| 模块 | 职责 | 上限 |
|---|---|---:|
| lifecycle_contract/facts_v14.py | 同一执行实例、阶段与修改接收证据的中性投影；revision 不被当作接收能力变化 | 40 |
| lifecycle_contract/prompt_v14.py | 替换运行中交互指引，区分持续限制、内容补充、明确追问和新风险 | 40 |
| intent_v65/collaboration_contract_i14.py | 替换三段强迫阻塞介入的旧指引，投影 typed block index，不判定无人处理 | 75 |
| lifecycle_contract/prompt.py | 在既有首次/修订共同入口选择版本；原 75 行限制审查为 82 行 | 82 |
| intent_v65/action_approval_schema.py | 首次/修订与稀疏 wire 共用审批-可见交互条件；可解析矛盾提案进入 compiler 保留原案 | 75 |
| domain_contracts/approval_interaction.py | 闭集可见动作及审批/交互 Delta 引用覆盖检查 | 30 |
| intent_v65/action_schema_scope.py | 既有能力 Schema 末端接入审批条件；145行，原审查143行 | 150 |
| intent_v65/action_revision_schema.py | 仅 i14 取消修订强制语义值；保留非法执行禁令及空数组 Schema 一致性；155行，原140行 | 160 |
| intent_v65/action_revision_affordances.py | I1.4r1 恢复安全拒绝后的合法可选授权/预览；不决定替代动作，23行 | 30 |
| llm_http_transport.py | 显式 ingest/Task/owner 作用域连接及纯时间遥测；不生成请求内容、重试或业务动作 | 130 |

事实投影不会宣布消息已送达、此前已回答或本轮应静默；不读自然语言关键词，不删/补模型回复。
历史回复仍从既有 recent_interventions/task_interaction_history 取原文，由 Arbiter 判断其关联与新增价值。
新增 update_boundary 不是“已告知”状态，不用后端猜测通知身份。

## 冻结契约差异

I1.4 明确取消 `event_type=block` 且无特定 commitment 就必须 `actionable` 的旧语义强制。
这不是将所有阻塞设为静默：模型仍可选择协调、提醒、等待；既有权限、引用、幂等和动作内部一致性继续校验。
I13/legacy 仍保留旧行为作为对照，旧测试及冻结 blob 不改写。
`tests/i14_contract_isolation_hooks.py` 登记可逆挂钩；剥离后继续校验同一历史 SHA，而非接受新基线。

I14 的 graph/auth/safe-suggestion 修订支路不再固定 `act_now`、`human_coverage=none` 或介入理由；
依旧禁止已拒绝的执行和原有必须等待授权时的执行。条件 Schema 不替模型选择审批。
可解析但不一致的审批提案不被后端补写/删除：由 compiler 记录 NEEDS_REVISION 后交回 LLM。
交互必须非空且对用户可见，关联覆盖审批的全部 Delta；不能借另一个任务的询问通过本任务审批。
已知未改路径：旧显式单句 invoke 被拒绝后，旧 parser 必须 invoke 的语义条件仍可能拒绝替代提案。
本轮不扩大独立入口边界；此失败不得当作成功静默。

连接复用另由 `GM_AGENT_CHAT_CONNECTION_REUSE=1` 启用；两对照臂同期开启，不归因于语义开关。
作用域只存当前异步 Task 与 engine owner，不跨事件循环保存 client，退出/异常/取消负责关闭。
遥测记录连接、TLS、发送、响应头和响应体时间，不记录凭证，不称为 TTFT 或纯模型计算时间。

## 验证边界

离线测试只证明表示、版本隔离和协议行为；真实语义与稳定性须通过独立付费测评。
本轮不将未完成动作算作正确静默，不用“最终模型有效”替代首次结构合法或业务完成。

## I1.4r1 收窄复核

原始 I1.4 真实负向保存在 `reports/I14_SEMANTIC_AUDIT_20260917.md`，不覆盖旧结果。
新版 block 指引和 coverage_facts 替换只适用于 typed block；非 block 原提示词和协作事实逐字保留。
update_boundary 只用于 running；其他阶段除版本标识外与 i13 的事实/阶段指引一致。
首次必要告知恢复明确义务，但告知、重复性、显式追问仍由 LLM 阅读原历史决定。

审批条件仅在 request_approval 可表达时存在；execution.maxItems=0 或动作不可用时不向模型发送无关条件。
修订 Schema 在收窄执行范围后再次清理条件，编译器审批安全校验不受影响。
修复后的 action_revision_schema 为157行，action_approval_schema 为75行，仍在原审查上限内。
新增23行 affordance helper只扩充既有安全拒绝场景的合法选项，不复原旧的强制参与状态。
没有新增自然语言后处理规则、LLM阶段或默认启用开关。
