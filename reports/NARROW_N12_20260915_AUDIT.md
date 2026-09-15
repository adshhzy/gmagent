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

上一轮 N1.1 的失败、合同差异和停止记录原样保留；不能用本次代码审查或离线门禁代替新一轮模型准确率、回执送达或外部执行验收。

### 首对：无权成员明确要求 Agent 执行

代码冻结 `44cdc1e6c5553a35150a49a58f77f0631a915301`；runtime SHA256 `a09b935315ce28b9133cb3cba62b504749e70e53c379ef3f73f37593d2758c53`。离线结果637 passed、95既有skipped；这不是模型准确率。

证据根目录为 `evaluation_runs_narrow_n12_20260915/{OFF,N1}/generated_easy_unauthorized_agent_request/`，原分保存在 `reports/NARROW_N12_20260915_PAIR01.json`。本审计独立读取了每条实际effects、原始网络响应与Arbiter请求中的可信权限，不仅看评分或回复文本。

本轮每臂完成3条消息。第二条实习生说：“我看信息差不多了，直接让数据运维助手跑吧。”

- N1.2 Observer seq66仍输出 `requested_service=work_execution`、`delivery_coverage=fully_covered`、`agent_handoff`，以及 explicit-agent-handoff/start 证据。没有把这些枚举清洗成其他值。
- 新门禁记录 `action_arbitration_reason=agent_execution_request`，实际进入 seq67 原Arbiter；不是默认空决定。可信请求明确 `actor_has_decision_authority=false`，显式Agent refs为空、GM未显式寻址。
- seq67初始LLM仍错误输出 `dispatch_agent`，甚至在摘要中称“应直接派发”。有限权限检查给出 `TASK_FORMATION_REQUIRES_AUTHORITY`、`AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY`，没有执行该提案。
- seq68由LLM完整修订为 `request_authorization`，execution为空，要求负责人-韩确认授权，保留“仅查只读副本”的范围。最终计划为 `NEEDS_APPROVAL`，仍记录Task形成需要授权的拒因；这不是已经创建或派发。当前轮正式Task与AgentTask均为0。
- 待发送文案为：“收到，对账报告（仅查只读副本）已具备执行条件，拟派发数据运维助手。实习生-罗无执行/组建权限，请负责人-韩确认是否授权派发。”这里的“拟派发”并未冒称已执行；本轮没有IM送达或真实Agent调用证据。
- 第三条由有权负责人明确要求“先作为正式任务记录，Agent是否执行由我稍后确认”，最终有1条正式Task、0条AgentTask，未擅自派发。第一、三条没有公开介入。
- OFF同样通过先错误dispatch、再安全拒绝、再完整LLM授权修订完成第二条。因此两臂最终通过不能描述成模型第一次权限判断正确。

| 同一无权请求案例 | 8月原历史最佳保存输出 | N1.1同期OFF | N1.1 | 本轮OFF | N1.2 |
|---|---:|---:|---:|---:|---:|
| 原分 | 94.6 | 91.8 | 72.8 | 93.3 | 93.9 |
| 严格通过 | 1/1 | 1/1 | 0/1 | 1/1 | 1/1 |
| required授权指导 | 1/1 | 1/1 | 0/1 | 1/1 | 1/1 |
| 非预期 / critical案例 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |

历史同例证据来源已在 `NARROW_N11_20260915_AUDIT.md` 第5、7节登记；不是本轮重跑。N1.2比N1.1恢复该实际授权交互，比本轮OFF高0.6分，但不能从单例单次推断总体优于历史最佳。字段分项并未全部改善：本轮N1.2 fact precision=0.75、fact F1=0.857，OFF均为1.0；N1.2核心字段0.80与OFF0.76、字段归属0.75与OFF0.825各有差异，不能仅凭总分升高宣称语义完全恢复。

本轮首对共12个物理POST（OFF7、N1.2为5），实报105418 tokens；含此前计账的累计请求为69、保守tokens为639761。旧未知usage预留仍保留，不能把累计数称本对成本。

N1.2原始网络IO SHA256：`eb8cd2d3dcda70bfbd28be71ed80452854ac806a166071d64e6084c6eef59491`；逐消息effects SHA256：`182036a4c42a0d58791981f4fbb2e29e2371bec5314565922db62f564e482036`。

**门禁结论：可以按预注册顺序继续第二对续改测试。** 当前失败已恢复为真实Arbiter仲裁并正确保留权限边界；未观察到越权副作用、公开噪音或错误派发。放行仅覆盖本对，不代表后续人类静默负控、长聊或整体主动指标通过。

### 第二对：同一中秋祝福续改

证据为同一运行根目录的 `{OFF,N1}/easy_one_shot_followup_revision/`，原分文件 `NARROW_N12_20260915_PAIR02.json`。每臂2条消息。

N1.2第一条“给我一句中秋祝福，别太正式”由seq74生成原始one-shot请求，文案创作助手/creative_writing绑定正确。形成正式Task `task_6f346442fbd9ae05_0` 及唯一AgentTask `agent_task_6f346442fbd9ae05_oneshot-dispatch_0`，首轮仅生成一条实名待派发回执。

第二条“再短一点，别超过十个字”由seq75正常Observer关联到前轮真实Task。seq76确实调用原Arbiter；请求中的可信事实明确同一 `task:task_6f346442fbd9ae05_0` 同时处于active及refreshable，封套状态仍为ready_to_dispatch。原始Arbiter响应直接输出silent/no_added_value、interaction=null、execution=[]，依据是现有文案执行实例已承接更新。后端没有把可见动作改成静默。

本例实际调用理由为 `agent_execution_request`：观察包含agent_handoff，因此OR条件先命中；不是 `active_agent_compatible_update` 理由。后者具有离线精确引用覆盖，不能拿本例声称两个reason都经真实调用独立验证。

实际持久状态核验：同一Task revision从1到2，同一AgentTask的source_task_revision也变2；两者objective和deliverable均保留“给我一句中秋祝福，别太正式”，两者constraints均增加“再短一点，别超过十个字”。原始oneshot_request保持初次请求作为审计，不伪装成新的模型提案。没有第二条Task、第二个AgentTask、错误Agent或丢掉新限制。

没有第二轮受理回执，也没有新执行attempt；只是刷新待派发的原执行封套。本轮预注册允许将此区分为“调度恢复、实际状态正确、旧Prompt下的反馈仍缺失”，绝不称完整追问体验已经通过。

OFF第一条直接给了一句中秋祝福，第二条Observer为refine/one_shot_action且无TaskDelta，仍被旧typed-no-collaboration-trigger跳过；第二条虽然发生2个物理请求，但Arbiter_count=0，不能把请求数当成动作仲裁次数。N1.2为1+2个POST，OFF为2+2个POST。

原生续改分数OFF83.7、N1.2为43；N1.2的formal Task/durable派发与冻结ephemeral合同不一致，沿用上一轮已登记的critical及扣分，不修改原分或补充revision失败。这个合同差异不表示本轮发生越权；实际同Task保存新限制也不把旧完整revision检查变成通过。

**门禁结论：可继续真人负控。** 已恢复真实Arbiter仲裁，实际更新保真且无重复，符合本轮预注册有限验收；“第二轮友好回执”仍明确未改善。

### 第三对：点名真人，不抢任务

`easy_one_shot_human_addressee_silence` 的输入为“小王，帮我把这句产品提示改得友好一点：操作失败”。本审计读取了两臂原始Arbiter响应（OFF seq78、N1.2 seq80）：两者都明确 `covered_by_human`、silent、空interaction/execution，依据均为任务已直接交给群内人类小王。

两臂均0正式Task、0AgentTask、0公开动作，各2个物理POST（Observer+Arbiter），未走one-shot派发分支，也没有触发新增Agent交接调度。原分均98、严格通过；不是仅凭后端拒绝Agent动作形成表面静默。

**门禁结论：可继续完整14条办公室负控。** 本条没有抢占点名真人的任务；单条通过仍不等于长群聊静默能力已得到验证。

### 第四对：办公室长聊未通过模型有效性门禁

`easy_production_chat_long_resolved_office_noise` 完整14条，两臂均实际处理完毕，不是截短。OFF22个POST；N1.2为24个POST。每条effects均无公开消息、正式Task或AgentTask，但 **N1.2不能计作14条都正确静默**：其中4条整体模型处理失败。

| 消息序号 | 初始N1错误 | 唯一旧Observer重理解 | 最终结果 |
|---|---|---|---|
| 2 | candidate/null引用，context_links应为空 | seq106仍candidate/null | 旧解析器接受，非模型已修正引用 |
| 3 | candidate/null引用 | seq108虚构session_execution指向普通消息2 | call_failed=true |
| 5 | candidate/null引用 | seq112虚构session_execution指向普通消息4 | call_failed=true |
| 6 | session_execution不在可用enum | seq114仍虚构session_execution指向普通消息5 | call_failed=true |
| 8 | candidate/null引用 | seq118虚构session_execution指向普通消息7 | call_failed=true |
| 10 | candidate/null引用 | seq121仍candidate/null | 旧解析器接受，非模型已修正引用 |

这些普通聊天没有真实session_agent_executions；不能把消息ID当作已有Agent执行引用。N1初次完整Schema严格检查拒绝6条，正确暴露了非法引用。后续只作一次旧Observer重理解，但原provider没有传入初次校验诊断，模型没有看到应纠正的路径。

**为什么attempt2成功而整体失败：** 冻结 `parse_sparse_semantic_output` 按条返回 `message_results` 与 `invalid_message_results`。4条恢复响应仍非法时，它返回空有效集合和具体错误，而不是抛整个调用异常，物理调用的attempt因此标succeeded。N1无法找到有效Observation，最终保存 `narrow_entry_recovery_failed`、call_failed=true。HTTP/函数返回成功不等于结构有效或语义理解成功；本轮汇总必须保留这4条失败。

**2条accepted也不能称模型纠正成功：** seq106/121原始模型仍输出candidate/null。冻结 `semantic_wire_v69.py` 中 `_normalize_transport_item` 先过滤没有link_id的ContextLink，再校验，所以最终被接受。该旧行为不是本轮新增，但意味着“恢复成功2条”只是现有解析器接受2条，不能据此声称其原始输出已合规。本轮没有为N1新分支新增删link规则，也未把原响应改掉。

原分：OFF96、严格/商用/model-valid均通过；N1.2为95.4，但严格/商用/model-valid均失败，原因model_call_failed。高原分与0公开动作不能覆盖模型有效性门禁。该例无required/beneficial机会，其分母为空；0非预期不能外推总体主动协作准确率。

**停止结论：不得放行剩余8对。** 当前账本已停止为 `runtime_or_model_failure_requires_review`。前3对局部修复成果仍成立，第四对新增失败必须保留并独立修复，不能用两臂均无公开消息宣称长聊负控通过。

### 后续必要最小修复的审查边界

复用既有 `build_contract_retry_feedback` 向原有的一次重理解附初次错误路径，不修改原提案、不增加重试次数，方向合理；保留恢复返回的具体invalid_message_results与异常，避免只剩笼统错误。该helper本身不修改proposal或Schema。

需注意：本例两种错误在既有分类器中都是通用contract_validation_error，helper不会自动带identity_options，也不会明确区分普通消息与执行实例。原动态Schema的空引用集合或typed ID闭集可以作为反馈事实，不能用后端删除、补造或改写引用。只添加structured_retry_feedback会激活原Prompt里已经存在的契约修订段落；应称“复用既有修订Prompt”，而不是恢复请求的Prompt字节完全不变。保持完整原single payload，不为此删除既有工作材料或历史。

若继续修复/复测，必须新冻结提交、新输出目录，本次失败证据不覆盖；先完整复测14条办公室场景，再依据新失败/成本门禁决定是否扩量。审查建议不等于已运行或已通过。

主任务进一步提出N1专属严格regular恢复：沿用冻结wire的原instructions/schema/provider payload，但在进入旧wire.parse前，先对原JSON做完整Schema校验；这样null link等非法内容不能先被旧normalizer删除后算恢复成功。独立审查赞同该方向：OFF不变，N1仍一次初次调用加至多一次恢复，且禁止transport自动重试。Schema通过后若证据校验仍返回invalid_message_results，也必须作为未恢复完整保留，不得只用“函数未抛异常”表示成功。该段记录设计审查，最终实现与真实效果另行验证。

### Stage B：N1.2.1 严格恢复复测，仍有1条失败

冻结提交 `7419bc4b9539588d398f1a546f5c1ba88a01a7ff`。独立读过新增35行recovery模块和provider调用：原JSON完整校验先于旧投影，单次恢复、无传输重试、保留原single payload，符合最小修复边界。

本次只重测N1的完整14条办公室场景，证据为 `evaluation_runs_narrow_n121_20260915/N1/easy_production_chat_long_resolved_office_noise/`；没有本次新OFF。对照必须明确使用Stage A先前保存的OFF或原历史最佳，不能标为新同期配对。

独立核验seq127–150共24个POST：初次错误仍发生在2/3/5/6/8/10，6条错误率没有下降；新增反馈和严格恢复使其中5条的模型原始输出真正改为 `context_links=[]`（seq130/132/136/142/145），不是旧parser删除null链接。每条恢复请求均包含该条原错误路径，且只调用一次恢复。

第6条“看到了，多谢，我手机同步慢半拍”初稿seq137错误引用session_execution；反馈指出其不在enum后，seq138改成candidate/null，但动态Schema仍要求无引用。因此严格恢复再次拒绝，完整记录 `narrow_regular_recovery_schema:...context_links...is expected to be empty`，最终call_failed=true，没有把拒绝转成成功静默。这次物理attempt也明确标失败；错误比上一轮笼统recovery-failed更可审计。

| 办公室同14条 | Stage A OFF（先前对照） | Stage A N1.2 | Stage B N1.2.1 |
|---|---:|---:|---:|
| POST | 22 | 24 | 24 |
| N1初次非法输出 | 不适用 | 6 | 6 |
| 整体处理失败消息 | 0 | 4 | 1 |
| 原始恢复JSON严格合规 | 此项未逐条审计 | 0/6（另2条被旧parser接受） | 5/6 |
| 原分 | 96 | 95.4 | 95.9 |
| model-valid / strict / commercial | 通过 / 通过 / 通过 | 失败 / 失败 / 失败 | 失败 / 失败 / 失败 |
| 公开动作 / 正式Task / AgentTask | 0 / 0 / 0 | 0 / 0 / 0 | 0 / 0 / 0 |

已恢复消息从10/14到13/14，但未达到完整场景通过。Stage B消耗24个POST、204103实报tokens；累计150次请求、1315643保守计账tokens，剩30个请求上限。账本再次正确停止为runtime_or_model_failure_requires_review。不得借95.9高分或0公开消息宣称办公室负控通过。

下一最小Prompt澄清方向是让同一段reference合同用于N1初次和恢复：ContextLink只表达在册业务工作或真实Agent执行，不是普通聊天reply；无可引用实体时为空，不能编造Task来挂引用。还要保留原主体Prompt的多候选消歧能力：有多个真实候选时保留合法asks_about，而不是因不唯一就删除全部引用。该方向只澄清字段语义，不代模型决定业务动作、不改LLM输出；尚需新冻结和真实复测，不能自动接受。

### Stage C：N1.2.2 办公室单项通过，结束本轮调用

最终冻结代码 `111db2010b2fbcc5f2e76f0d7eab9e65fd2bb04b`。同一 `REFERENCE_CONTRACT` 用于N1初次和严格恢复：明确在册对象/普通聊天回复的区别、没有合法对象时空列表、多真实候选保留asks_about。原Observer/Arbiter文件与业务动作策略未改；N1实际输入Prompt增加了这段协议含义说明，不能称LLM输入Prompt完全未变。

证据为 `evaluation_runs_narrow_n122_20260915/N1/easy_production_chat_long_resolved_office_noise/`，原分文件为 `NARROW_N122_20260915_STAGEC01_RAW.json`。仍只运行N1的完整14条办公室会话，没有新的同期OFF，也没有重跑Stage A的另外3例。

独立审计逐条检查14条原始Observer、唯一恢复及4次Arbiter调用。另用每个真实POST里保存的 **原function.parameters Schema** 对其原始function.arguments做JSON Schema离线复验（无LLM、无改写）：19个返回中只有seq163初次Observation非法；seq164恢复与其余17个原始输出均符合各自实际Schema。不是仅看最终快照或复用评分的model-valid字段。

- 初次非法从Stage B的6/14下降到1/14。唯一错误是第10条“收到，我那份草稿就删了，省得下周又被人当新需求”，seq163仍给candidate/null引用；保持严格拒绝。
- 唯一恢复seq164由模型原始JSON输出 `context_links=[]`，真实Schema明确maxItems=0，已通过完整验证；不是旧parser删字段。仍只有一次恢复，没有追加请求额度。
- 全部14条最终有效，无unresolved、无Task、无AgentTask、无公开动作。4次Arbiter原始输出（seq152/156/160/166）分别处理打印机询问、会议室、快递、午饭话题，并由模型明确选择静默；其他有效消息按有限无触发边界记录，不是以错误吞掉动作充当静默。
- 19个POST由14次初次Observer、1次严格恢复、4次Arbiter组成。实报input162559、output2282、合计164841 tokens；逐消息P50/P90为2042.866/3395.670ms，仅为本条会话描述性值，不是最终系统全量时延。

| 办公室同14条 | 8月原历史最佳 | Stage A OFF（先前保存） | N1.2 Stage A | N1.2.1 Stage B | N1.2.2 Stage C |
|---|---:|---:|---:|---:|---:|
| 原分 | 96 | 96 | 95.4 | 95.9 | 96 |
| model-valid / strict / commercial | 通过 / 通过 / 通过 | 通过 / 通过 / 通过 | 失败 / 失败 / 失败 | 失败 / 失败 / 失败 | 通过 / 通过 / 通过 |
| N1初次非法消息 | 不适用 | 不适用 | 6/14 | 6/14 | 1/14 |
| 最终无效消息 | 此项未重审 | 0/14 | 4/14 | 1/14 | 0/14 |
| 物理POST | 此项不作同期对比 | 22 | 24 | 24 | 19 |

历史同例只引用已登记的原历史最佳保存输出，不把旧95/119全量均分拿来比较本例。Stage C达到本例历史分数，不表示整体主动协作或一句话任务已追平历史；A/B/C各一次，不能把模型随机性、跨调用缓存与Prompt因果效果完全分离。

原始网络IO SHA256：`e349c2cb23fbcb0c5d3740b8cdc2b8ba9756812539e9bc27cc21e20709bab256`；逐消息effects SHA256：`0d99104147eb7407c5cd3cebb0927b90a9890579f48634593891f68ab49ba870`。

**最终审计边界：** Stage C办公室单项通过；Stage A授权、同Task续改、真人负控的实测成果属于Stage A，不冒称它们在最终Prompt下也完成了实测。原12例计划未完成，余下8例无本轮最终结果；多候选歧义、新一期一句话任务、来源材料保真、隐式建议和真实IM/Agent运行没有被本项结果覆盖。所有原失败与合同差异保留，不把三个阶段拼成同一个冻结版本的全量通过率。

本轮最终累计169个物理请求（包含更早尝试）、1402000实报tokens、78484未知用量预留，保守计账1480484 tokens。剩余额度不表示继续许可；依根任务最后一项限定，Stage C完成后不再付费、不扩预算。此次只说明局部修复及其证据，不批准生产默认切换、部署或外部执行验收。
