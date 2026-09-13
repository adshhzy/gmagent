# 建群续聊矛盾复核与有界恢复：迭代验证

日期：2026-09-13。**状态：已实现并完成测评的开发候选；全量语义发布门禁未通过，未部署或重启服务。**

本轮在上版`a7b4b3d03c8cdb968d035a41dc3aa71ca6b192b8`基础上修复空unrelated数量续聊、两类无损格式以及未知基数追问。固定错误提案连续回放从4/24变24/24；新增集真实模型71/72、上轮格式集120/120。但八组旧集对照出现33个旧通过轮次本次失败，挑战集57/65→48/65，不能宣称整体无退化或已验收。

## 1. 方案与落地范围

详见[设计说明](../docs/group-formation-semantic-guard-20260913.md)、[当前集成说明](../docs/group-formation-integration-current.md)、[API](../docs/group-formation-api-current.md)、[GF-18工程约束](../docs/group-formation-regression-contracts.md)。

- **数量路由矛盾**：只针对已经requested的唯一、同作用域、近期active草稿，以及模型空unrelated/无ask/无其他ops；完整当前句能证明一个显式Agent数量请求才交原编译器复核。无历史数字、跨群/发起人、条件/转述/否定/群名、复合尾句或创建恢复。纯真人第一次引入Agent不适用此修正。
- **形状不一致**：select单整数数组转整数；replace双单元素字符串数组去包装。保留原schema/提案/修复诊断；仍检查原句编号、实际方案、替换角色及独立创建授权，不补证据或压平ref+label数组。
- **可继续的数量追问**：从已有count_base待办及真实未知基数派生当前revision/requirementId问题；本轮显式总数可本地回答。设置上限、只读查询不解决基数；原纯真人已知零基数重试仍保留，不添加永久exact-only待办类型。

仅修改3个建群领域文件`participant_operations.py`、`participant_quantities.py`、`participant_pending.py`；没有修改Prompt、通用意图、宿主API、前端或数据库schema。Prompt仍1792字符、输出预算256 Token、3秒小解析、0重试；恢复不增加第二次LLM。创建仍是Mock，最终身份/约束/CAS/幂等门禁未降低。

## 2. 测试与固定错误输出对照

| 验证 | 结果 | 证据 |
| --- | --- | --- |
| 新专项 | 68通过 | [JUnit](20260913_semantic_guard_isolated_targeted_final.xml) |
| 专项及关联回归 | 204通过 | [JUnit](20260913_semantic_guard_targeted_final.xml) |
| 开发全量相关后端 | 2555通过、3跳过、0失败 | [JUnit](20260913_semantic_guard_regression_final.xml) |
| 隔离交付全量相关后端 | 2516通过、3跳过、0失败 | [JUnit](20260913_semantic_guard_delivery_pytest.xml) |
| 交付输出预算/异步补充 | 63通过、1跳过 | [JUnit](20260913_semantic_guard_delivery_supplement.xml) |
| Node卡片与状态测试 | 开发与交付各25通过 | `node --test tests/test_participant_formation_ui.mjs tests/test_group_formation_ui_state.mjs` |
| 冻结门禁 | 两目录noRegressions=true，allSuitesPassed=false | [开发](20260913_semantic_guard_gate_final.json)、[交付](20260913_semantic_guard_delivery_gate.json) |
| 新6段24轮离线 | 两目录24/24 | [开发](20260913_semantic_guard_semantic_guard_20260913_v1_offline_final.json)、[交付](20260913_semantic_guard_delivery_offline.json) |

开发/交付39项差来自输出预算测试单独执行，非业务测试丢失；各专项与全量重叠，不相加。3项跳过为真实PostgreSQL未配置；补充1项为排除在交付范围外的实验流式benchmark。

冻结门禁仍98/99、91/93、28/28；原3轮失败分别是core_08数量基数澄清的持久待办/严格只读元数据冲突、boundaries_09条件路由期望差、boundaries_18身份澄清元数据冲突。传输幂等和旧卡片的2个回放场景仍单列跳过，以相关集成测试补充，不算回放通过。旧集、金标、基线和主评分未改。

补充离线集分别通过：挑战65/65、一致性200/200、恢复29/29、格式40/40、配置保护32/32、新集24/24。证据为本目录对应`*_offline_final.json`。

新增[6段24轮数据](../group_formation_eval/conversations_semantic_guard_20260913_v1.json)在旧交付HEAD、未转入新代码前回放同一数据和固定错误提案，旧4/24、新24/24；[逐轮对照](20260913_semantic_guard_new_fixed_output_paired.json)20轮失败→通过、0轮通过→失败。失败包含后续状态传播，不是20个独立修复；这是离线源码/协议回归，不是LLM自然语言准确率。后轮始终消费真实前轮持久状态。

### 中间退化与修正记录

[第一版全量](20260913_semantic_guard_regression.xml)为2537通过、3失败、3跳过：

1. 空unrelated恢复范围覆盖纯真人新引入Agent，破坏旧“拒绝不修改”的保护。现收窄为已requested草稿，旧断言原样通过。
2. 新增base repair字段使原追问的append-only补充诊断不再兼容。现不改持久待办类型，只从真实当前状态派生问题。
3. 把模型的count_base猜测永久限制为exact-only，阻塞已知零基数的合法增量重试。现由原编译器证实真实基数与当前目标后正常释放待办。

原失败报告完整保留；没有改旧测试、加xfail或更改评分放行。新专项编写中曾误把目标超过cap后的`maxAgents`期望为null，已按既有“明确目标允许提高必要cap”契约纠正新测试，不改变旧数据或业务行为，不能算产品修复收益。

## 3. 真实模型结果：不是全部改善

实际模型deepseek/deepseek-v4-flash；与上轮相同配置。广集并发2各1次；恢复、格式、配置保护、新集各3次。最后一行才启用真实只读推荐，2段×3次、并发1；其余推荐为确定性stub。所有创建使用隔离临时SQLite、合成名录和Mock注册器，未访问真实用户会话或通讯录。

| 数据集 | 上轮 | 本轮轮次 | 本轮完整会话 | 轮次P95 |
| --- | --- | --- | --- | --- |
| [核心](20260913_semantic_guard_core_live_final.json) | 93/99 | 92/99 | 22/27 | 1540ms |
| [边界](20260913_semantic_guard_boundaries_live_final.json) | 81/93 | 89/93 | 19/22 | 1248ms |
| [挑战](20260913_semantic_guard_holdout_live_final.json) | 57/65 | 48/65 | 7/16 | 1423ms |
| [连续一致性](20260913_semantic_guard_consistency_live_final.json) | 191/200 | 186/200 | 31/40 | 1292ms |
| [恢复](20260913_semantic_guard_recovery_live_final.json) | 87/87 | 82/87 | 20/21 | 1227ms |
| [格式](20260913_semantic_guard_format_live_final.json) | 115/120 | 120/120 | 30/30 | 1168ms |
| [配置/保护](20260913_semantic_guard_assignment_live_final.json) | 96/96 | 93/96 | 23/24 | 1240ms |
| [本轮24轮×3](20260913_semantic_guard_new_live_final.json) | 无旧live对照 | 71/72 | 17/18 | 1193ms |
| [真实推荐关键链](20260913_semantic_guard_recommendation_live_final.json) | 34/36 | 34/36 | 5/6 | 4931ms |

新集数量关系48/48、路由72/72正确；实际仅33次小解析，输入57267、输出4165 Token，其余39轮不调用模型。原始schema28/33有效，5次格式修复通过，其中1次使用本轮新增replacement_singletons；不能把不调用模型的轮次算作LLM解析成功。唯一失败是“按方案三建群吧”只输出select，漏掉control/create，系统仅选方案没有建群，不能算成功。

本轮最终9份live里没有观测到routeRecovery触发，说明这轮样本未复现符合恢复条件的空unrelated；不能把相关轮次通过全部归因于新guard。guard的直接收益证据来自固定错误提案、专项和同源连续回放。格式集的10次修复也均为既有归一化，120/120是本次运行成绩，不能全部宣称由新代码导致。

真实推荐九句链core_27三次均9/9。仍失败的两轮在core_07第二次重复：上限调到2时额外输出无来源的requested policy，整批拒绝；下一轮目标2合法落库，但上限仍旧值，导致持久状态金标失败。它不是目标数再次阻塞创建的证据。

P95是服务回放整轮（含快路径、存储和等待），不代表WebUI即时受理或卡片可见延迟。真实推荐调用次数包含缓存/brief复用，不能都当模型调用。未测Token为未知，未估算金额。

## 4. 逐轮退化与复跑

[八组对照](20260913_semantic_guard_paired_final.json)的数据/配置/模型/行集/当前源码核验均可比。

| 旧集 | 失败→通过 | 通过→失败 |
| --- | --- | --- |
| 核心 | 2 | 3 |
| 边界 | 9 | 1 |
| 挑战 | 3 | 12 |
| 一致性 | 2 | 7 |
| 恢复 | 0 | 5 |
| 格式 | 5 | 0 |
| 配置保护 | 0 | 3 |
| 真实推荐 | 2 | 2 |

合计23轮改善、33轮旧通过本次失败，包括重复、子集重叠及上游传播。单次随机提案和后续状态差异不能直接证明代码因果，也不能作为忽略退化的理由。发布门禁保持不通过。

对全部旧pass→fail所属完整会话及新集失败会话各复跑3次，不从失败轮重置、不改金标、不替换广集分数：

| 子集 | 会话数×3 | 复跑轮次 |
| --- | --- | --- |
| [核心](20260913_semantic_guard_core_loss_recheck.json) | 2×3 | 19/21 |
| [边界](20260913_semantic_guard_boundaries_loss_recheck.json) | 1×3 | 12/15 |
| [挑战](20260913_semantic_guard_holdout_loss_recheck.json) | 7×3 | 68/87 |
| [一致性](20260913_semantic_guard_consistency_loss_recheck.json) | 3×3 | 41/45 |
| [恢复](20260913_semantic_guard_recovery_loss_recheck.json) | 1×3 | 15/15 |
| [配置保护](20260913_semantic_guard_assignment_loss_recheck.json) | 1×3 | 12/12 |
| [真实推荐上限链](20260913_semantic_guard_recommendation_loss_recheck.json) | 1×3 | 9/9 |
| [新选择创建链](20260913_semantic_guard_new_loss_recheck.json) | 1×3 | 12/12 |

格式旧集没有pass→fail，因此未额外复跑。恢复集原始5轮失败源自一次`he嘉`/额外field非法输出导致后续状态传播；复跑15/15不能抹掉原82/87。挑战复跑仍出现“机器人一个也不要”附加非法count/clear、已明确岗位仍问身份、把“我”写成未经当前证据授权的成员操作、完整查询却空ops，以及创建缺失证据。

## 5. 下一步仍需解决的关键问题

1. **操作提案完整性/多余操作**：合法policy附加count/clear、查询同时ask=query、选方案漏create。当前保护不应删除任意兄弟项或补猜创建权限；下一步需要把最小操作组合、逐操作结构与最终意图覆盖分开约束及评测。
2. **真人消歧与集合保护**：唯一岗位回答仍被澄清、“原有真人都留着”输出全名单后证据失败、“再算我一个”重复生成成员动作。应明确当前发起人/集合保护的可信表示，继续独立验证身份，不用更多例句掩盖执行语义冲突。
3. **复合指令的稳定性**：修改后查询、暂不邀请与流程暂停仍有区别，持续以真实前态和独立只读断言检验。
4. **生产能力不变**：没有真实IM建群/邀请执行器、生产名录、多副本PostgreSQL和完整浏览器端到端验收；本轮不自动加载运行服务。

## 6. 交付与证据边界

开发及隔离交付的37个建群Python文件SHA-256一致。9份最终live全部`sourceUnchangedAtEnd=true`并与开发源码重新核对无差异；8份66文件、真实推荐67文件。交付宿主未混入开发工作区的通用意图/可视化改造；完整开发指纹不冒称等同所有交付宿主文件，交付后端、冻结门禁、新集离线及Node已另测。

同步目标为[GitHub交付分支](https://github.com/adshhzy/gmagent/tree/codex/group-formation-integration-20260911)。上传包括本轮3个领域文件、新专项/数据、必要文档及脱敏证据；不上传.env、数据库、真实会话或其他模块修改，不强推、不合并主干、不部署。首次HTTP/1.1 fetch连接重置，后续普通fetch成功，确认远端仍为a7b4b3d0、无分歧。最终同步提交以实际push及远端核对为准。

推送前限定48个文件，其中39份为本轮测试/回放/对照/复跑及验证证据；常见凭据模式扫描未命中（不是完整安全审计）。原始红测JUnit的pytest堆栈含7处行末空白，按原始失败证据保留，不修改为通过；其余代码、文档、数据及报告独立空白检查。未带入原交付目录的无关release-regression.xml。

## 7. 复跑命令

采用新的输出名保留本轮证据：

```powershell
.venv/Scripts/python.exe -X utf8 -m pytest tests/test_participant_semantic_guard.py -q
.venv/Scripts/python.exe -X utf8 scripts/check_group_formation_regressions.py --output reports/semantic-guard-gate-recheck.json
.venv/Scripts/python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_semantic_guard_20260913_v1.json --output reports/semantic-guard-offline-recheck.json
.venv/Scripts/python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_semantic_guard_20260913_v1.json --live --env-file .env --timeout 3 --concurrency 2 --repeat 3 --output reports/semantic-guard-live-recheck.json
```

最后一条为真实模型网络调用，需要有授权的本地环境；日志和报告不得包含密钥。
