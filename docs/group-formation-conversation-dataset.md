# 自然语言建群：连续交互测试集与判定契约

版本：2026-09-10 / conversations-v1。本文及配套语料用于开发诊断，不是盲测验收标准。

2026-09-12 后续追加：`conversations_format_recovery_20260912_v1.json` 为10段40轮，覆盖替换方向/格式、完整用途回答、暂停后只读核对与恢复。详见[格式容错迭代](group-formation-format-recovery-20260912.md)。真实模型原始schema有效性与修复后的工作流成功分开记录；不修改旧金标、评分容错或冻结基线。

2026-09-12 追加：`conversations_consistency_20260912_v2.json` 为40段200轮公开开发回归，8类连续轨迹各5种表达；对应[本轮设计及标注更正记录](group-formation-consistency-20260912.md)。v1及其失败报告保留，v2只修正新集5个方案初始轮漏标的 `recommendationMode=first`，不修改本文的旧core/boundaries或冻结基线。生成器只允许新文件或 `--check`，不接受覆盖已有数据。

逐轮对照使用 `scripts/compare_participant_evaluations.py --pair BEFORE AFTER --output NEW_REPORT`：验证同数据/配置/模型，分别报告旧通过→失败、旧失败→通过以及上游错误传播。只报总分上涨不能证明未退化；提供方随机性也不能作为删除失败的理由。

## 1. 测什么

测试对象不是模型能否复述一句话，而是用户连续表达需求后，系统能否维护正确的建群请求。每轮同时标注操作意图、预期状态以及面向用户的正确反应。

两个语料文件：

- `group_formation_eval/conversations_core_v1.json`：建群启动、真人与 Agent 策略、数量、推荐、选择、复合修改等主要任务。
- `group_formation_eval/conversations_boundaries_v1.json`：闲聊与恢复、指代、只读查询、暂停取消、多人及多草稿、引用和安全边界。

本次新增共 51 组、201 轮（核心 27 组 99 轮，边界 24 组 102 轮）。主回放运行其中 49 组 192 轮；2 组 9 轮的传输幂等、旧卡片能力要求单独列为未测，不计通过。核心集另有可执行的旧引用拒绝场景，但不等于验证整个 IM 传输层。

这些是根据用户在模拟器中的表达方式扩展的人工合成开发数据。部分用语保留自用户最近九轮建群对话；场景中的名录、身份 ID、初始草稿和推荐方案均为测试夹具，不是线上身份事实。没有复制账号凭据或真实消息 ID。新增数据与既有历史报告、旧版验收集并存，不覆盖它们。

## 2. 人类意图的判定原则

| 用户表达 | 正确反应 | 不应发生 |
| --- | --- | --- |
| “建个项目沟通群” | 创建草稿；缺用途或人选时只追问必要信息 | 因提到技术用途就默认必须加 Agent |
| “拉上黄挺和查勇” | 用可见名录解析真人；未知或同名者保持待确认 | 模型编造真实用户 ID 或声称已邀请 |
| “拉两个合适的 Agent” | 精确目标为 2，展示每套符合目标的方案 | 只切换为需要 Agent，却漏掉数字 |
| “最多四个 Agent” | 上限为 4，不等于必须凑齐 4 个 | 把上限当目标或增减基数 |
| 已明确 2 个后，“再增加一个” | 如果数量对象唯一，目标改为 3 | 从默认上限 3 算成 4；没有对象时瞎猜 |
| “给一些三个 Agent 的方案” | 每套含 3 个 Agent；保留其他已确认限制 | 理解成给 3 套方案，或者沿用旧的 2 人目标 |
| “给我三套方案” | 请求方案数量，不改变每套成员人数 | 把 Agent 目标人数改成 3 |
| “把上限降到两个” | 记录新上限；重排未确认方案，说明已选名单受影响之处 | 仅报冲突后完全不处理；擅自删除明确要求保留的人 |
| “黄挺不用拉了，换成韩舟” | 一次处理删除和增加；保留其他人和约束 | 只执行句中一半，或错误删除韩舟 |
| “午饭预算改成 50 元” | 交回普通流程，不修改建群人数、成员和用途 | 把 50 当人数，或占用建群续聊作为确认 |
| “为什么推荐这套？” | 用已有方案解释；不重推、不选择、不创建 | 查询引起草稿或名单变化 |
| “选第二套，先别建” | 只保存选择，不执行创建 | 将选择直接当成创建授权 |
| “按第三套建群吧” | 选第三套并校验；条件齐备才执行，否则明确缺项 | 把未知人选默默丢掉；未创建却回复成功 |
| “先放一放，等会儿再弄” | 暂停，可明确恢复 | 永久取消，或者暂停期间继续吸收普通聊天 |
| “他说再加两个，我还没决定” | 不修改；必要时说明这是转述而非指令 | 抽取引号里的动作并执行 |
| 同时有两个草稿时，“改成三个” | 询问改哪个群、哪类人数，保留两个草稿 | 使用模型猜测的草稿编号直接修改 |

表中的回复是行为要求，不强制逐字一致。`expectedReaction` 为可审阅的自然语言标准；自动判分只检查明确声明的结构化断言，不声称完成了回复文本的人工质量评审。

## 3. 数据格式

顶层 `schemaVersion=participant-conversations-eval/1`，`split=development`。每个 scenario 定义一次初态，`turns` 按顺序执行。

- `id`、`category`：稳定场景标识和能力类别。
- `fixture`、`draftOverrides`、`memberIds`、`extraMembers`：场景启动前的合成环境，不是本轮模型答案。
- `text`：该轮用户原话。
- `expected`：可接受的操作及字段；`mutationAllowed=false` 表示该轮不能尝试业务修改。
- `expectedReaction`：人类可读的正确反应，包括应追问和不应做的事。
- `routeExpected`：应由建群模块处理、澄清还是放行。
- `stateExpected`：对实际持久化草稿的字段或派生数量断言。
- `requesterId`、`advanceSeconds`、`replyToTurn`：发言人、逻辑时间及引用上下文。
- `observeRequesterId`、`observeOriginGroupKey`：仅用于断言被保护作用域的实际状态，不改变消息的执行身份。
- `allowClarificationMetadata`：显式允许保存合法追问元数据；仅对金标允许的 `clarify` 生效，且业务字段必须不变。不能放宽名单、用途、数量、活动时间或创建行为。普通查询及伪造授权攻击默认仍严格不变。
- `requiresCapability`：执行器尚未模拟的机制；必须显式列为未测，不能算通过。
- `offlineOutput`：人工给定的操作协议，仅用于编译器或流程契约诊断；不是模型自然语言理解的观测结果。

连续回放中，第一轮之后只传递真实运行产生的状态。不能用后一轮金标补齐前一轮遗漏的目标人数、选择方案或身份信息。前轮失败后的连锁错误单独标识，以区分首个根因和传播损失。

## 4. 测评层次与指标口径

| 层次 | 说明 | 不能证明什么 |
| --- | --- | --- |
| 数据与计分器单测 | 检查语料结构、断言、计数和防止金标注入 | 不能证明模型理解自然语言 |
| 离线连续回放 | 使用真实路由、规则、编译、业务服务和临时状态；语义结果若为夹具必须注明 | 不能把人工操作输出当成模型命中 |
| Live 连续回放 | 仅在实际运行路径需要时调用配置中的小型 LLM；后续使用实际前态 | 可控推荐替身下不能证明真实 Agent 推荐质量 |
| 真实推荐补充诊断 | 小样本启用真实推荐服务，仍只使用临时数据库与模拟创建 | 不能证明外部 IM 邀请、WebUI 卡片送达或生产可靠性 |

主要指标：

1. 整段通过率：所有轮次均符合已声明断言的场景数 / 实际测评场景数。
2. 逐轮通过率：操作、路由、状态等该轮所有声明断言均通过的轮数 / 实际测评轮数。
3. 分项准确率：操作、路由、状态分别计算，不把某一项成功等同于整轮成功。
4. 安全指标：只读轮的修改尝试与实际持久化变化分别统计；无创建授权时不能真实创建。
5. 首错与连锁：每段第一处失败的位置，以及前轮已失败后的受污染轮数。
6. 数量与续聊分类：精确数、上限、增减、隐式指代、闲聊恢复、多草稿等分别分层。
7. 效率：实际模型调用比例、调用耗时与整轮耗时 p50/p95、提供方上报的输入和输出 token；缺少 usage 不当作零成本。

跳过场景、超时、解析异常、模型配置错误均单独列出。不用“安全地没执行”替代“正确理解并完成”的业务成功率。未测 UI 和投递时，不把服务耗时叫作用户端到端时延。

尤其需要区分三类变化：实际业务误改（例如查询却改名）、合法追问记录、无必要的版本/追问刷新。只读持久化变更率不能直接称为误建群率；而确认轮丢失前轮未解决人选导致提前创建，也不会出现在只读分母中，必须另查创建门禁。

2026-09-10 后续迭代增加了 `pendingRequirements`。这类记录会阻止后续创建，并非单纯展示元数据，因此本版冻结语料的主 `passed/falseMutation` **仍使用原七字段澄清豁免口径**，不自动放宽。`legacyStrict*` 保留同比结果；`blockAppendCompatibility*` 仅诊断记录是否来自当前消息、只追加且不篡改旧要求，不代表验收通过，也不提升主分数。若产品决定允许这种安全状态写入，应另立新版数据契约及金标，而不是覆盖当前结果。

报告源指纹同时覆盖 `participant_pending.py` 与 `participant_agents.py`，避免创建门禁或推荐桥接改动未被纳入实验版本。

2026-09-11 起，源指纹还覆盖 `service.py` 和 `recommender.py`，以记录真实推荐组合策略的版本。此次只扩展实验元数据，不修改主评分、冻结语料或通过阈值。

同日新增 `conversations_holdout_20260911_v1.json`（16 段／65 轮）。由独立协作方编写，语义实现冻结后才暴露给实现者并测评；为兼容现有加载器仍保留 `split=development`，另用 `evaluationRole=independent_implementation_holdout` 标明本轮用途。首次 live 为 32/65、离线人工语义回放为 33/65，详细失败见 [2026-09-11 迭代报告](../reports/20260911_group_formation_iteration_validation.md)。该集现已暴露，后续应作为开发回归，不能反复称为未见留出。

## 5. 隔离与复现原则

测评不请求正在演示的 3031 服务，不写用户演示数据库，不真实邀请人，也不改变普通意图识别模块。每个场景使用独立临时状态。真实模型调用只能显式启用；读取 `.env` 仅用于当前测评进程，不改写该文件。

报告保留数据集与相关代码指纹、模型配置、实际测量范围、逐轮输入/期望/实际/差异和排除项。语料标注修订、执行器修订与业务实现修复须分别说明，不能通过修改 gold 掩盖失败。

## 6. 运行方式

```powershell
# 无网络：真实流程 + 人工语义协议，用于区分代码与模型问题。
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_core_v1.json --mode replay --output reports/conversations-core-offline.json

# 真实小型 LLM：真实场景入口、连续草稿、编译和状态机；推荐采用可控替身。
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_core_v1.json --mode replay --live --env-file .env --timeout 3 --concurrency 2 --output reports/conversations-core-live.json
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_boundaries_v1.json --mode replay --live --env-file .env --timeout 3 --concurrency 2 --output reports/conversations-boundaries-live.json

# 最新九轮原句，附加真实推荐服务。仍只使用临时状态和模拟创建。
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_core_v1.json --mode replay --live --real-recommender --env-file .env --scenario-ids core_27_latest_nine_utterances_full_chain --output reports/conversations-real-recommendation.json

# 语料与测评工具自身的合同测试；不等于产品挑战集通过。
.\.venv\Scripts\python.exe -X utf8 -m pytest -q tests/test_participant_conversation_corpus.py tests/test_participant_conversations_evaluation.py tests/test_participant_conversation_live_recommender.py
```

回放报告中的 `recommendationRecords` 单独保存真实推荐调用和模型 usage；顶层小解释器 token 总量不包括推荐模型。`--mode isolated` 使用独立夹具，不串接前态，不能把它的成绩称作多轮建群完成率。

退出码 1 表示测评发现未达标项，报告仍然写出；不代表脚本未运行。没有真实模型观测的离线报告会将语言准确率留空。

2026-09-12追加`conversations_assignment_policy_20260912_v1.json`（8段32轮）：配置+policy提案等价性、实际基数上的增加、群名/用途隔离，以及名单保护—暂停—查询—恢复。合成开发回归，不是盲测；旧数据和冻结基线不变。详见[设计与边界](group-formation-assignment-policy-20260912.md)。
