# N1.1 最小修复与配对测评预注册

用户于2026-09-15要求最小修复后继续当前版本测评并对比。

## 唯一生产变更

N1作者类型校验复用既有member_actor_type，替代读取原始actorType/actor_type。
不改LLM提案、Prompt、Schema、Action Arbiter、权限角色、Agent目录绑定、源消息或金标。
旧目录默认human是兼容契约而非IM身份认证；不在本轮引入新授权策略。
提交后冻结HEAD和runtime hash，每个真实案例记录运行前后manifest。

## 输入、对比与预算

- 原冻结bundle eb7387ec88499dd3a69b884800782e6fb8e822765a381ba665fba9079469a313保持只读。
- 同12完整会话/每臂46消息，原顺序，OFF随后N1，各一次，官方deepseek-v4-flash、关闭思考、temperature 0。
- 新目录evaluation_runs_narrow_n11_20260915，旧两轮记录不修改、不拼入本轮分母。
- 预算继承前5次请求、32359实报tokens和39242未知用量预留；总限额仍180物理请求/3M计账tokens。
- scorer2.19/contracts2.9保持不变；同期OFF为直接对照，近期CAL与8月原始历史最佳分开描述。
- 原历史最佳只有legacy5交集，没有本次新增one-shot7的历史原始成绩。

## 先验已知测量协议差异与门禁

旧one-shot金标要求ephemeral invoke_agent与独立handoff；N1用户产品合同要求durable Task+AgentTask。
因此旧原生评分可能标记执行miss、额外正式任务及unapproved_agent_dispatch。
不改金标、不伪造invoke_agent或LLM动作字段；原始严格分和critical保留。
额外报告真实原始proposal、Task/AgentTask关联、授权来源、Agent/能力、待发送实名回执，不能用补充审计替换严格分。
待发送回执不等于真实IM送达；入队不等于外部Agent已执行。

首对无论分数如何都停止，由主任务及独立审计检查上述合同差异和真实效果后才决定下一对。
已知wire/持久性评分差异不得自动豁免；每次继续须明确记录理由。
真实越权、指向真人任务被抢走、重复/错Agent任务、虚假执行回执等关键失败仍停止扩量。
legacy5保持原负向门禁：严格/商用通过减少>=2、required命中减少>=2、额外介入增加>=3或均分下降>3时停止评审。
180秒请求绝对超时、402及其他传输失败仍熔断，不擅自切模型、代理、端点。

本轮不推送GitHub、不重启或部署服务、不执行外部Agent、不投递真实IM、不修改其他checkout。
