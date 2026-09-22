# I17：完整当前指令与有证据的追问回答

父提交 `a4da4e6b`；安全标签 `safety/pre-i17-current-instruction-20260922`。
开发分支 `codex/v696-i17-current-instruction-20260922`，不部署、不修改其他工作区。

## 合同与边界

仅 `GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i17` 下新建的独立文本任务持久化
`text_instruction_contract=complete_text_instruction.v1`。不自动升级旧任务。
Observer 在修改这些任务时直接输出完整 `current_instruction`，保留未撤销条件。
原 Task DTO 的 title/objective/deliverable 是同一原文的三个兼容别名，由协议无损投影；
禁止同时输出 field_ops 或 user_execution_plan，不完整/冲突提案整条拒绝并交现有有界重试。
不根据文本猜任务、补语义、选动作、生成用户没请求的执行。

该持久化合同读取不依赖当前创建开关。关闭开关只停止新合同创建，不把已有数据改解释成旧协议。
支持语义 wire 6.9/6.9.3；已有原生任务在6.5 wire显式报不兼容，不做隐式降级。
上下文和活动索引携带完整当前指令，防止仅凭截断标题修改。长指令上限6000字符。
规划输入排除仅作追溯的原始 oneshot_request，持久化原始请求不删除。
镜像不一致或旁路语义字段非空时阻止规划，不擅自选择字段。
排队信封按既有版本同步；执行中的信封不覆盖，标记修改未应用，不能谎称执行器已接受。

I16范围内的追问新增可信事实 `future_result_delivery_evidence=unverified`，明确不承诺未来通知，
也不宣称系统绝无通知能力。Arbiter仍自行决定回复/静默，不改已生成的文本。
普通协作和未标记任务不加入新Observer指令，不新增模型调用阶段。

新增模块：instruction_context负责上下文、创建元数据、规划合同；instruction_wire负责Schema和无损投影。
两个模块分别限65/75行。既有narrow模块仅扩展版本/可信事实/限定提示，限65行。
本轮不重构既有大规划器，仅加入合同校验与载荷投影钩子。

冻结门禁审查：首次全量离线发现4个旧字节冻结检查失败，均对应本节明确新增的
上下文、索引、Prompt与Schema钩子。tests/i17_instruction_isolation_hooks.py仅剥离
这些已审查的精确新增字节后复核原blob，原基线哈希不改；不是接受新的基线。
semantic_wire_runtime增加3行不支持版本的显式拒绝，边界95行，不承担语义判断。
首次prepare仅生成计划、无付费调用，修订门禁后新冻结运行目录为eval_i17_20260922_run。

## 冻结验证计划

同轮 I16_CONTROL 与 I17_INSTRUCTION，各41例：I16原冻结35例黄金集 + 原4例连续诊断 +
2例新增诊断（修改保留风格/禁词条件，数量来回修改）。总82次首轮、342条消息。
每例使用真实前轮状态，不用金标重置；诊断不计入黄金准确率。
官方DeepSeek deepseek-v4-flash、thinking disabled、temperature 0。每臂1100 POST/6M token上限。
串行交错，完整跑完注册案例，包括负例，不择优重跑。仅在服务、余额、预算、来源或未知错误时停止。
原始回复、请求用量、首轮失败、重试与状态快照均保留，不实际调用Agent/IM/Dispatcher。

保持原黄金输入、评分和合同；同案例对照历史最佳V6.9.6、9月12日基线、I15、I16。
关键核验：普通协作退化、目录匹配、一次任务创建、连续修改语义保留、信封与规划输入一致、
查询真实状态、不重复任务、不承诺未登记通知，分开报告严格金标与新Agent-first能力。
非119例全量，不把子集结果称为商用验收或已达到历史最佳。

运行：`python -B -X utf8 -m scripts.i17_eval prepare`，提交冻结后
`python -B -X utf8 -m scripts.i17_eval run-all --paid-authorized`。

## 首次真实接口失败与重新冻结

854454cf的首次运行完成7个案例，第8个在首次原生任务续接时因Schema的可选属性被供应商HTTP400拒绝。
计划已按策略停止，eval_i17_20260922_run原始证据保留，不挑选首轮成功记录混入新版本成绩。
修正为current_instruction必填且可null，增加压缩Schema必填完整性测试；不更改语义和动作。
新版本完整重跑全部82个预定首轮，目录eval_i17_20260922_fixed。
累计预算不重置：每臂新上限1091 POST/5,934,467 token，已扣除上一轮较大单臂9 POST/65,533预留token。
旧HTTP失败usage不可用，预留token不冒称供应商实际收费；成功请求usage单独汇总。
