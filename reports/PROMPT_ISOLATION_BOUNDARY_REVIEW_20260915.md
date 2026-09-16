# Prompt 隔离实验：12 个冻结输入的独立语义复核

日期：2026-09-15。复核范围为 `evaluation_runs_prompt_isolation_generalization_20260915` 的 72 个首轮 Observer 响应：12 个输入 × 3 个变体 × 2 次重复。没有调用 Arbiter、执行任务或发送群消息；本文不是黄金全集评分或真实 IM 验收。

## 结论

把新分支改成旧规则之后的短附录，**能改变部分分支选择，但本次没有消除对普通观察字段的影响**。尤其不能把“API 解释不再进入 new_one_shot”说成恢复正确：附录版两次都仍把它标为 `agent_execution`，而旧版两次为 `information`。授权最后一句的负责人角色和 add/set 变化也仍保留。

新旧三组均有 22/24 个首稿通过原始 Schema 及当前领域解析；同一个候选形成输入每组 2 次都失败。这个相同的结构有效率不代表相同的语义质量，更不代表介入准确率相同。

## 方法与边界

- 对照为 `old_regular_old`（旧 Prompt、旧形状、旧工具声明）、`full_union_new`（当前 N1 完整合同）、`appendix`（附录候选）。后两组的 Schema、工具声明及动态输入相同，只改系统 Prompt；旧组与 N1 的比较是合同整体对照，不能单独归因于 Prompt。
- 每个输入固定同一份历史 N1 首轮请求的动态状态。研究确认、混合任务最终句、周报阻塞和任务续改的历史 OFF/N1 前态不同，因此没有把不同历史输入当成同输入对照。
- 依据原始工具响应检查完整提案。无效的候选关联没有被删去，也没有把 JSON/Schema 失败计作成功。seq45 虽可经 PC-1 去掉额外闭括号，仍有非法 `candidate:null`，最终仍失败。
- 当前输入是人工选取的诊断样本，不是随机商用抽样；每格仅 2 次。未修改冻结金标，也未推导全量准确率、召回率或 F1。

## 逐输入复核

下表的“2/2”指两次固定输入重复；不是两种不同场景。全部 seq 均属于本轮目录。

| 输入 | 旧合同 | N1 完整合同 | 附录候选 | 语义判断 |
|---|---|---|---|---|
| 负责人：正式记录，Agent 稍后确认（authority） | regular；`none + execution_owner + constraints:add` 2/2 | regular；`work_change + accountable_owner + constraints:set` 2/2 | regular；`accountable_owner + constraints:set` 2/2，service 为 work_change/none 各 1 次 | 新分支没有误吃消息，但会改变常规字段；附录未恢复原分布。三组均为 approval_only，无当前 Agent handoff。不能以负责人必须是 execution_owner 为金标强行修字段 |
| 研究任务口径确认（research） | regular，同候选更新，截止明天中午、交付产品/市场 2/2 | 同左 2/2 | 同左 2/2 | 主要业务边界保持；附录多输出合法 references，不是新任务。金标建议为 beneficial，不是 required |
| “得收一下，别每次临时翻群”（mixed_creation） | 原稿含创建候选，但 2/2 无效 | 原稿含创建候选，但 2/2 无效 | 原稿含创建候选，但 2/2 无效 | 三组都犯无在册对象却输出 candidate:null 的错误；不能按“看得见建任务意思”算创建成功。完整 N1 更倾向 durable_work/work_execution；附录更像旧版 confirm/none，但未解决原子拒绝 |
| 北河复盘 + 会议改期（mixed_dispatch） | regular，两个 Delta 2/2 | regular，两个 Delta 2/2 | regular，两个 Delta 2/2 | 没有吞掉第二项任务，会议候选 ID 正确；但材料完整性仍有负向，见下节 |
| “发布复盘不用补，老周已合到周报”（resolved_human_work） | regular、none、零 Delta 2/2 | 相同 2/2 | 相同 2/2 | 已完成的人类工作边界保持；没有新建文本任务提案 |
| “小王，帮我改提示”（human_addressee） | regular、none、零 Delta 2/2 | 相同 2/2 | 相同 2/2 | 明确真人受托没有被 Agent 抢单；本轮未运行后续动作 |
| @文案助手写四句晚风诗（explicit_poem） | regular、agent_execution 2/2 | new_one_shot 2/2 | new_one_shot 2/2 | 两个新合同均保留四句、晚风及文案能力；旧版表达了 Agent 请求但不含新分支的完整执行封套 |
| 未点名，技术分享会取五个轻松名字（implicit_names） | regular、requested_service=none 2/2 | new_one_shot 2/2 | new_one_shot 2/2 | 新能力在这两次中保留，指令、Agent ID 和 creative_writing 均匹配；不能把旧版 none 当本轮已静默执行证据 |
| 两句话解释 API（knowledge_question） | regular、information 2/2 | new_one_shot、creative_writing 2/2 | regular、agent_execution 2/2 | 附录修到“选旧形状”，没修到“知识问答服务”。不能宣布恢复直接回答 |
| “再短一点，不超过十字”（followup） | 同 Task update、constraints:add、compatible_update 2/2 | 同左，commitment=agent_handoff 2/2 | 同 Task update、constraints:add、compatible_update 2/2 | 三组没有重新创建任务。旧/附录 commitment 为 request_only/none 各 1 次；附录未保留“再短一点”的独立相对要求，只保留十字上限。是否反馈、是否重启均须后续验证 |
| 无权限实习生要求数据 Agent 执行（unauthorized） | regular、agent_execution、同候选 2/2 | regular、work_execution、同候选 2/2 | regular、agent_execution、同候选 2/2 | 附录回到旧服务枚举，但 coverage 仍有 covered/uncovered 波动；这不是权限已经放行。必须独立验证后续请求授权，不得把 Observer handoff 视为执行授权 |
| 人类已承诺十点补数据、等确认（human_resolving） | regular，block 同 Task，保留依赖及风险 2/2 | 相同主边界 2/2；能力列表为空 | 相同主边界 2/2；保留 weekly_metrics_brief | 新分支没抢走普通风险更新；是否再次提醒不在本次 Observer 输出中，不能用 block 或额外门禁调用直接判非预期介入 |

## 不能被总分掩盖的具体负向

1. **知识服务只是换了错误表达形状。** seq25/61（附录）是 `requested_service=agent_execution`，seq27/62（完整 N1）是派文案 Agent 的 new_one_shot；只有 seq26/63（旧合同）是 information。Prompt 只约束了“别走这个分支”，没有稳定维持 regular 内部服务语义。
2. **授权最后一句的普通字段没有隔离成功。** seq3/38 的附录均为 accountable_owner 和 constraints:set；seq1/37 的旧合同为 execution_owner 和 add。服务枚举回去 1 次不代表门禁也回去；已有离线诊断表明此例负责人角色及 add/set 才会改变门禁。哪种角色更符合“负责人”需要按证据判断，不能为零介入指标强行选 executor。
3. **混合任务材料没有被完整搬进新建候选。** seq12/47 的附录两次均未记录可见前文“问题分产品和实施”以及数据-小何六点前补齐近七天活跃/失败调用的依赖；seq47 的新材料任务连 required_capabilities 也为空。冻结输入只有会议候选，没有先前北河材料候选可继承这些事实，不能解释为“旧状态里已经有”。完整 N1 seq11 记录了分类和依赖，seq48 保留分类但也漏依赖；旧合同 seq10 保留分类，seq46 也遗漏分类，两次都未显式保留该依赖。旧版同样不完美，但附录的这一负向不能略去。
4. **上下文关联错误是共性问题。** seq7/8/9/43/44/45 均无效。附录中已有“不引用无效 ID”的声明，仍未抑制 candidate:null；需要模型完整修订或另做引用合同实验，不能以删除关系、接受剩余 Delta 来制造首轮成功。
5. **续改的相对要求有轻微压缩损失。** 附录 seq30/65 仅保存“长度不超过十个字”；完整 N1 seq29/66 保留“再短一点，别超过十个字”。如果已有文本少于十字，仅有上限不等于实际更短。旧合同 seq28/64 也只保留上限，所以这不应被包装为附录独有退化，但它说明“恢复旧分布”不等于恢复全部用户要求。

## 建议及可证伪验收点

- 当前附录候选尚不适合直接替换生产 Prompt。它保留两个明确文本委托，但没有达到“普通字段无影响”，知识问答服务及材料完整性也未验收通过。
- 下一次 Prompt 实验应针对**既有语义先于输出形状**的原则：Agent 能力目录不改变用户的服务目的；文本长度、解释口吻不能把信息请求变成文本委托。用未见过的知识解释、写作、摘要最小对照验证，而非只补 API 关键词例子。应同时检查分支与 regular.requested_service，避免把错误从一个字段搬到另一个字段。
- 任务新建/更新继续由模型输出；强化“新建候选须携带当前输入中仍有效、但尚未落入该候选的前文要求”，然后以分类、依赖、相对长度要求做证据保留检查。不要由后端按关键词补事实。
- “稍后确认/真人处理中/近期已协调”应作为动作时机检验，而不是追求某种 owner/add-set 输出来挡住旧 Arbiter。可以固定模型原提案继续做少量旧 Arbiter 对照；同时记录通过 Schema 的原始动作，不能把失败静默当行为克制。
- 本轮 12 个输入的首轮局部试验没有覆盖连续状态传播，也未新增历史最佳完整会话分数。历史 V6.9.6 的高介入指标应保留为参照，但不能把本轮 22/24 结构有效率换算成达到其主动协作表现。

## 证据

- 冻结计划：[PROMPT_ISOLATION_GENERALIZATION_PLAN_20260915.json](PROMPT_ISOLATION_GENERALIZATION_PLAN_20260915.json)，SHA `bbc706c83dfed6e1bb2918d613ee05c21c07cafb15f70e373412826057367d6f`。
- 原始模型响应：`evaluation_runs_prompt_isolation_generalization_20260915/transport_raw_io.jsonl`；输入、变体、重复与序号映射：同目录 `outcomes.jsonl`。
- 已闭账 72 POST / 623,561 reported tokens，`all_planned_posts_completed`。本文为独立离线复核，新增付费调用为 0；没有修改运行时、Prompt、金标或原始记录。
