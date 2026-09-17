# I1.4r4：未核实实时问题的回答依据协议

状态：开发候选，完整离线验证通过，等待真实模型验证；未切默认、未重启服务。
基于 I14r3 `ad7c5398`；安全标签 `safety/pre-lifecycle-i14r4-20260917`。
隔离分支 `codex/v696-lifecycle-i14r4-20260917`，工作目录 `gmagent-v696-narrow-20260915`。

## 问题及范围

I14r3 main19/c014 第5句“听说白名单下午已经过了？”中，模型说明群内尚无确认，
仍被 `realtime_query_requires_live_tool_or_agent` 拒绝；重试后也未能呈现回复。
旧校验无法区分断言实时结果与报告缺少证据。本轮不解除整个实时查询的安全边界。

仅 I14 的 realtime_query、且没有绑定的执行回答回执时启用新协议。
普通协作、已有绑定回执的查询、Observer 和路由保持不变。
仍由 Action Arbiter 自行决定是否回复、回复内容和依据；不增加调用阶段。

## 模型直接输出

`interaction.answer_evidence` 是类型化联合：

- `{"mode":"provided_context","message_ids":["精确消息ID"]}`：报告提供的群聊信息及其时点，不证明当前真实状态。
- `{"mode":"unverified"}`：说明缺少确认/实时数据，不断言实时结果。
- 此作用域内其他交互的该字段为 null；静默仍为 interaction=null。

后端仅验证类型与 current_message/recent_messages 的精确引用，不分析自然语言后改回复、
补证据、换动作或强制介入。不完整输出交由原有有界模型重决策；不将拒绝记作成功回复。
指定 Agent 的防冒答限制、权限、执行层校验保持有效。
**有效标记不等于回答真实：标记与正文是否一致仍需语义审阅，不能声称形式校验消除了幻觉。**

领域结构使用独立 EvidencedInteractionProposal 变体，旧对象不自动增加 null 字段。
ActionPlan 保留此类型，经过编译和 JSON 存取仍保留模型给出的依据。
wire 6.5/6.9/6.9.4 同名；6.9.3 使用短键 b，内部 mode/message_ids 不改名。
本字段是候选扩展，不要求外部 IM 立即使用；对外答复正文仍由模型生成。

## 模块边界

`domain_contracts/answer_evidence.py` 只定义类型；`context_answer_contract.py` 只负责协议、
局部提示与精确引用校验；已有 schema/prompt/grounding 入口添加小型连接。
不新增自然语言规则、LLM 调用或状态推断。
旧 schema 模块门禁由150行调整至152行，仅增加 import/调用；新增模块上限85行。
保留旧版源码逆向隔离门禁与旧金标。固定归档的原提案不补字段、不改写。

## 固定验证计划

离线：新证据联合、错误引用、原提案拒绝、静默、指定Agent防绕过、旧信封零变化、
各 wire 与修订 schema、ActionPlan 存取；随后跑完整 pytest。

真实模型使用官方 DeepSeek deepseek-v4-flash，thinking disabled、temperature 0、连接复用。
固定33会话/109消息：main19、heldout5、batch2、notice1、boundary6一次。
脚本 `scripts/i14r4_eval.py`；新原始目录 `eval_i14_r4_20260917`；最多420 POST/2.9M总token
（含保守请求预留），不得混入历史用量。先冻结提交与源文件哈希，再串行完整跑所有首轮。
模型负向不中止；网络、额度、来源变化或不确定请求停止并披露，不重放已付费未知请求。
沿用冻结输入、时钟、金标；连续会话使用真实前轮状态，不按金标重置。
对比 I14r3/r2/r1 与历史最佳相同案例交集，不将异时运行作为时延因果对照。
重点审阅目标 c014、无人承接、授权、确认前不执行、长聊重复回复、一句话任务及执行追问。
保留已知普通派发无ACK、失败回复无依据断言等欠账，不以总分掩盖。
本轮不连接外部IM、真实Agent或Dispatcher；不是商用全量或端到端验收。

冻结前完整离线：2899 passed、95 skipped、7 subtests passed，74.48秒。
新增负向/存取/隔离测试通过；最初一项测试错误地给无人Agent目录注入未知Agent引用，
在 schema 构造前触发 StopIteration；已改为直接测试回答校验，不将矛盾fixture算作业务通过。
该既有“不一致受信目录”边界尚未修改，不能声称已覆盖生产目录损坏的容错能力。
