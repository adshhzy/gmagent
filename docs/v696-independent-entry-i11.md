# I1.1：受理资格、执行授权与运行状态一致性

日期2026-09-16。父版本与证据：`75e1489f`，[I1完整19例对照](../reports/INDEPENDENT_ENTRY_I1_COMPLETION19_20260916.md)。安全标签：`safety/pre-independent-entry-i11-20260916`。开发分支：`codex/v696-independent-entry-i11-20260916`，工作目录仍为`gmagent-v696-narrow-20260915`。本版本是候选，默认入口仍为off，不自动部署或启动外部执行。

## 改造范围

本轮围绕已证实的问题做局部改造，不重写旧Observer或Action Arbiter的提示词，不增加自然语言关键词路由，不以程序把被拒提案变成成功handoff。

| 部分 | 本轮变化 | 不负责什么 |
|---|---|---|
| `action_protocol/execution_permissions.py` | 从可信成员目录解释明确执行许可；新意图不等于拥有任务 | 不猜用户目的，不从聊天文字授权 |
| `independent_entry/authorization_i11.py` | 与实际提交复用同一权限helper，只为独立入口投影逐消息许可 | 不使用旧formation_authority代替执行许可，不改旧Observer输入 |
| `independent_entry/contract_i11.py` | 新文本Prompt及类型化operation/Agent/capability联合Schema | 不做模型输出后的语义纠正 |
| `independent_entry/recovery_i11.py` | 将完整被拒提案及错误送回LLM，最多一次重新决策 | 不生成遗漏动作、不强制改路由 |
| `runtime/retry_projection.py` | 已获准重试实际入队后协调父Task、新attempt与旧失败记录 | 不声称执行器已启动，不替模型决定重试 |
| `runtime/agent_task_revision.py` | 保留正在执行的合同，标记源任务新版本尚未同步 | 不发送虚构update，不假装暂停旧执行 |

旧I1 A/B分支仍可复现其入口协议，但共用的授权安全边界已修复；**本提交的off不等同旧提交的off**。通过原安全标签/原工作树归档才能复现旧授权逻辑。

## 独立入口合同

开关：`GM_AGENT_INDEPENDENT_ENTRY_VERSION=i11`，同时保持`GM_AGENT_ONESHOT_ENTRY_VERSION=legacy`。其他选项off/i1a/i1b继续有效；任何非off入口与旧N1开关互斥。

输出每条消息二选一：

```json
{"message_index":0,"handoff":true}
```

或：

```json
{"message_index":0,"text_operation":"compose","new_one_shot":{"instruction":"为内部读书会写一段欢迎词","agent_ref":"已注册AgentID","capability_ids":["creative_writing"],"evidence_message_ids":["本条消息ID"]}}
```

`text_operation`为compose/translate/rewrite/summarize。受理注册表仅包含精确能力ID：creative_writing、translation、summarization；未知自定义能力仍交旧链处理，不从能力中文名推导权限或类型。Schema将操作、Agent和允许能力绑定，并只对有可信正面许可的消息开放新建分支。没有可用分支也仍由LLM明确输出handoff，不由后端强行改写模型结果。

Prompt强调“求一份新文本”与“求事实/知识答案”的差异：要求简短、两句或口语表达不使知识问答变成创作。已有原文的翻译/改写/摘要可受理；数据分析、实时查询、调研、编程/文件工程、复杂混合工作、旧任务续作均移交。语义边界仍由模型判断，Schema不能证明自然语言分类正确。

完整typed提案保留在原文与解析审计中；向已有Task适配器传递四字段请求是明确的协议投影，`text_operation`不会变成后端新动作。仍要求全部消息唯一索引、证据可见、同一Agent能力匹配，任一项失败不局部执行。

权限来源：pipeline传递原始可信group_members；独立planner在入口副本中添加`trusted_new_request_permissions`。该字段由`can_start_new_own_request`计算，不由LLM或客户端自由提交；handoff后的旧planner仍收到原payload。普通formation_authority历史投影与执行授权并不完全等价，本轮不再重复实现这套判定。

## 失败处理与费用

I1仍一次调用；I1.1初次结构失败最多追加一次完整LLM重决策。原提案、错误、两次usage、最终提案均保留，System Prompt/Schema不在重试时改变。最终仍失败则原子拒绝，不返回成功handoff。正常handoff仍需原Observer/Arbiter调用，因此不承诺零时延增长。

真实权限/消息版本在提交时仍重新校验，入口许可不是绕过提交校验的凭证。提交阶段由于竞争或权限变化失败不在本轮自动重放副作用。

同时修正`structured_llm`的失败审计：先前已知计费后发生超时，已知usage不能归零；新增`usage_complete`与`usage_unknown_attempts`，未知不冒充零费用。此项只改元数据，不改变模型请求或通用重试策略。

## 执行合同与未完成项

执行许可字段、兼容性及三个旧单元测试正例变更见[授权合同](I11_EXECUTION_AUTHORITY_CONTRACT.md)。运行态字段、重试投影、Core出站和事务断言见[执行一致性合同](I11_EXECUTION_CONSISTENCY_CONTRACT.md)。冻结黄金输入及预期未修改。

本轮没有实现外部执行器的update协议、没有自动生成群内ACK、没有宣称补充已应用到运行中的Agent。明确标记not_applied是对真实状态的诚实记录，不是该更新闭环已完成。旧Observer重试覆盖已有约束仍需由模型/合同进一步改进，不能后处理补回模型未保留的语义字段。

## 测评设计

1. 4个资格/范围控制×2次，DeepSeek官方Flash、关闭思考、temperature=0；失败保留，不因负向停止后续诊断。
2. 原19例完整两臂：`LEGACY_I11_GUARDS`为off＋本轮共用安全/状态修复；`I11_PC1`为i11＋相同修复。输入、时钟、旧黄金不变，真实前轮状态连续推进。
3. 同时列出上轮I1B、上轮旧链和历史最佳同案例保存结果。新的off不是旧字节基线，历史记录不是本轮实时复测。
4. 原严格评分与独立业务审计并列：正规短任务、无权限不排队、知识问答、续改版本/约束、运行状态、可见回复分别检查。不为分数改金标。
5. 语义/结构负向记失败继续其他案例；若某案例异常终止，未处理尾消息显式列出，不能称全部会话完成。真实网络、预算、源漂移和隔离安全故障仍须停下处理；禁止挑分重跑。

受理范围和共有安全修复一起构成候选，因此19例对照用于整体诊断；若需要量化每个改动单独贡献，应另注册消融，不能从一次汇总成绩杜撰因果百分比。

## 2026-09-16 完成结果

运行时代码冻结于`0187ce1c`，标签`candidate/independent-entry-i11-20260916`。已完整完成控制8次、19例×2臂/150消息，无漏消息或挑分重跑；相关离线回归817通过、2个原退役测试跳过。详细结果和限制见[完整报告](../reports/INDEPENDENT_ENTRY_I11_COMPLETION19_20260916.md)。

I1.1保留4/4正规文本任务＋实名入队回执，三类上轮误接不再出现；同8例主动协作F1 92.31%，与本轮off一致，高于上轮I1的76.92%，仍低于历史最佳保存输出100%。每例一次只能说明本次未观察到额外普通协作退化，不能证明永不退化。入口75次首次原始结构合法，但旧链、语义、权限与实际执行成功率不能混为一谈。

完整19例原生均分81.74、严格10/19；四个正规短任务与旧gold禁止立即正式化的合同冲突保持原扣分，另列业务证据。追问缺确认、模型覆盖旧约束、运行中修改未送达执行器及旧blocked父任务/待派发信封问题仍未闭环。总消息P50/P90约2.99/5.59秒，高于同日off的2.34/4.87秒；保持实验候选、默认off，不部署。
