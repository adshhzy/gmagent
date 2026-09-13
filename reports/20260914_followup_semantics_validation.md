# 自然语言建群迭代验证：当前追问绑定与暂停理由（2026-09-14）

## 结论与交付级别

本轮完成三项有界修复，但**最终真实 LLM 全量回放没有整体提升，不能通过候选升级或商用验收**。交付为保留失败证据的开发候选，不切换 legacy 默认协议，不部署、不重启模拟器，也不改变通用意图识别。

开发工作区与上轮相同四套旧集相比，最终 legacy 为 **753/843（89.32%）**，上轮 754/843（89.44%）；typed_repair 为 **781/843（92.65%）**，上轮 787/843（93.36%）。整段对话通过率也下降。不能用新增单测通过或中间 v2 的较好结果抵消最终逐轮退化。交付工作树另完成最终工程测试及新增集真实LLM对照；开发与交付的范围差异见下文，不能把开发全量分数当成整个交付checkout的端到端验收。

代码基线：`ab7de1d488b2f3c5ed58e6789368d53b6c7fc35a`。交付目标为 [codex/group-formation-integration-20260911](https://github.com/adshhzy/gmagent/tree/codex/group-formation-integration-20260911)。同步代码不等于上线或验收通过。

## 本轮实现

1. **当前身份答案绑定**：将“季晨要测试的，名单里那个季晨-测试”等完整答案与当前问题 revision、未消歧引用及当前群名录联合校验。只有唯一、近期、同作用域活跃草稿才能恢复模型错误的 replace 或空 ambiguous/identity 提案。它解决已请求的同名选择，不替换其他确认成员，不猜身份，不借历史确认自动建群。
2. **事务内复验**：保存时重新推导绑定；即便内部调用没有传可选 expectedRevision，旧问题或已变化的名录也不能覆盖新状态，返回既有 `draft_revision_conflict`。同一消息仍按既有幂等回执处理。
3. **暂停理由与发起人限定语**：“先别建，我还要核对”中，只有存在独立合法 pause 提案，才把完整的核对理由视为非执行信息；真正的“查看名单”仍是查询。最终 v3 另修复“真人最多两位，包括我”被模型表达为 add(owner) 时重复追加发起人引用的问题，已存在的发起人不再写入第二份 references，上限与名单保持不同字段。

新增 `participant_followup_bindings.py`，修改操作编译与保存校验；不修改提示词、schema、模型、输出预算、默认协议、API端点、数据库结构、卡片或通用意图模块。原始模型提案与有效操作分别保留。恢复语法有限，不能宣称任意自然语言都被覆盖。

设计/API/集成细节分别见 [设计说明](../docs/group-formation-followup-bindings-20260914.md)、[API参考](../docs/group-formation-api-current.md)、[集成手册](../docs/group-formation-integration-current.md)。新增工程约束为 [GF-21](../docs/group-formation-regression-contracts.md)。

## 数据、隔离和测评口径

- 新增 [8段38轮连续交互](../group_formation_eval/conversations_followup_semantics_20260914_v1.json)：两名同名人逐个消歧、岗位答案、插入闲聊、暂停/核对/恢复、条件句、群名包含选择语句等。
- 新增集是公开开发集；旧 holdout 也已被开发使用，均不是盲测。旧金标和冻结基线没有改写；新增集从建立对照到最终 v3 也保持不变。
- 每轮消费真实前轮 SQLite 状态，检查持久化名单、references、用途、群名、数量与待办，不按金标重置下一轮。
- 六套集每协议执行 87 个独立场景、各重复3次，共261段执行、1071轮。1071轮不是1071个独立样本；失败可能沿状态链传播，配对重复也仍含随机性。
- 小解析器调用真实已配置 DeepSeek，观察到 provider=`deepseek`、model=`deepseek-v4-flash`。每跑批并发2，两个协议并行时最高4；timeout=3秒、每次最多256输出token、传输retry_limit=0，typed_repair 最多两次语义调用。默认仍为 legacy。
- 推荐器为 stub，创建为 mock，数据库为每场景临时 SQLite。未使用生产通讯录、真实会话、真实邀请或真实IM建群。没有重启/操作其他 checkout 或端口服务。

### 测评命令错误及不可比批次

本轮最初错误传入 `--model deepseek-v4-flash`。本地路由把该不带供应商前缀的配置值送往其他通道，而不是已配置 DeepSeek。该错误属于测评执行问题，不是 DeepSeek 语言能力或可靠性结论。

保留 `new_before_legacy_v1.json` 和 `new_before_typed_v1.json`：各45次失败调用，合计90次；分别43次/40次超时，其余为供应商错误，无有效输出和用量证据。不能把未知费用记成零，也不能用错误批次的48/114当修复前准确率。

修正为省略 --model 使用既有配置后，先做 provider canary，再在未修改的 ab7de1d4 交付代码上重新得到 `new_before_*_v2.json`。若显式传模型，应使用本项目完整值 `deepseek:deepseek-v4-flash`。未修改 .env 或通用路由来掩盖命令错误。

## 离线与工程测试

|证据|结果|解释|
|---|---|---|
|最终交付 `delivery_pytest_v3.xml`|2664通过，3跳过|全部 participant、group_formation、group_provisioning 测试文件|
|最终交付 `delivery_supplement_v3.xml`|63通过，1跳过|structured_output_token_budget、async_processing|
|最终新增单测 `targeted_v3.xml`|56通过|含真实持久化、幂等、事务、身份/来源负例、发起人引用|
|最终局部补充 `supplement_v3.xml`|101通过|与上述选择有重叠，不可累加|
|Node 两个建群 UI 状态测试文件|25通过|状态单测，非浏览器视觉或真实端到端测试|
|新增集离线 `new_offline_v3.json`|38/38|注入模型提案，不是 LLM 准确率|
|最终主工作区及交付 `gate_v3.json / delivery_gate_v3.json`|noRegressions=true；allSuitesPassed=false|没有新增冻结离线失败，但严格门禁仍不全通过|

冻结旧集仍保留3项失败：core_08 第2轮（上限/实际数量问题附带待办与旧严格只读约定冲突）、boundaries_09 第2轮（条件句 fallback/clarify 路由差异）、boundaries_18 第2轮（歧义代词待办与旧严格只读约定冲突）。回放器仍跳过 transport_message_idempotency、stale_card_revision_guard 两种能力；相关集成测试独立覆盖不代表被跳过回放已通过。

保留红灯证据：初始 `red.xml` 为14失败、28通过，其中1项是本轮新测试对待办结构的错误设置，修正为检查真实 identity pending references；因此不是“修复14个产品缺陷”。随后 `requester_red.xml` 为7失败、4通过、45 deselected，最终56项通过。主工作区早期 `regression_v1.xml` 为2708通过、3跳过、2258 deselected，产生于最终发起人修复之前，不冒充最终全量结果。测试选择有重叠，所有跳过均不算通过。

## 最终真实 LLM 对照（开发工作区，严格逐轮得分）

以下只使用最终 **v3**；中间 v2 原报告保留，但不作为最终源码的成绩。新集 before 为本轮有效 v2 基线，其他五集 before 为上一轮 `20260913_field_constraints_*_v3.json`，fields 对应上轮 new。

|数据集|每协议轮数|legacy 修复前 → 最终|typed_repair 修复前 → 最终|legacy 完整对话前 → 后|typed 完整对话前 → 后|
|---|---:|---:|---:|---:|---:|
|本轮追问 new|114|105 → 103|109 → 109|18 → 19 /24|20 → 20 /24|
|core|297|275 → 277|277 → 281|68 → 68 /81|69 → 71 /81|
|holdout（已暴露）|195|164 → 164|178 → 171|34 → 33 /48|39 → 32 /48|
|boundaries|279|260 → 255|260 → 258|52 → 49 /66|53 → 50 /66|
|前轮 safety|72|55 → 57|72 → 71|13 → 12 /18|18 → 17 /18|
|前轮 fields|114|111 → 110|114 → 114|23 → 22 /24|24 → 24 /24|

- 同口径旧四集：legacy 754 → 753/843，完整167 → 162/213；typed 787 → 781/843，完整179 → 170/213。
- 五套旧集含 fields：legacy 865 → 863/957，完整190 → 184/237；typed 901 → 895/957，完整203 → 194/237。
- 六集合计：legacy 970 → 966/1071，完整208 → 203/261；typed 1010 → 1004/1071，完整223 → 214/261。
- [legacy配对](20260914_followup_semantics_paired_legacy_v3.json)：61条 fail→pass、**65条 pass→fail**；[typed配对](20260914_followup_semantics_paired_typed_v3.json)：33条 fail→pass、**39条 pass→fail**。这些是逐场景/轮次/重复的观察，不是去重后的独立根因数量。
- 所有配对 comparable=true，最终报告的71文件源码指纹与测评所在的开发工作区源码一致，不代表整个交付checkout一致。相同失败的签名变化也保留在 changedKnownFailures。随机性和前轮污染需要继续分析，但不能据此将 pass→fail 隐藏或宣称无退化。

[legacy商用候选检查](20260914_followup_semantics_commercial_legacy_v3.json)与[typed商用候选检查](20260914_followup_semantics_commercial_typed_v3.json)均为 candidatePromotionPassed=false、commercialAcceptancePassed=false。现有98%逐轮、95%完整/稳定对话、99%首轮格式有效、P95≤2500ms、至少100独立场景及Wilson下界等是**拟定工程阈值，未获客户正式签字**。冻结严格清洁、逐轮无退化、样本量、稳定成功率和部分单集质量等门禁未满足，不能仅凭时延线内通过验收。

### 交付工作树的独立验证与证据边界

提交前的[源码核对](20260914_followup_semantics_delivery_source_audit_v3.json)发现：开发回放记录的71个文件中54个与交付一致，全部被记录的 `gmagent/group_formation/` 文件一致；另外17个通用 API/core_service/scenarios 文件不同。本轮只提交建群相关改动，不把开发工作区的这些其他修改带入。上述开发全量回放因此只能证明开发环境下建群小解析工作流，不是整个交付checkout的完整源码验收。交付的2664项工程测试是在交付工作树执行，未混用此来源。

为补齐本轮修复的实际交付证据，又在交付工作树以相同模型配置、并发、重复次数补跑8段38轮新增集，每协议114轮，并与此前在同一交付工作树保存的有效基线比较：

|协议|修复前 → 交付最终通过轮数|完整对话|fail→pass / pass→fail|工作流P95 ms|
|---|---:|---:|---:|---:|
|legacy|105 → 106/114|18 → 18/24|5 / 4|1124.769|
|typed_repair|109 → 109/114|20 → 20/24|0 / 0|1129.054|

见 [交付legacy配对](20260914_followup_semantics_delivery_paired_legacy_v3.json)、[交付typed配对](20260914_followup_semantics_delivery_paired_typed_v3.json)。两份均 comparable=true、交付当前源码指纹71/71一致。该补跑不与开发工作区六套结果合并，不择优替换其中new行，也不是新的独立盲测集。legacy仍有4条逐轮退化，typed未提高；身份回答的其他错误提案形状、暂停遗漏和条件句契约仍有失败。

交付补跑legacy 37次调用、67256输入/4152输出token；typed 39次调用、103982输入/4565输出token，调用用量均可见，无供应商错误。两者都未观察到越权持久化或意外mock创建；仍未测真实IM。没有在交付环境重跑其余五套真实LLM集，此项明确保留为未测，不能用开发侧来源不一致的报告盖章。

## 失败归因及发布阻断项

1. **选择现有方案仍可能被编译成重新推荐。** 最终 legacy core_20 第3轮 repeat1：“还是换成第一套吧，先不建”。模型给出 recommend(first)+pause，实际改写 agentRecommendation/agentRequest，而不是单纯选择已存在方案。记录 unauthorizedStateFields 为这两个业务字段。这不是仅诊断元数据差异，是尚未修复的业务语义问题，阻断升级。
2. **历史名单描述仍可能被误作本轮添加权限。** 最终 typed core_25 第4轮 repeat2：“按刚才加了何嘉的新名单建群”出现多余 add+create。此轮没有观察到额外真人落库，unauthorizedStateFields为空，但严格 over_edit/操作错误仍保留，不能算正确解析。
3. **多意图完整性与格式稳定性不足。** 例如保护名单+暂停时模型可能完全漏掉 pause；本轮只校验已存在的合法暂停，不凭理由臆造漏掉的动作。数量、Agent退出、暂停恢复、保留/移除混合表达仍有失败，且可能污染后续整段流程。
4. **待办持久化与旧严格只读契约的欠账仍在。** 最终 strict unauthorizedPersistedMutationTurns 为 legacy core=3、boundaries=3；typed core=0、boundaries=3。最终 falseMutationOrOverEditTurns 为 legacy core=4、boundaries=3；typed core=1、boundaries=3；其他集均为0。其中包含上面的实际推荐改写，不能全部解释成允许的待办元数据。
5. **条件句回复契约需单独评审。** 本轮“如果选季晨-测试会怎么样”金标要求 ignore/fallback，模型有时生成只读 query/clarify。无修改是底线，但是否应回答解释是产品契约问题。本轮保留原金标和失败，没有为了提分放宽。
6. **供应商错误也计入最终体验失败。** 最终 boundaries 每协议各2轮 provider_error、用量不可见；其他最终集用量观测覆盖100%。没有将这些轮删出分母或当作零成本。

最终所有集 unexpectedCreationTurns=0，但这是 mock 创建环境的观察，不是实际邀请/生产安全认证。v2 曾暴露“包括我”重复引用，已用真实 SQLite 红绿测试修复；最终真实回放并不保证每次都重新生成同样模型提案，core_12 的其他解析失败仍保留，不能说该场景所有真实轮都通过。

## 性能与成本

最终小解析器**工作流全轮**P95如下，包含不调用LLM的快路径，使用原回放报告的线性分位数；不代表纯LLM耗时、首条受理消息或推荐卡片端到端时延。商用检查使用 nearest-rank，数值略有不同，不能混用或平均P95。

|数据集|legacy P95 ms|typed_repair P95 ms|
|---|---:|---:|
|new|1178.031|1227.259|
|core|1441.758|1786.208|
|holdout|1323.542|2098.874|
|boundaries|1450.506|1548.360|
|safety|1423.120|2416.037|
|fields|1449.492|1255.822|

最终六集 legacy 753次调用，**已观测**1,330,741输入/92,086输出token；typed 805次调用，**已观测**2,107,099输入/94,788输出token（49轮重读）。boundaries 两协议分别覆盖202/204、207/209次用量，缺失部分不能记成零；上述不是完整账单。typed 已观测输入比legacy高约58.3%，不能称为低消耗突破。

新集 typed 调用40→39、输入107002→104089、输出4574→4519，工作流P95 1405.710→1227.259ms，但得分109/114未提升；其他集并非一律更快，safety typed尾时延上升。该测量含供应商/并发随机影响，不作纯代码因果性能结论。货币费用、生产QPS、排队、真实推荐质量和真实卡片体验未测。

## 复现与证据选择

从交付工作树执行，Python需安装项目依赖。真实LLM命令会产生调用费用，只可在获授权的测试环境使用；省略 --model 采用已配置的完整供应商路由。

```powershell
python scripts/check_group_formation_regressions.py --output reports/local_followup_gate.json
$files = @(rg --files tests -g 'test_participant*.py' -g 'test_group_formation*.py' -g 'test_group_provisioning*.py')
python -m pytest $files -q
python -m pytest tests/test_structured_output_token_budget.py tests/test_async_processing.py -q
node --test tests/test_group_formation_ui_state.mjs tests/test_participant_formation_ui.mjs
python scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_followup_semantics_20260914_v1.json --mode replay --output reports/local_followup_offline.json
python scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_followup_semantics_20260914_v1.json --mode replay --live --env-file .env --parser-protocol legacy --timeout 3 --concurrency 2 --repeat 3 --output reports/local_followup_legacy.json
```

typed对照将 parser-protocol 改为 typed_repair，旧集按表替换 cases。使用现有 compare_participant_evaluations.py（--pair、--verify-current）核对前后源码/配置/场景，用 evaluate_participant_commercial.py 同时输入最终报告、配对及冻结门禁。不要覆盖已提交报告或自动接受新基线。

`20260914_followup_semantics_*` 中错误前置批次、红灯XML、中间v2和最终v3全部保留；最终结论只对应v3。测试报告为合成样例与诊断，不含密钥、数据库或生产名录。原始失败XML含pytest输出空白，不为美化diff而改写原始证据。

## 下一轮优先顺序

先将“选择现有方案 / 重新推荐”“历史名单事实 / 本轮新动作权限”作为独立的语义执行一致性约束，新增真实前轮状态红灯测试，再检查模型提案与执行字段是否一致。随后按未受前轮污染的首个失败定位数量、暂停遗漏、schema错误；复测完整对话和逐轮配对，不再仅追求总分。条件句/待办的金标变更须另行记录设计理由和评审，不自动放宽。只有严格门禁、无逐轮退化及足够独立盲测证据一起满足，才讨论默认协议升级和真实IM验收。
