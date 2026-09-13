# 建群续聊矛盾复核、格式修复与数量追问

日期：2026-09-13。交付分支：`codex/group-formation-integration-20260911`。
本轮是开发候选，不代表已加载模拟器、生产部署或全量语义验收通过。最终结果见[测评报告](../reports/20260913_semantic_guard_validation.md)。

## 1. 问题与取舍

上轮真实推荐链中，用户已经要求两个 Agent，再说“再增加一个Agent”，小解析器却返回空 `unrelated`；宿主保留草稿并澄清，未执行增量。另一轮“按方案三建群吧”输出选择值 `[3]`，通用 schema 可接受数组但选择编译需要整数，最终没有建群。真人替换的 `[[旧],[新]]` 同样在格式层失败。

采用“本句证据复核 → 原编译器授权 → 原子持久化”的有限恢复，不扩大通用意图识别、不加第二次 LLM、不自动丢弃非法兄弟操作。原 Prompt 保持1792字符、输出预算256 Token、小解析超时3秒、重试0，便于隔离本次执行层变化。

## 2. 空 unrelated 的有界复核

只有以下条件同时成立才复核：

1. 模型 `route=unrelated`、`ops=[]`、`ask=null`，draft为空或1。非空批次、ambiguous和明确ask不重解释。
2. 只有一份同租户、平台、来源群、发起人的草稿；active且在现有续聊窗口内，时间戳不在未来，状态非created/cancelled/blocked。
3. 草稿已经 `agentPolicy=requested`。纯真人第一次引入 Agent、forbidden改为requested不走此恢复，继续原有语言解析/明确澄清路径。
4. 本句全文可证实为一个显式 Agent 数量请求：主体、唯一数字、数量关系均来自本轮。支持范围是共享 helper 中的完整数量句式，不是一般自然语言理解替代品。

例如“再增加一个Agent”“拉两个合适的Agent”“Agent上限调整为四个”。否定、假设、转述、群名引用、问句、复合尾句、附加职责、隐含数量主体和创建命令不匹配。数字只接受现有Agent范围1–8，算术结果仍由原编译器校验。

`literal_agent_count_operation` 仅提出一个只读操作对象，`relation` 再确定exact/delta/max。编译器继续检查证据、基数、范围及约束。已知目标2加1变3，不能以cap3为基数加到4。未知基数继续 `count_base`，不是猜0。API执行仍通过原CAS、幂等和最终门禁。

诊断同时记录原提案与结果：`proposedRoute=unrelated`、`proposedOperations=[]`、`originalRoute=unrelated`、`routeRecovery=source_proven_agent_count`；成功模式为`llm_ops_route_recovered`。恢复是执行层修正，不能记为模型原路由正确。

## 3. 无损形状归一化

| 模型输出 | 归一化 | 后续必须校验 |
| --- | --- | --- |
| select，target/mode为空，value=[3] | value=3 | 原句的编号、实际可选方案、独立创建授权 |
| members/human/replace，value=[[旧],[新]] | value=[旧,新] | 两个身份唯一、分别证明退出/加入角色 |

不转字符串数字、布尔值、多个序号、空列表；不把`[[p1,显示名],[p2,显示名]]`当成可压平列表；不补缺失证据、操作类型或身份。任一非法兄弟项仍整批拒绝。

`rawSchemaValid`、原始`proposedOperations`、`formatRepairs`、最终`semanticOperations`分别保留。`select=[3]`原通用schema本来可能有效，归一化成功不能冒充“修复了一次原始JSON错误”。修复标记为`unwrap_selection_index`和`unwrap_replacement_singletons`（完整路径含ops索引和value）。

## 4. 未知人数基数的可继续追问

唯一现存count_base待办的全文是明确Agent增量、当前已请求Agent且实际基数仍未知时，派生`pendingQuestions[field=agent_count]`：请用户明确“总共N个Agent”。问题绑定当前revision和已有requirementId，不新增repair字段、不迁移老待办。

“总共两个/一共两个Agent”可以在本地作为该问题的答案，经同一编译器计算并提交；裸“两个”、沿用历史数字、过期问题、多个数量待办、包含建群/加人尾句均不能用此快路径。“再增加两个”没有解决基数缺失，不当作有效总数答案。

只读查看保持数据库不变；调整上限不提供目标基数，不清除此待办。成功的当前目标修改或按真实已知基数编译成功的增量可以解决相应待办，包括原有纯真人零基数重试。补齐数量不重放先前受阻的创建，不清除其他待办。

## 5. 接入与兼容

不增加HTTP端点，不变更`participant-draft/2`或`participant-operations/1`版本，无数据库迁移。仍使用[现有events、receipt、outbox与members/actions](group-formation-api-current.md)。客户端使用当前卡片的pendingQuestions提示，下一句走同一events入口，不能自行计算增量或把格式修复标记当邀请成功。

本轮只改建群领域的`participant_operations.py`、`participant_quantities.py`和`participant_pending.py`，不改通用意图、宿主API或前端；同步交付不重启其他checkout或端口。

## 6. 测试与剩余范围

新增68项专项测试及6段24轮合成连续集，覆盖原始空unrelated、格式变体、实际前态、身份角色、创建独立授权、过期/跨群/多草稿、未知基数追问、只读插话、上限修改与幂等。旧测试、数据和冻结失败基线不修改。第一版恢复范围过宽导致3个旧测试失败，已保留失败报告并收窄实现。

不解决所有空query、非法额外count/set、首次/more/refresh混淆、任意自然语言或格式截断；不自动忽略安全拒绝。真实模型要逐轮对照，旧通过轮次本次失败即不能宣布语义发布通过；离线全绿不是模型准确率。统一建群仍只有Mock执行，真实IM邀请、生产目录、真实PostgreSQL与浏览器受理至卡片可见链路不在本轮验收范围。
