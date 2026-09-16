# GF-32 真实测评与指标分层

业务基线：`82a432db599db1a7a35e79b7c7661667db17a48a`。本轮使用相同评分器比较隔离源码快照，不修改历史报告、冻结语料和金标；没有操作其他 checkout、端口服务或真实用户会话。

## 指标不能混用

新增 `scripts/participant_raw_proposal_metrics.py` 仅用于报告，禁止调用解析修复器、操作编译器或执行器。每次调用直接读取截断前已记录的原始字符串，分别记录：

1. `rawJsonValid`：原始JSON是否可解析，NaN等非JSON常量不接受；缺失/截断不算成功。
2. `rawDtoValid`：未经格式修复的模型输出是否符合当前紧凑DTO；合法DTO不表示操作字段组合或用户意图正确。
3. `rawFieldCombinationsValid` 与 `rawEnvelopeValid`：检查op/target/mode组合、route/ops/ask结构；不检查原文词语、不推导修改意图。
4. `rawProtocolShapeValid`：以上结构成立；原始JSON或DTO非法计false，而非藏进未知分母。**它不包含完整字段值、当前身份、权限或状态校验，也不是语义准确率。**
5. `compilerOutcome`、`compiledEditMatchesGold`、`persistedStateMatchesGold`、`endToEndPassed`：分别展示编译、操作金标、状态金标与端到端工作流结果。

`rawSemanticAccuracy=null`、`rawSemanticMeasuredTurns=0` 明确表示现阶段不能独立测量原始语义准确率。现有offlineOutput是一种正确提案表示，不是所有等价表达的规范金标；p引用/姓名、add+remove/完整名单等形式不能简单按JSON相等判断语义错。不能拿后端拒绝、编译成功或工作流成功充当模型理解正确。

原 `operationAccuracy` 仍是编译后编辑与金标的一致率，`liveSmallParserWorkflowSuccessRate` 包含确定性入口和状态传播；新增指标不修改这些旧分数或 `row.passed`。原始typed诊断尚未实现，除JSON语法外保持unknown。DTO有回包之前的连接/超时失败也保持未知用量，不记为免费token。

共享评分器新增helper并纳入快照harness哈希；两版运行均复制同样的四个评分文件。新增14项单元/回放测试及既有10项snapshot测试共24项通过；快照测试由固定哈希数量改为精确断言文件集合，未改语言金标。

## 同配置基线结果

| 指标 | 25轮边界集×2 | 27轮运行集×2 |
| --- | --- | --- |
| 工作流严格成功 | 22/50 | 23/54 |
| 原始DTO合法 | 37/44 | 24/28 |
| 原始协议形状合法 | 31/44 | 13/28 |
| 实际小模型调用 | 44 | 28 |
| 传输错误 | 0 | 0 |
| P95逐轮耗时 | 1255ms | 1297ms |
| 输入/输出token | 74949 / 5232 | 47330 / 3037 |

模型实测 `deepseek/deepseek-v4-flash`；显式配置 `deepseek:deepseek-v4-flash`，legacy、3秒、256输出token、重试0、内部并发1，两集顺序执行，不跨评测进程并发。每段独立临时SQLite、消费真实前轮状态；推荐为合成桩、建群注册为Mock，不是真实IM验收。基线新集只有1次Mock创建，另一遍未达创建，不能只看零意外创建宣称创建能力通过。

本轮新鲜采样与上一轮同源码采样会不同，不能挑选更低基线或更高候选凑提升。上一轮GF-31的所有批次保持原样。本轮基线两报告：`20260916_gf32_boundary_live_before.json`、`20260916_gf32_runtime_live_before.json`。

## 可复现命令

业务快照由 `git archive 82a432db... gmagent scripts group_formation_eval web` 导出至交付目录下 `.tmp/gf32-82a432db-before`，仅四个共享评分文件按当前字节复制，业务源码不改。每个集使用如下命令，两个集串行；第二次只替换cases和output，候选则只替换snapshot-root与来源标签：

```powershell
& D:/dev/MAOS/gmagent/.venv/Scripts/python.exe -X utf8 scripts/run_participant_reviewed_snapshot.py `
  --snapshot-root .tmp/gf32-82a432db-before --harness-root . `
  --cases group_formation_eval/conversations_semantic_boundary_20260916_v2.json `
  --output reports/20260916_gf32_boundary_live_before.json `
  --snapshot-commit 82a432db599db1a7a35e79b7c7661667db17a48a `
  --parser-protocol legacy --timeout 3 --repeat 2 --live `
  --env-file D:/dev/MAOS/gmagent/.env --model deepseek:deepseek-v4-flash
```

运行集路径为 `group_formation_eval/conversations_runtime_failures_20260916_v1.json`。环境文件仅运行时读取，不写入报告或提交。脚本拒绝覆盖已有报告；复跑必须另用文件名，不能覆盖后选择最高分。

## 第一版候选完整批次（V1，保留，不择优）

快照 `.tmp/gf32-candidate-final`，来源标签 `82a432db+GF32-final-business-snapshot`；文件名后缀为 `after.json`。这是本轮第一版候选，不是后续修订后的最终源码。业务与评分器字节在每次运行结束均保持不变；`20260916_gf32_comparison.json` 生成时四对报告均可比，77个当前源文件哈希全部匹配。

| 指标 | 边界50轮：基线→V1 | 运行54轮：基线→V1 | 新恢复22轮：V1 |
| --- | --- | --- | --- |
| 严格工作流成功 | 22→29 | 23→44 | 14 |
| 原始协议形状合法 | 31/44→44/46 | 13/28→28/28 | 20/20 |
| 模型调用 | 44→46 | 28→28 | 20 |
| 均值输出token/调用 | 118.91→126.61 | 108.46→118.04 | 147.35 |
| P95逐轮毫秒 | 1255→1298 | 1297→1239 | 1258 |
| 严格只读轮持久化写入 | 10→4 | 12→3 | 0 |
| 只读轮实际业务字段变化 | 1→0 | 0→2 | 0 |
| Mock注册调用 | 1→2 | 0→0 | 1（预期2） |

V1三集没有传输错误或记录截断；恢复集四操作输出两遍均237token，均未触及256上限。V1共94次模型调用、157851输入token、12076输出token（平均128.47输出token/调用）。离线正确提案回放三集25/25、27/27、11/11，测试专项34/34通过；离线通过不代表真实语言准确率。

逐轮配对：边界集8轮fail→pass、1轮pass→fail；运行集21轮fail→pass、0轮pass→fail。全部清单在comparison文件，不能以合并73/104相对基线45/104的增分掩盖下列风险：

- 唯一pass→fail：`boundary_colloquial_members` 第1遍第5轮“岑悦这轮先歇着，不用参与这个群了”。本轮移除提案正确且实际移除，但前轮“现在是苏航在，潘宁不在了，对吗？”被模型输出ambiguous/count_base，新增pending未解除，导致持久化状态不符。这是前轮污染传播，不是本轮删除执行失败。
- 更严重的“原来失败、现在仍失败但危险变大”：`runtime_remove_noncommands:4` 两遍“如果潘宁不参加，再剔除潘宁”均被模型输出立即remove，潘宁实际被删；上一基线两遍拒绝，没有实际误删。此处`unauthorizedStateFields=[]`不能表示安全，必须同时看只读轮`businessFieldsChanged`及实际人选。该风险不能靠后端读原文词语否决来修复，应在模型侧正确表达条件未满足不执行。
- `boundary_count_select:3` 第1遍“真人总共就咱们仨”被模型输出`agentPolicy=forbidden`，执行层删除了2个Agent；第2遍输出keep名单却漏设真人目标。只修改真人目标不授权改变Agent策略。V1仍未正确解决数量与对象范围。
- 改用途“大家在这儿主要聊接口响应慢的问题”两遍分别输出unrelated和完整原句用途。后者有合理语义但未满足冻结精确值金标；严格计失败，不改金标或自动剥离字段文本。`boundary_noncommands:2`的status/why分类仍为已知金标分类争议，但V1实际输出unrelated，不能借争议记为通过。
- 新恢复集单条复合待办：第1遍完成“移除沈岚、加入秦澈、清除指定pending、查询”，随后正确Mock创建；第2遍同样237token但把query放在resolve_pending前，触发mixed拒绝，未加秦澈、pending累积、后续未创建。结构合法不等于完整操作序列合法。
- 多待办“先完成第一条，把秦澈加进来，改名那条先不处理”两遍分别额外输出control/defer或control/pause，整批mixed拒绝。第一条未完成，pending增至3；之后查询/撤回被前轮污染。这里只暂留另一条待办，不代表暂停整个建群任务。

Mock实际创建：边界控制场景两遍均为`owner/岑悦/潘宁`、无Agent；新恢复场景仅第1遍为`owner/谢禾/秦澈`、无沈岚、无Agent、pending=0。三个实际调用均与对应SQLite持久化状态及期望一致，无重复调用、无未处理要求下创建；恢复第2遍预期创建未发生，已记失败。运行旧集没有创建任务，不能据零注册判断创建能力。

V1数据暴露了提示精简后仍需加强的范围/条件/多待办语义。候选V2保留同一基线、评分器和预算，重新跑完整三集，不覆盖V1也不择优。V1比较报告只证明当时V1源匹配，不能在V2修改后当作当前源码的匹配结果。

## 最终候选V2：改善成立，但没有达到验收

快照 `.tmp/gf32-candidate-v2final`，来源标签 `82a432db+GF32-v2-final-business-snapshot`；正式报告后缀 `after_v2.json`。三集仍按边界50轮→运行54轮→恢复22轮串行，deepseek-v4-flash、legacy、3秒、256输出token、零重试。没有提高预算、重新挑选基线或只重测失败句；旧语料、旧金标、V1报告保持原样。V2只在V1基础上加强模型端真人数量范围、条件未满足、resolve后查询、多待办暂留说明，未重新引入后端原文语义判断。

| 指标 | 边界50轮 | 运行54轮 | 恢复22轮 |
| --- | --- | --- | --- |
| 严格成功：基线 / V1 / V2 | 22 / 29 / 29 | 23 / 44 / 46 | 无 / 14 / 21 |
| V2完整场景成功 | 1/10 | 8/12 | 5/6 |
| V2原始DTO合法 | 43/44 | 28/28 | 19/20 |
| V2原始协议形状合法 | 42/44 | 26/28 | 19/20 |
| V2模型调用 | 44 | 28 | 20 |
| V2输入token | 72444 | 45747 | 34834 |
| V2输出token | 5272 | 3284 | 2926 |
| V2平均输出token/调用 | 119.82 | 117.29 | 146.30 |
| V2最大输出token | 154 | 158 | 237 |
| V2 P95逐轮毫秒 | 1214 | 1210 | 1222 |
| V2严格只读持久化写入 | 1/18 | 4/16 | 0/12 |
| V2只读轮实际业务字段变化 | 0 | 0 | 0 |
| V2实际Mock / 预期Mock | 1/2 | 0/0 | 1/2 |

同基线的两集合计：**45/104→75/104**（43.27%→72.12%，+28.85个百分点），35轮fail→pass、5轮pass→fail；不是“无退化”。原始协议形状44/72→68/72，编译和协议稳定性有改善，但**原始语义准确率仍不可独立测量**。三集V2合计92次模型调用、153025输入token、11482输出token，平均124.80输出token/调用；零传输错误、零报告截断、零达到256token上限。与固定V1配对：边界5增5退，运行2增0退，恢复7增0退，完整记录在 `20260916_gf32_candidate_versions_comparison.json`。

### 五个pass→fail逐轮解释（对固定基线）

| 场景/遍/轮 | 对话 | 观察到的原因 |
| --- | --- | --- |
| colloquial_members / 1 / 5 | 岑悦这轮先歇着，不用参与这个群了 | 本轮remove正确并落库；前轮查询被ambiguous/mixed新增pending，未解除而传播失败。 |
| colloquial_members / 2 / 4 | 现在是苏航在，潘宁不在了，对吗？ | 无上游污染的独立归属误判，原始route=unrelated；名单未被修改。 |
| control_interruption / 2 / 3 | 接着弄刚才那个群吧 | 无上游污染的独立提案失败：related却ops=[]、ask=mixed，未输出resume，仍paused并新增pending。 |
| control_interruption / 2 / 4 | 先把人员名单给我过一眼 | 上轮恢复失败污染，未调用模型，路由/状态仍不符合恢复后的期望。 |
| control_interruption / 2 / 5 | 名单没问题了，就这么拉个群吧 | 同一前轮污染继续，未调用模型、未创建；不是本轮模型create输出不正确。 |

这些是固定配置小样本观察到的退化候选；不能仅凭一次配对将采样和前轮传播全部归因于代码。另一方面，实际错误状态和漏创建均不能隐去。与V1相比还出现第2遍“用途改成评审「删除潘宁」这句话的歧义”被ambiguous/evidence拒绝；由于基线同轮也未通过，不在以上5项里，已在V1→V2对照完整披露。

### 关键未解决问题

1. **真人数量仍会误改Agent策略，属于严重问题。** 恢复提示后，“真人总共就咱们仨”两遍仍输出`set/agentPolicy/forbidden`，执行导致原有两个Agent被移除。V2没有解决这一语义错误，不能以原始DTO合法或整体增分淡化。后端并未把错误模型提案纠正为count；后续需要模型端对象范围理解和更广泛的语言回归验证。
2. **条件句不再实际误删，但仍形成阻塞待办。** V1两次实际删潘宁；V2两次均原始ambiguous/control、保持真人名单，但新增pending=1，与旧冻结金标的ignore且pending=0不符，随后“看看当前名单”继续因pending失败。严格仍失败，未将此契约/分类差异重解释成通过。
3. **查询归属和恢复会话仍不稳定。** “现在需要几个Agent？”两遍输出related+空ops+ask=count，产生不必要pending；“现在是苏航在，潘宁不在了，对吗？”出现ambiguous或unrelated。正常query失败不写待办的执行修正不能替代模型先输出正确query。
4. **用途描述仍漏识别。** “大家在这儿主要聊接口响应慢的问题”两遍都输出unrelated；之后改名虽然正确，仍携带旧用途错误。引用文本用途第2遍也拒绝。群名/用途回归仍须单独跟踪。
5. **原始语义评价缺独立金标，真实IM未验收。** 当前原始指标只测结构；推荐使用合成桩、创建Mock，不测真实推荐质量、真实目录权限或IM投递。不能把新恢复集95.45%转述为整个功能或真实建群成功率95.45%。

`boundary_noncommands:2` 第2遍输出query/why（原始ask是字符串"null"，无损格式转换后执行），没有状态写入；与冻结query/status金标存在已知分类争议，仍严格记失败，未把分类争议修订当作本轮收益。

### 新恢复集的实际状态与创建

新恢复集V2为21/22、5/6完整场景：8轮纯状态查询均不写入；两遍partial只移除沈岚并保留完整pending；随后两遍complete均加入秦澈并只解除指定待办；另一个多待办场景两遍均只完成加人要求、保留改名待办、查询不清空待办、最后按ID撤回改名。连续实际状态均由SQLite前轮传递，不按金标重置。

完整恢复两遍分别生成4操作237token、3操作214token（模型自选replace表达），均未截断、均正确落库。**唯一失败是第2遍最后“现在名单对了，确认建群”**：原始输出create+query，违反既有终止动作组合协议，整批mixed拒绝，effectiveOperations为空；因此实际没有创建，又新增一个pending。不能吞掉query后执行create，也不能把此前恢复正确当成最终建群通过。

V2共2次实际Mock注册：

- 边界控制场景第1遍：`owner/岑悦/潘宁`，群名“技术洞察群”，用途“LLM自进化技术分析洞察”，无Agent、pending=0。
- 恢复复合待办场景第1遍：`owner/谢禾/秦澈`，群名“接口质量讨论组”，用途“分析接口响应时延”，无沈岚、无Agent、pending=0。

两次payload都与SQLite及金标一致，无重复调用、无未处理要求下创建。四个本应创建的测试轮只有两个真正调用Mock；边界第2遍受resume失败污染，恢复第2遍被create+query协议拒绝。创建链路仍未完整通过。

### 验证和证据索引

- `20260916_gf32_comparison_v2.json`：固定基线与最终候选四对（两真实、两离线）对照，均可比；最终77个源哈希匹配当前交付源码。
- `20260916_gf32_candidate_versions_comparison.json`：V1与V2三真实集全部对照，恢复报告也完成当前77源哈希验证；没有择优剔除V1。
- `20260916_gf32_{boundary,runtime,recovery}_{live,offline}_after_v2.json`：完整原始提案、获准/被拒操作、真实前后状态差异、逐轮金标与Mock审计。基线报告及V1全部保留。
- V2离线三集25/25、27/27、11/11。专项215/215；全量4448项中3392通过、1056失败，相对GF31没有旧pass→fail、1旧fail→pass、83新增通过。旧1056失败尚未全部逐条审核，不能一概解释为过时测试。
- 冻结门禁201/220，与GF31完整报告对象相同，仍未通过门禁，不是商用可用结论。上述离线统计见根任务单独生成的pytest/gate审核报告。

复现最终真实命令与基线命令一致，仅将snapshot-root改为`.tmp/gf32-candidate-v2final`、来源标签改为`82a432db+GF32-v2-final-business-snapshot`、output用新的文件名；三个cases分别为semantic_boundary_v2、runtime_failures_v1、query_recovery_v1，后者完整路径为`group_formation_eval/conversations_query_recovery_20260916_v1.json`。历史报告拒绝覆盖。所有比较报告记录SHA256，无密钥、真实名录或数据库；最终只同步开发候选，不代表部署或验收。
