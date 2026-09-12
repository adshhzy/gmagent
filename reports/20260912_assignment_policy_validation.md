# 建群配置请求与名单保护：迭代验证

日期：2026-09-12。**状态：完成代码修正和测评的开发候选，未通过全量语义发布门禁，不是已部署版本。**

本轮修复“拉两个合适的Agent”多输出一个合法需求标记就被拒绝，以及“名单先留着”被误当查看请求从而抹掉暂停的问题。新增32轮集最终真实模型3次复跑96/96，连续一致性集188/200→191/200；但边界集83/93→81/93，真实推荐仍34/36。七组旧集逐轮对照发现27个旧通过轮次本次失败，不能宣布无退化或全量验收通过。

## 1. 实现范围及根因

本轮业务修改仅`participant_operations.py`，没有调整Prompt、路由模块、通用意图、前端或公共API。

- **合法提案等价性**：原文的直接“拉/安排Agent”请求可为policy提供依据。`count/agent/exact/2`与额外带同源`set/agentPolicy/requested`的提案应产生一致结果，顺序不敏感；非法兄弟操作仍整批拒绝。
- **不把话题当成员**：`参加Agent培训`中的“参加”不能被当成“加Agent”。数字、主体、上限/目标/增量继续独立验证。
- **保护不是查看**：唯一完整的“名单先留着/不动/保持不变”可将空值`query/status`或`count/keep`归一化为名单保护。不能仅凭query标签抹掉暂停；有真实查看/解释依据时，仍保留只读核对行为。
- **证据覆盖与原子性**：宽证据中只有明确个人核对意愿、同批独立且校验通过的暂停可被合并理解，其他尾句不丢弃。名单保护与删人、重新推荐/选择Agent、改变Agent需求策略冲突时拒绝。真人限定不能为Agent的keep提供依据，数值value不能借历史补齐。
- **控制否定不丢失**：模型仅引用“暂停建群”时，仍检查原句是否是“不要暂停建群”；恢复同理。条件/转述不能通过忽略control获得执行权限。

Prompt保持1792字符、输出预算256 Token、小解析超时3秒、重试0；不增加第二次LLM调用。API无迁移；可选诊断增加`roster_status_to_protection`、`roster_count_keep_to_protection`。原始提案和归一化后语义分别保留。

详见[设计说明](../docs/group-formation-assignment-policy-20260912.md)、[集成手册](../docs/group-formation-integration-current.md)、[API参考](../docs/group-formation-api-current.md)、[GF-17约束](../docs/group-formation-regression-contracts.md)。

## 2. 测试、离线门禁与数据

新增[55个专项测试](../tests/test_participant_assignment_policy_consistency.py)，覆盖提案顺序、合法操作与非法兄弟项、条件/否定/转述/群名、完整名单保护与Agent修改冲突，以及真实interpreter—SQLite—CAS的连续数量、查询和暂停恢复。

新增[8段32轮数据](../group_formation_eval/conversations_assignment_policy_20260912_v1.json)：4段配置—增加—查询—改名，4段名单保护—暂停—查询—恢复。金标由契约人工定义，后轮消费真实前轮状态；纯合成开发集，不是盲测。旧数据/冻结金标/失败基线未修改，评测器主评分未修改。

| 验证 | 结果 | 证据 |
| --- | --- | --- |
| 开发目录最终后端回归 | 2487通过、3跳过、0失败 | [JUnit](20260912_assignment_policy_regression_final.xml) |
| 隔离交付目录最终后端回归 | 2448通过、3跳过、0失败 | [JUnit](20260912_assignment_policy_delivery_pytest.xml) |
| 交付输出预算/异步补充 | 63通过、1跳过 | [JUnit](20260912_assignment_policy_delivery_supplement.xml) |
| 最终55项专项 | 55/55 | [JUnit](20260912_assignment_policy_targeted_final.xml) |
| Node卡片/状态 | 开发及交付均25通过 | `node --test tests/test_participant_formation_ui.mjs tests/test_group_formation_ui_state.mjs` |
| 冻结门禁 | noRegressions=true，allSuitesPassed=false | [开发](20260912_assignment_policy_gate_final.json)、[交付](20260912_assignment_policy_delivery_gate.json) |
| 新32轮离线 | 32/32 | [开发](20260912_assignment_policy_assignment_policy_20260912_v1_offline_final.json)、[交付](20260912_assignment_policy_delivery_offline.json) |
| 既有挑战集离线 | 65/65 | [报告](20260912_assignment_policy_holdout_20260911_v1_offline_final.json) |
| 既有一致性集离线 | 200/200 | [报告](20260912_assignment_policy_consistency_20260912_v2_offline_final.json) |
| 既有恢复集离线 | 29/29 | [报告](20260912_assignment_policy_recovery_20260912_v1_offline_final.json) |
| 上轮格式恢复集离线 | 40/40 | [报告](20260912_assignment_policy_format_recovery_20260912_v1_offline_final.json) |

开发与交付测试差39项，来自输出预算测试另列补充，不是业务退化；所有全量/专项有重叠，不能相加。后端3项跳过为真实PostgreSQL未配置；补充1项跳过为交付分支未包含的实验流式benchmark。

冻结门禁仍为98/99、91/93、28/28。3个旧失败：core_08第2轮的数量基数澄清元数据、boundaries_09第2轮的条件路由、boundaries_18第2轮的身份澄清元数据。2段传输幂等/旧卡片回放能力仍单列跳过，集成测试补充验证，不能算回放通过。

红测和中间结果全部保留。第一次专项21失败/17通过；补齐等价名单提案后的新反向复现10失败/44通过。中间有一项测试错误地用“查询响应JSON必须等于数据库JSON”的通用helper比较，已改为直接验证数据库不变、响应名单一致；临时查询解释本来就不落库，不将测试夹具修正计为产品收益。

## 3. 最终真实模型同配置对照

实际观测模型deepseek/deepseek-v4-flash。广集并发2、各1次；恢复/格式/本轮新集并发2、各3次；真实推荐并发1、两段各3次，与上轮相应报告保持配置一致。广集仅小解析器使用真实模型，推荐是stub；最后一行才使用真实只读推荐。全部使用临时SQLite和合成名录，创建为Mock/内存注册器。

**最终版本使用`*_live_final.json`。** 不带final的报告属于本轮第一批实现，不能用其中的边界90/93、真实推荐36/36替换最终分数。两批均使用相同原Prompt，并非新旧Prompt对比。

| 数据集 | 上轮 | 本轮最终轮次 | 本轮整段 | 服务轮次P95 |
| --- | --- | --- | --- | --- |
| [核心](20260912_assignment_policy_core_live_final.json) | 91/99 | 93/99 | 23/27 | 1446ms |
| [边界](20260912_assignment_policy_boundaries_live_final.json) | 83/93 | 81/93 | 14/22 | 1526ms |
| [挑战](20260912_assignment_policy_holdout_live_final.json) | 55/65 | 57/65 | 10/16 | 1499ms |
| [连续一致性](20260912_assignment_policy_consistency_live_final.json) | 188/200 | 191/200 | 33/40 | 1353ms |
| [恢复](20260912_assignment_policy_recovery_live_final.json) | 87/87 | 87/87 | 21/21 | 1330ms |
| [上轮格式恢复](20260912_assignment_policy_format_live_final.json) | 112/120 | 115/120 | 28/30 | 1217ms |
| [本轮新增32轮×3](20260912_assignment_policy_new_live_final.json) | 无上版对照 | 96/96 | 24/24 | 1323ms |
| [真实推荐关键链](20260912_assignment_policy_recommendation_live_final.json) | 34/36 | 34/36 | 5/6 | 4851ms |

新32轮集第一批82/96，后续发现空值count/keep和宽证据的等价保护形状后，最终96/96；[同配置中间→最终对照](20260912_assignment_policy_new_paired.json)为14轮失败变通过、0轮通过变失败。它是本轮开发调试对照，不是独立盲测或上一版提升。

### 逐轮退化

[完整七组对照](20260912_assignment_policy_paired_final.json)核对数据集哈希、模型、配置、行集和当前源码，七组全部可比。冻结离线无新增退化不能代替真实模型逐轮结论。

| 配对 | 失败→通过 | 通过→失败 |
| --- | --- | --- |
| 核心 | 4 | 2 |
| 边界 | 8 | 10 |
| 挑战 | 6 | 4 |
| 一致性 | 7 | 4 |
| 恢复 | 0 | 0 |
| 真实推荐 | 2 | 2 |
| 格式恢复 | 8 | 5 |

合计27个旧通过配对轮次本次失败，包括同场景重复、上游传播和子集重叠，并非27个独立缺陷。全部保留在`passToFail`中。模型随机输出和上下文分歧使单次差异不能直接证明某行代码的因果；同样不能以随机性为由忽略或放行。主要退化包括非法替换嵌套、把只读核对当改名、凭“包括我”追加Agent=0、保留旧群名的额外set、查询target/mode错位、恢复输出截断。

### 退化所在完整会话的三次诊断复跑

从上述`passToFail`只读提取所有会话ID，按原数据集重放整段、各3次；不改金标、不从失败轮重置状态、不替换广集分数。恢复集没有pass→fail，因此未额外重跑。

| 子集 | 会话数×重复 | 诊断通过轮次 | 证据 |
| --- | --- | --- | --- |
| 核心 | 1×3 | 9/9 | [报告](20260912_assignment_policy_core_loss_recheck.json) |
| 边界 | 7×3 | 79/90 | [报告](20260912_assignment_policy_boundaries_loss_recheck.json) |
| 挑战 | 2×3 | 21/24 | [报告](20260912_assignment_policy_holdout_loss_recheck.json) |
| 一致性 | 3×3 | 38/45 | [报告](20260912_assignment_policy_consistency_loss_recheck.json) |
| 真实推荐九句链 | 1×3 | 27/27 | [报告](20260912_assignment_policy_recommendation_loss_recheck.json) |
| 格式恢复 | 2×3 | 16/24 | [报告](20260912_assignment_policy_format_loss_recheck.json) |

关键链复跑全过说明本次相关失败并非每次重现，不意味着可以抹掉最终广集34/36。相反，“把黄挺换成何嘉”在格式子集3次中2次仍输出非法replace/嵌套引用；“不要取消这个群，先让我看一下名单”和已选Agent查询均有2/3次空ops/澄清，“替换完后还剩谁？先别邀请”有2/3次control拒绝，方案first/more关系也重复失败。这些是需要后续解决的稳定性缺口。身份澄清的旧严格元数据冲突3/3次仍被原评分判失败，未豁免。

### 关键链具体说明

“拉两个合适的Agent”在最终真实推荐三次重复中均通过；原来的policy证据拒绝已被本轮单测和真实链覆盖。但第二次重复的下一句“再增加一个Agent”被模型返回`unrelated`，目标保留2而非3，仍是归属错误。最后“按方案三建群吧”又将选择序号写成数组`[3]`，被严格编译拒绝。该轮被标记上游污染，但它还存在独立结构错误，不能把所有失败都归因于上一轮。

因此最终关键链仍34/36；第一批36/36不用于冒充最终验收。没有因创建受阻而伪称邀请成功，也没有将测试前态重置到金标。

### 用量和时延口径

新集96轮只有36次小解析调用，输入61926、输出4546 Token，原始schema 36/36有效，操作/状态均100%；另外60轮为未调用模型的快路径，不能算LLM成功。未测用量仍未知，不填成0。新200轮实际94次小解析，输入164313、输出11704 Token，操作匹配96.5%、状态匹配97.5%、数量关系正确率96.8%，原始schema 91/94有效，3次有限格式修复。完整消息上下文Token数不等于Prompt字符数。

真实推荐链的3次推荐LLM耗时约4.25/3.98/3.53秒，输入共9204、输出2980 Token；其他推荐服务调用可能复用brief，不能都算模型调用。表内P95为服务回放轮次，包含快路径、状态处理和模型等待，不是浏览器受理到推荐卡片可见时延，也不是生产SLA。金额未计。

## 4. 剩余问题和发布边界

1. **明确续聊被判无关**：如“再增加一个Agent”。下一轮应优先研究在来源、主体、数量关系都可完整证明时识别模型矛盾，而不是改通用意图或把所有闲聊吞进建群。
2. **多余操作仍破坏原子批次**：`不需要Agent`经常附加不合法count/clear；“真人上限，包括我”可能附加Agent=0。应从最小操作提案与可证明的等价归一化入手，不能删除任意非法兄弟项后继续执行。
3. **结构化输出仍不稳定**：替换`[[旧],[新]]`、select数组、query错误target/mode、空证据及截断输出仍失败。单一有界修复不解决所有结构错误，需独立测量原始格式、编译和最终状态。
4. **局部口语/消歧缺口**：角色回答、方案first/more/refresh、先修改后查询仍可能漏操作。安全拒绝可以避免错改，但不能计为体验成功。
5. **生产未验收**：没有真实IM邀请、生产名录、多副本PostgreSQL、浏览器视觉或异步卡片端到端验收。当前运行服务未重启，不能声称模拟器已加载修复。

## 5. 指纹与交付隔离

最终8份live报告全部重新核对当前开发源码：7份覆盖66个文件，真实推荐覆盖67个文件，均无哈希差异，`sourceUnchangedAtEnd=true`。七组对照的`currentSources`保留核验结果。没有在真实评测途中修改业务源码。

交付目录37个建群Python文件与开发目录逐一SHA-256相同。本轮只复制单个业务文件及相关测试、数据、文档和脱敏证据；没有复制开发目录的通用意图/可视化/其他宿主变更。与前轮相同，完整开发指纹和交付目录仍存在宿主`api.py`/`core_service.py`的隔离差异及15个场景文件换行差异，因此不冒称真实LLM在交付目录重跑。交付后端全量、冻结门禁、新集离线和前端状态测试已另行通过上述范围复核。

本轮开始通过fetch核实远端为`750ae31c0bf31a48f98baa2bb485d06d9e161cfd`，确认前轮代码确已上传，历史同步文档已补充这一事实。当前交付目标仍为[codex/group-formation-integration-20260911](https://github.com/adshhzy/gmagent/tree/codex/group-formation-integration-20260911)，本轮在此基础正常追加，不强推、不合并主干、不部署；最终同步状态以实际push与远端提交核对为准。

上传前核对限定暂存58个文件，其中49份是本轮原始红测、中间实验、最终结果和诊断证据。代码、文档和JSON空白检查通过；3份原始红测JUnit保留pytest诊断行末空白，不改写失败证据。常见凭据模式扫描未发现匹配，未暂存环境配置、数据库、真实会话、冻结基线或无关模块修改；这不等于完整安全审计。提交前再次fetch确认远端仍为上述基础提交，与本地无分歧。

## 6. 复跑

使用新的输出文件名，保留已提交的失败和中间结果：

```powershell
.venv/Scripts/python.exe -X utf8 -m pytest tests/test_participant_assignment_policy_consistency.py -q
.venv/Scripts/python.exe -X utf8 scripts/check_group_formation_regressions.py --output reports/assignment-policy-gate-recheck.json
.venv/Scripts/python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_assignment_policy_20260912_v1.json --mode replay --output reports/assignment-policy-offline-recheck.json
```

经授权使用本地凭据时，真实模型命令在回放参数中增加`--live --env-file .env --concurrency 2 --repeat 3`；真实推荐另选core_07/core_27、并发1、重复3并增加`--real-recommender`。不复制/提交`.env`或真实数据库。退出1表示测评未全通过，不能改基线使之变绿。
