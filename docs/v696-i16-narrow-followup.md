# I16：仅补独立入口任务的连续交互

父版本 `6f706455`，安全快照 `safety/pre-i16-narrow-followup-20260921`。
分支 `codex/v696-i16-narrow-followup-20260921`；仅在现有隔离工作区迭代，不部署、不改其他checkout或服务环境。

## 边界

以I15 ENTRY_ONLY为基础：i11独立入口、PC1，lifecycle/receipt/control仍以旧链为对照。
候选仅设置 `GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i16`；`GM_AGENT_RECEIPT_CONTRACT=0`、`GM_AGENT_EXECUTION_CONTROL_VERSION=legacy`。

- 原Observer Prompt、字段修订Schema不变，不新增LLM阶段。
- 可信执行信封仅在i16下暴露已持久化的`request_contract`，不按任务名字、ID格式或用户文字猜来源。
- 只在Observer已输出compatible_update/status_query/result_query/failure_query、所有结构化引用能精确指向同一执行、且执行来自`oneshot_new_text_request.v1`时启用小范围交互合同。compatible_update还需模型输出request/refine及工作修改类服务。
- 混合新任务、引用歧义、多执行匹配、不相关信息、旧任务不进入新增合同，继续原路径；这不是吞掉消息或静默兜底。
- 新合同允许Arbiter输出回执或静默，不替模型选择动作。修改请求可确认已记录，运行中未确认同步不可冒称已应用，完成结果只能引用证据。
- 不启用i14通用阻塞/启动/上下文回答提示，不扩大旧任务的介入边界。原生旧任务的状态查询、失败解释、重试仍走旧实现。
- 这是按持久化来源进行有限上线的能力边界，不主张“同样的任务因入口不同应永久采用不同语义”。后续泛化须有独立对照；此轮不把试验范围扩大到所有持续台账。

新模块`lifecycle_contract/narrow.py`只负责资格范围和Prompt，复用原有执行事实投影、Arbiter、Schema、校验、原子提交和历史检索。不修改LLM已输出的动作/字段；静默仍可合法输出。越权和重复执行检查不关闭。

## 验证计划（执行前冻结）

官方DeepSeek deepseek-v4-flash，关闭思考，temperature=0。ENTRY_ONLY与I16_NARROW对照，35个原冻结案例各一次，加4个无金标的连续对话诊断，各组39例，共78次首轮尝试。每例从本组真实前轮状态继续，不按金标重置。诊断覆盖创建→修改→进度、闲聊插入后续接、多任务明确指代、无结果时查询。

每臂1100 POST/6M token上限，总2200 POST/12M；串行按案例轮转，不择优重跑。完成全部模型负例；来源变化、余额/网络/未知异常停止并保留证据。不实际执行IM、Agent或Dispatcher。

主要门槛：普通旧协作Prompt/Schema/门控的离线等价；目录修复保持；一句话任务入队和回执保持；原任务补充保存且可回复，不重复新建/派发；诊断如实披露不作为黄金通过率。模型结果波动与代码改变分开分析，历史最佳只比较相同案例。

历史参照：V6.9.6最佳、9月12日校准、I15 ENTRY_ONLY及ENTRY_LIFECYCLE保存结果。黄金输入与合同不改，不以旧严格分数掩盖Agent-first合同差异；并列报告状态效果和原始回复。

协议方面：不加入未经证实的供应商参数、不拼接多个语义tool提案。限定合同中明确要求单次指定tool；已有命名tool校验与有界模型重决策保留。本轮不宣称解决全局多tool输出失败。[DeepSeek Chat Completions官方文档](https://api-docs.deepseek.com/api/create-chat-completion/)定义了命名tool_choice；本项目已有使用，不应将其误称为绝对的单调用成功保证。

运行：`python -B -X utf8 -m scripts.i16_eval prepare`，提交冻结后`run-all --paid-authorized`。结果完成前不更改冻结运行代码或本计划。

## 本轮完成记录

原冻结计划对应运行提交`03b27c165b5f4161384bf91237ea8475b81fa473`。以下为测后说明，不是修改预注册目标。

78/78次运行、330条消息已全部完成。黄金35例均分83.99，对照84.04；严格22/35，对照23/35。新增诊断4次修改确认0/4→4/4，原生命周期7/7、目录11/11保持；仍有objective/交付物冲突及未经证据支持的后续通知承诺。3050项离线测试通过、95项跳过、7项子测试通过。

结论：保留为隔离候选，不启用默认、不部署；不能宣称全面超过同轮对照或历史最佳。完整同案例对比、成本、失败与下一步见[本轮报告](../reports/I16_NARROW_FOLLOWUP_20260921.md)。职责与行数复核见[I16模块边界审查](I16_MODULE_BOUNDARY_REVIEW.md)。
