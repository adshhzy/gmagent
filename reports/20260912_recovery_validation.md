# 自然语言建群：连续交互与逐项恢复验证

日期：2026-09-12。范围：当前 `D:\dev\MAOS\gmagent` 建群模块；未修改通用意图识别，未操作其他 checkout、重启模拟器或推送 GitHub。本轮结论是“限定范围优化已实现，整体语义验收尚未通过”，不是发布或真实 IM 验收证明。

## 本轮落地

1. **修改后查询**：“拉上何嘉，然后给我看看名单”先验证整批编辑，写入一个新 revision，再根据已保存状态回答。通过原文证据位置判顺序，不信任模型数组顺序；查询中的名字不能充当加人授权。先查询后修改、控制动作混入和含旧编号的重推解释仍澄清。
2. **追问回答**：只绑定当前 revision 的问题；补充用途语言框架与实际同名候选消歧。修正“主要是”被子串“要是”误识别成条件；真正的假设、转述、否定不放宽。没有增加第二次模型调用或自动重试。
3. **逐项撤回**：待处理要求具有稳定 ID；支持明确编号的自然语言和卡片“撤回这一项”。复用现有 actions API、CAS、operationId、回执及 outbox，不只是前端隐藏，不清空其他待办，不自动邀请或创建。
4. **有界上下文及证据**：保留当前问题的字段和版本；待办仍为最多3条、每条100字符，显式指向第4条时优先投影该条，并附总数。评测指纹覆盖全部领域 helper、场景适配、关键宿主和卡片文件。

设计、请求示例和限制见[增量说明](../docs/group-formation-recovery-20260912.md)、[API](../docs/group-formation-api-current.md)和[回归契约 GF-14](../docs/group-formation-regression-contracts.md)。新代码主要位于 `participant_recovery.py`、`participant_operations.py`、`participants.py`、`member_editor.py`、`continuation.py` 和卡片处理代码。

## 验证方法和版本

- 新增公开开发回归 `conversations_recovery_20260912_v1.json`：7段29轮，包括复合修改、逗号/换行变体、闲聊后继续、用途追问、人选消歧、多个失败要求的局部撤回。不是独立盲测。
- 每段使用隔离的临时 SQLite，后轮消费真实前轮持久状态；不按金标重置。人物和 Agent 目录为合成数据，没有真实通讯录或邀请。
- 旧 core、boundaries、已曝光的 holdout 挑战集和冻结回归基线保持不变；主严格评分不因新能力而放宽。补充 append-only 诊断独立推导校验新增 ID，不能替代主评分。
- 最终7份连续回放报告记录 `sourceUnchangedAtEnd=true`；报告完成后再次逐文件核对，65个源文件（真实推荐报告额外包含推荐桥接，共66个）哈希均与当前工作区一致。后续只整理文档，未再改业务代码。
- 使用现有配置的真实小解析器；报告逐轮记录 provider/model，实际为 `deepseek/deepseek-v4-flash`。只读、确定性操作不强制调用 LLM，所以“轮数”不等于“模型调用数”。
- 名称专项烟测为强制走模型的辅助证据，不含上述完整源指纹，不代替连续状态回放。

## 离线和确定性回归

| 检查 | 最终结果 | 说明与证据 |
| --- | --- | --- |
| 建群相关 pytest | 2299通过，3环境跳过，0失败 | [JUnit](20260912_recovery_regression_release.xml)；不是全仓库测试，3跳过为真实 PostgreSQL 环境未启用 |
| 新增恢复专项 pytest | 35通过 | 包含实际 HTTP 鉴权/作用域/CAS/幂等/outbox，以及原子编辑、负向语义和旧命令指纹 |
| 前端 Node 两套测试 | 25通过 | 卡片归属、历史卡片按钮、逐项撤回、转义和已有 UI 状态；不等于浏览器视觉验收 |
| 冻结离线门禁 | `noRegressions=true`，`allSuitesPassed=false` | [门禁报告](20260912_recovery_gate_release.json)；core 98/99，boundaries 91/93，冻结修复集28/28 |
| 新增连续集离线 | 29/29轮，7/7段 | [回放](20260912_recovery_offline_release.json)；测试编译与状态机，不代表模型准确率 |
| 旧挑战集离线 | 38/65轮，7/16段 | [回放](20260912_recovery_holdout_offline_release.json)；即使提供预设语义，仍有编译/状态边界缺口 |

冻结门禁保留3个既有严格失败，不隐藏为通过：`core_08_ceiling_is_not_actual_count:2`、`boundaries_09_conditional_change_not_now:2`、`boundaries_18_ambiguous_pronoun_clarifies:2`。另有2个连续回放执行器不支持的能力场景分别列为跳过；HTTP/幂等/旧卡片边界由相应集成测试补充，跳过不是通过。

## 最终代码真实 LLM 连续回放

| 集合/方式 | 通过轮数 | 全段通过 | 首个未污染失败数 | 服务轮次P95 |
| --- | --- | --- | --- | --- |
| 新增恢复集，重复3次 | 85/87（97.7%） | 20/21 | 1 | 1320 ms |
| 旧 core | 77/99（77.8%） | 19/27 | 8 | 1527 ms |
| 旧 boundaries | 80/93（86.0%） | 15/22 | 7 | 1560 ms |
| 旧 holdout 挑战集 | 32/65（49.2%） | 3/16 | 13 | 1939 ms |
| 两个真实推荐场景，重复3次 | 20/36（55.6%） | 3/6 | 3 | 2920 ms |

原始报告：[新增集](20260912_recovery_live_release.json)、[core](20260912_recovery_core_v1_release_live.json)、[boundaries](20260912_recovery_boundaries_v1_release_live.json)、[挑战集](20260912_recovery_holdout_20260911_v1_release_live.json)、[真实推荐链路](20260912_recovery_real_recommendation.json)。除最后一行外，涉及 Agent 推荐的广集使用推荐 stub；新增恢复集只涉及真人，没有调用推荐。全部创建仍是 Mock。

“首个未污染失败”用于分开本轮错误和前轮错误传播，不能从分母删去后续失败。广集分数表示这次实际运行表现，没有同配置、同轮次的优化前全量对照，不能据此宣称所有旧语义用例都未退化。离线冻结门禁通过也不证明真实模型稳定性。

辅助名称烟测：[12例各2次，24/24通过](20260912_recovery_name_llm.json)，真实模型调用24次。该集通过不代表所有群名口语都通过：旧挑战集中“群就叫发布对齐小组”仍被证据校验拒绝，必须保留该失败。

### 本轮发现并已修正的问题

- 模型把“主要是讨论……”整个回答作为用途时，原编译器只接受更窄主题值；新增受限语言框架规范化，再校验当前问题与本轮证据。
- 模型给加人操作提供整句证据，包含后面的“看看名单”，导致安全顺序校验拒绝；仅按唯一分句边界缩短编辑证据，再重新验证实体与字段。新增查询人名注入、歧义边界等负向测试。
- 新待办 ID 与旧命令序列化可能改变幂等指纹；新增字段为空时保持旧 wire shape 和指纹，不能让升级后的相同重试变为新命令。
- 待办投影只截前3条时，后面指定项不可见；现在按明确编号聚焦，但仍不把截断后的候选当作全集。

### 尚未解决的主要问题

1. **同名人选回答偶发错误操作结构。** 最终新增集有一次“叶衡就选研发那个”被模型输出成 `select` 加对象值，违反操作 schema；应是 `members/human/add` 加候选数组。系统拒绝执行并保留歧义，随后一轮状态因此不符合金标，合计2轮失败。需要增加该类追问的操作约束和重复稳定性测试，不能把无效 JSON 宽松猜成邀请权限。
2. **人数目标、增量、上限和方案数仍混淆。** 真实推荐九句链的3次首个失败均为“拉两个合适的Agent”输出 `delta2` 后遭到 count 校验拒绝；该链仅11/27轮通过。另一条“降低上限释放旧目标”链9/9通过。后续多数失败来自第一次要求未被正确应用，不宜逐轮补关键词。真实推荐链调用了9次非 stub 推荐服务，其中2次实际进入推荐模型，其余复用已有 brief；不能将9次服务调用全部算作大模型调用。
3. **证据/授权校验与口语存在错位。** 包括“群就叫发布对齐小组”“黄挺先不来了，换成何嘉”“真人顶多四位，所有成员加起来不要多于六个”。旧挑战集离线仍只有38/65，说明不能只改 prompt，编译器的组合与证据边界也需要独立改造。
4. **模型多输出无必要操作。** “不需要Agent”附带 clear/keep、“条件不动”被复写成数量、“刷新一下”被擅自赋予方案数等，引起安全拒绝。应规范最小必要操作，不能通过放宽确认/数量授权来提高分数。
5. **复杂错误尚未全部结构化恢复。** 本轮提供逐项撤回，但未将所有 mixed/too_complex、超时和提供方错误转成可补全操作计划；部分 opaque 余项仍需明确撤回、重新描述。不能承诺所有失败都会自动续接完成。

本次新集未观测到越权状态修改或意外 Mock 创建，真实推荐与挑战集也没有意外创建。旧 core 的严格只读失败仍计入报告（保存未处理要求的元数据与冻结只读断言不一致）；不能把它从安全总表中隐去，也不能等同于错拉了人。小样本没有观察到错拉人，不是生产零风险证明。

## 消耗与时延口径

小解析器系统 prompt 为1798字符；输出上限仍256 token、等待预算3秒、0自动重试。字符数不是输入 token 总数，结构化 schema、候选和状态也计入实际消耗。

新增集87轮里真实调用36次，合计输入62382、输出4672 token；其余51轮不能伪装为模型零 token 样本。服务轮次P95包含快路径与模型路径，不是“首次受理→浏览器可见卡片”，也不是纯 LLM P95。

真实推荐样本中，两次实际推荐模型所在的服务调用耗时约4.56秒、8.68秒；其余多为缓存/brief复用。不能用整个36轮的2920 ms P95掩盖首次推荐时延，也不能凭2次样本宣称达到推荐P95 SLA。金额未计价，不能把缺失价格当作0成本。

## 证据保留与下一步

- 保留 `recovery_live_preflight`（50/58）和 `recovery_live_verified`（87/87）中间报告；它们对应不同源指纹。**当前最终成绩为85/87，不能挑选早一次87/87作为最终成绩。** 同样保留早期广集报告，不覆盖原始失败。
- 推荐下一轮优先处理“数量关系→最小操作→证据编译”的统一契约，同时补“群就叫……”等群名口语和真实追问结构。新增数据只追加，旧失败仍按原评分披露；先测正确操作能否执行，再测真实模型能否稳定生成该操作。
- 本轮未验收真实 IM/企业通讯录、PostgreSQL多副本、浏览器视觉呈现和真实异步端到端时延；没有重启/核对运行实例，所以不能宣称模拟器已经加载本轮优化。

## 复跑

```powershell
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/test_participant_recovery_v1.py -q
node --test tests/test_participant_formation_ui.mjs tests/test_group_formation_ui_state.mjs
.\.venv\Scripts\python.exe -X utf8 scripts/check_group_formation_regressions.py --output reports/recovery-gate-rerun.json
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_recovery_20260912_v1.json --output reports/recovery-offline-rerun.json
# 下列命令消耗真实 LLM；仍为合成数据、隔离数据库、Mock 创建。
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_recovery_20260912_v1.json --live --env-file .env --concurrency 1 --repeat 3 --output reports/recovery-live-rerun.json
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_core_v1.json --live --real-recommender --env-file .env --concurrency 1 --repeat 3 --scenario-ids core_07_lower_ceiling_releases_old_target core_27_latest_nine_utterances_full_chain --output reports/recovery-real-recommendation-rerun.json
```

真实测评未全通过时脚本退出1是有意的失败信号，报告仍会保存。使用新文件名保留原证据，不更新冻结基线来绕过失败。
