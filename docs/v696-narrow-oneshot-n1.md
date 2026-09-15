# V6.9.6-N1：独立单次任务窄入口

日期：2026-09-15。基于原始 `fb1451c1ecf4270c7d9c849205a56a458d9febad`，不是 O29 的删减版。
首个冻结实现：`65c78553ec7af72e93663c18ef738cf4ba0eda0a`。

这是隔离候选；默认关闭。不代表生产部署、真实 Agent 执行或 IM 送达验收。
当前服务和原工作区均未替换。真实测评结果以 `reports/NARROW_20260915_*` 为准。
本轮实际测评在 OFF 首个请求等待超过5分钟后终止：1次物理请求、无已接收响应、usage未知，
N1未发起真实调用。不得将离线门禁或历史分数描述为本候选的语义效果。

## 1. 契约和权限边界

原 Observer 常规观察字段不变。在同一次调用的消息结果中，模型可选择原观察对象，
或唯一的新形状 `{"message_index":0,"new_one_shot":{...}}`，二者互斥。
新形状只有 instruction、agent_ref、capability_ids、evidence_message_ids 四字段。

新分支仅用于明确委托、独立新建、单 Agent 可完成的文本创作/翻译/改写/摘要任务。
不按字数或关键词分类。不包括普通知识查询、澄清、主动提醒、需求讨论、工程/文件交付、
多 Agent 编排、同句多个工作、已有工作查询/修订/取消/重试/续作。
那些场景继续输出原观察对象，由原协作链处理。

该分支不是纯布尔判断：模型还提供完整任务说明和目录 Agent 绑定；这是为了允许一次请求交接。
它不输出通用 outcome、participation、readiness、回复文案或生命周期动作。
后端不从 instruction 猜能力、字段或 Agent；仅校验目录精确 ID、能力 ID、可信作者权限、
消息版本、活动状态和可见证据。N1 自动执行仅允许 `auto_authorized` 且请求者有可信决策权；
提及/@Agent 本身不赋予权限。拒绝保留原提案和错误，不伪装为闲聊或成功。

## 2. 原版隔离

原 Action Arbiter Prompt、动作 Schema、调用门槛、上下文组装与恢复代码未修改。
原 Observer Prompt 和输出 Schema 作为 regular 分支完整复用，未改旧字段含义。
61 个旧契约文件有 Git blob 冻结测试。修改的旧文件仅三个应用接入点：

- intent_v65/pipeline.py：选择新增协议、将新请求与常规观察分开传递。
- application/action_orchestrator.py：仅新请求进入新适配器，普通观察走旧代码。
- intent_application_service.py：批内真实提交新任务后，后续尚未提交的推理改为按原消息重新理解。

原指令逐字保留不等于模型行为统计不变：外层新指令和 anyOf 仍会影响模型选择。
因此必须用相同输入、配置和评分的 OFF/N1 配对确认，不能用冻结测试冒充 LLM 无回退。
默认关闭时不采用任何新请求元数据。

## 3. 正规任务持久化与唯一回执

明确 new_one_shot 的固定产品合同是创建 Task 和一次 AgentTask。
Task ID、revision 与 AgentTask.source_task_id/source_task_revision 实际关联。
复用原 Task/AgentTask projector 与 ActionPlan 效果提交，不只保存临时调用信封。

唯一完整 instruction 无损复制到旧 DTO 必需的 title/objective/deliverable；
execution_owner 只绑定已选目录成员。这些是显式契约映射，不是解析中文补填日期、约束或责任人。
派生 observation/plan 独立命名审计，不冒称为原始 Observer 输出。
原 request 保存在 Task、AgentTask、调用记录和响应中。

所有校验、Task、AgentTask、审计和回执在同一个内存事务边界完成，异常恢复前态。
Core 的既有提交事务负责数据库和 Outbox；没有在本模块直接请求外部 Agent 或发送 IM。
同 group/message/version 幂等，重复相同请求不重复创建和回复；冲突请求拒绝。
成功入队后才生成一条固定中文目录实名回执：
“好的，任务已创建并进入待派发队列，将由写作助手处理。”
不宣称 Agent 已接单、执行中或已完成。该成功回执不能用于普通 Task 更新或待审批要求。

## 4. 追问和批次

后续 Observer 使用原有 TaskDelta、ContextLink 与 execution_followup，
原 Action Arbiter 根据真实执行信封决定回复/控制，不由新入口输出生命周期动作。
不额外注入 O 系列 lifecycle.works、pending requirements 或服务动作目录。

重要限制：原版 compatible_update 不一定调用 Arbiter，而且旧执行投影只刷新待派发快照；
运行中变化可能将旧实例标为 suspended/superseded，不保证运行 Agent 热更新。
本轮没有悄悄修改这些旧语义，也不声称所有追问已经完整支持。
任意历史任务的检索、取消/转交的真实执行能力也仍受原接口限制。

批内首次新建成功后，后续消息的初次推理看不到新 Task ID，不能强行绑定。
应用按原 ID/顺序重新理解这些原始消息，并消费真实前轮状态；过期推理保留为
superseded_batch_inference，不执行、不据此合成任务关联。这会增加实际模型请求，须计入成本。
纯常规批次或拒绝的新请求不触发这种刷新。

## 5. 失败策略

严格检查新增 wire 的互斥形状、完整索引、精确能力和当前/历史证据，不做语义输出修补。
批级结构不合法时本批尚未提交效果；原始消息按消息至多一次退回原 fact-only Observer，
不把失败 request 字段伪装成事实。恢复仍失败则留下错误，不忽略消息。
常规消息成功进入原动作链后，原版有界 Arbiter 重试/修订策略保持原样。
当前批级校验失败会重理解原本合法的其他项，额外费用和语义变化风险必须计量。

## 6. 开关和验证

仅在隔离进程设置：

```text
GM_AGENT_INTENT_PIPELINE_VERSION=6.5
GM_AGENT_SEMANTIC_WIRE_VERSION=6.9
GM_AGENT_ACTION_WIRE_VERSION=6.9
GM_AGENT_ONESHOT_ENTRY_VERSION=n1
GM_AGENT_TASK_FORMATION_POLICY=auto_authorized
```

关闭新入口：删除 GM_AGENT_ONESHOT_ENTRY_VERSION 或设为 legacy。
不要设置 O 系列 Observer/Action 协议开关。密钥从本机安全配置注入，不能进入报告或仓库。
N1 暂不支持 V6.9.3 短键 wire，配置错误会明确失败。

离线门禁覆盖原版冻结、类型协议、权限、单来源持久化、回执一致、幂等、批内新状态和拒绝审计。
付费前结果：590 passed，95 个原测试 skip；补充临时SQLite重建/幂等/原Arbiter追问后，
最终593 passed，95 个原测试 skip；不代表语义准确率。
冻结真实验证为 12 个完整会话，OFF/N1 各一轮，官方 DeepSeek Flash 关闭思考，
独立 scorer2.19/contracts2.9；物理请求总上限180、token上限3M，负向或402停止扩量。

## 7. N1.1 成员表示兼容修复（2026-09-15）

首轮真实配对中，旧预设的授权请求人没有显式 actorType。模型目录表示将其识别为 human，
而 N1 校验直接读取原始字段，导致 ONESHOT_EXECUTION_NOT_AUTHORIZED，任务未创建。
N1.1 仅让作者类型检查复用既有 member_actor_type；消息类型、唯一作者匹配、auto_authorized、
决策权、目标 Agent 精确 ID/能力和原子提交检查不变。Prompt、Schema、Arbiter 和金标不变。
这不是由 LLM 授予权限，也不是补写模型动作；旧目录类型兼容不等于真实 IM 身份认证。
旧角色正授权语义保持：decision_authority=false 不否决 requester 的角色授权。

失败记录保留在 reports/NARROW_RESUME_20260915_RESULT.md，不能用重跑覆盖。
新测评继续同一冻结12例，OFF/N1逐对重跑、继承原预算，结果与此前失败分开保存。
旧一句话金标的 ephemeral/invoke_agent 与新产品的 durable Task/AgentTask 存在协议差异；
冻结严格评分必须原样报告，另审实际任务链接、来源、权限及待发送实名回执，不将两种口径混为一谈。

### 本轮验证结论

修复提交fc22518f：617 passed、95个原有skip，另8项评测器离线检查通过。
官方DeepSeek关闭思考的直连配对完成9/12例、每臂15条消息；因旧能力回退门禁停止，剩余3例未测。
五次新文本委托均实际形成关联Task/AgentTask与待发送实名回执；不是外部Agent完成验收。
续改保留同Task与执行封套，并写入新约束和revision2，但没有第二轮受理反馈。
已测旧能力2例中，同期OFF均分92.55、严格2/2、必需机会1/1，N1为82.30、1/2、0/1。
主要差异是无权限用户的明确Agent执行请求未获得授权提醒：Observer服务枚举差异被旧覆盖门禁放大成跳过Arbiter。
该例没有进入新增请求的作者校验，所以不能归因于本次两行兼容修复；但N1整体也未证明保住旧能力。
保留修复和失败证据，不将N1升级为默认入口；不在本轮改写提案、扩大Prompt或修改评分来消除失败。
详细结果见reports/NARROW_N11_20260915_RESULT.md和reports/NARROW_N11_20260915_AUDIT.md。
# N1.2 调度边界补充（2026-09-15，开发候选）

### N1.2.1：恢复调用的错误反馈与原始输出校验

N1.2.2 后续补充：严格恢复实测将未解决消息从 4 条降为 1 条，仍不算通过。
因此在 N1 首轮和恢复两处共用一段 `REFERENCE_CONTRACT`，明确业务实体关联
不是普通聊天回复，不能以人类消息 ID 充当执行实例 ID。它是给 LLM 的通用
字段协议说明，不是按案例的解析规则；原 Observer/Arbiter 文件及动作策略未改，
但 N1 的实际 Prompt 输入已发生这项显式变更。仍严格校验，不删除非法引用。

N1.2 的完整办公室负控中有 4 条结构失败；零公开动作不代表正确静默。
失败主要是把普通消息当成不存在的 candidate/session_execution 引用。
原 N1 的唯一恢复调用没有收到具体错误，又把最终原因汇总为泛化失败。
此外，旧 sparse parser 会过滤 null context link，不能将这种接受称为模型修复。

N1.2.1 复用已有 `build_contract_retry_feedback`，把诊断随原始完整上下文传给
唯一的 fact-only 恢复调用；由 LLM 重新给出完整 Observation。新增小型
`oneshot_entry/recovery.py` 在旧投影前严格校验原始 JSON/Schema，不让非法
链接通过旧宽松归一化。仍未解决时保留详细错误；不删除链接、编造工作或回复，
也不增加恢复次数。原 Prompt 文件未改；恢复请求新增诊断字段，会启用既有
retry instructions，因此不能声称恢复请求的 Prompt 输入逐字不变。

此前失败报告与模型原文只读保留；修复后另开运行目录，不重评分为成功。

N1.1 的实测发现：同一明确 Agent 执行请求被 Observer 标成
`work_execution` 而非 `agent_execution` 时，`fully_covered` 的调用门禁会
跳过 Arbiter；已有 Agent 任务的 `compatible_update` 也会被硬限制为静默。

N1.2 只在 `GM_AGENT_ONESHOT_ENTRY_VERSION=n1` 下启用共享的
`oneshot_entry/action_boundary.py`，不增加模型阶段：

- Observer 的 `agent_handoff` 承诺或 `explicit_agent_handoff` 证据，优先进入原 Arbiter。
- `compatible_update` 必须与真实活跃 Agent 执行的精确工作引用匹配，才开放仲裁。
- 同一边界应用到模型调用前的 Schema：不再强制这些更新只能静默；明确 Agent 执行请求可选择请求人类授权，即使没有结构化 @ 引用。
- 不把 `fully_covered` 或 `work_execution` 改写成其他字段；不生成遗漏动作；仍保留模型选择静默的空间和原执行权限、重复派发、安全校验。

这是对原“旧文件全部逐字不变”隔离合同的显式最小例外：旧 gate 与 schema
各加入 opt-in hook；冻结测试剥离精确 hook 后仍校验原 Git blob，不重置原基线。
其余原 Observer/Arbiter Prompt、契约、投影与校验保持冻结。关闭 N1 时原调用
和 Schema 行为不变。新共享模块不读取自然语言、不掌握执行权限。

原 Arbiter Prompt 仍倾向对兼容更新静默，所以“恢复真实仲裁机会”不等于
“续改必有可见回执”。测评分别报告原始提案、是否实际调用、最终动作、
真实同任务约束/封套和回执；不把保存更新当成外部 Agent 已重新执行。

本轮不部署、不重启其他工作区服务、不调用真实执行 Agent 或投递 IM。

## N1.2.3：响应协议边界（2026-09-15）

上轮真实测评出现HTTP200但无可用响应对象，原适配器在`body.get`抛异常，且未记录响应。
新增`provider_response_protocol.py`仅验证传输封装；`ProviderProtocolError`与模型字段校验的
`StructuredOutputError`分离。空体、非JSON、非对象、缺少消息、错名或多个工具调用均明确拒绝并记录
实际HTTP状态、字节长度/SHA及脱敏摘要；不从普通文本伪造工具调用，不挑选部分动作继续。
字典参数等既有无损表示兼容保留，正常模型指令、语义Schema与决策流程不改。

协议错误复用`run_structured_skill`原有总次数限制，以原请求重试，不追加语义纠错反馈，
不触发fact-only语义恢复。N1原`retry_limit=0`保持一次调用，失败仍明确暴露，不凭空补成功。
成功恢复后保留协议失败次数和usage完整性；缺失或坏型usage不丢弃有效语义，也不计作已知零用量。
原历史失败只读保留，后续测评两臂均使用相同协议修复；不将OFF称为原封不动的历史二进制。

### 实测后的终态调用失败诊断补充

19例双臂实测在冻结提交`399a49d8`完成：38次会话、150条消息、241个真实POST。
其中OFF有3个终态Arbiter错误（2个结构错误、1个多工具协议错误）在原动作层catch后
只记录字符串，遗漏了9次请求/79,472 tokens，并把`call_failed`记为false。
追加的11行诊断hook只复用`merge_revision_meta`合并异常携带的真实调用元数据，
保存`action_call_failure`（phase/type/category/usage_complete/diagnostics），
`record_llm_call`据终态错误设置`callFailed/call_failed`，并提供
`failure_category/failure_phase`。无调用元数据时明确未知，不凭空追加成功或用量。
返回动作、Prompt、调度、重试次数不变；原Arbiter空动作不能再通过调用成功标记掩盖错误。
这是冻结`action_deliberation`文件的显式诊断例外：测试剥离精确hook后仍核验原blob，
不更新旧基线哈希。正常成功包括LLM真实选择静默的行为不变。

最终同范围离线回归777 passed、95原有skip；评测器29项离线检查通过、0外网调用。
仅诊断补丁未重新产生上述真实测评；原日志及分数不追溯改写。N1仍是开发候选，
主动协作同8例召回6/6但准确率6/8；续改回执和执行生命周期问题仍在。
详细分层对照及实测局限见`reports/NARROW_N123_PROTOCOL_20260915_RESULT.md`。

## PC-1：协议兼容与完整提案恢复（2026-09-15）

新增独立的 `gmagent/protocol_compat/`，仅兼容无损表示和协议明确蕴含的冗余缺省，
不改业务 Prompt、Schema、路由、Agent 目标、权限或重试次数。原提案、转换及拒绝记录分开保留；
无法无损解决的问题交回现有 LLM 修订，Observer 与 Action 的恢复现在携带原始完整提案。
同时停止旧入口删除无 ID 关联、猜空关联、清空非空 readiness 的行为，明确披露旧接受策略差异。
`GM_AGENT_PROTOCOL_COMPAT_ENABLED=0` 仅供隔离对照既有路径，不推荐生产使用。

265 条历史输出结构合规 222→226；12 次真实官方 DeepSeek 恢复输入 A/B中，
携带原提案的4次Observer恢复均领域合规，并保留了原任务，但重复阻塞提醒依然不合理。
这是协议层和恢复输入改进，不能称主动协作指标达到历史最佳，也未全量重测连续状态。
详细合同见 [PC-1说明](protocol-compatibility-pc1.md)，效果与局限见
[本轮报告](../reports/PC1_PROTOCOL_COMPAT_RESULT_20260915.md)。未部署、重启或实际执行任务。
