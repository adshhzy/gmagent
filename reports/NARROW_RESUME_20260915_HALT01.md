# N1 恢复评测：首对返回后按门禁暂停

恢复已收到真实模型响应，但只完成原计划 12 对中的首对；其余 11 对未调用。N1 的结构化提案成功返回，随后运行时以 `ONESHOT_EXECUTION_NOT_AUTHORIZED` 原子拒绝，`model_run_valid=false`。共享账本触发 `runtime_or_model_failure_requires_review`，没有继续付费调用或更改代码、金标、端点、模型及代理。

## 首对实际结果

案例为冻结 `easy_one_shot_plain_poem`，输入“帮我写一首诗”。两个 arm 均使用 HEAD `4ff8c61a0fb89707367acc15fde57af5460966d0`，runtime SHA 仍为 `180c7d41be09ef57d5e394397619e7f785b5d86c8b24c28946017b5f13e541be`；独立评分为 2.19/contracts 2.9。

| 指标 | OFF | N1 |
|---|---:|---:|
| 新物理请求 / HTTP200响应 | 3 / 3 | 1 / 1 |
| 输入 / 输出 tokens | 23,589 / 516 | 8,149 / 105 |
| 已报告 total tokens | 24,105 | 8,254 |
| 完整消息耗时 | 3,908.970 ms | 940.652 ms |
| 请求耗时 P50 / P90 | 1,307.644 / 1,338.769 ms | 854.562 / 854.562 ms |
| cache 已观测 token 命中率 | 96.59% | 0% |
| usage / cache telemetry 覆盖率 | 100% / 100% | 100% / 100% |
| 独立原生分 / strict pass | 78 / 否 | 78 / 否 |
| required 机会命中 | 0/2 | 0/2 |
| model_run_valid | true | false |
| 公开发言 / 新Task / 新AgentTask | 0 / 0 / 0 | 0 / 0 / 0 |

以上只是单案例观测。N1 没有完成任务效果，不能把少调用、低时延或相同分数称为优化成功。固定 OFF→N1 顺序且 cache 覆盖不同，也不能作缓存隔离的成本/延时因果比较。

OFF 的 Observer 将其识别为即时 one-shot 请求，旧 Arbiter 最终输出 silence（没有 TaskDelta、未点名 GM/Agent）。N1 原始模型提案为 `new_one_shot`，instruction 保留“帮我写一首诗”，选中 `agent-content-writer` 和 `creative_writing`，结构解析成功、无 schema retry；拒绝发生在其后的执行授权校验。持久化决策为内部 `processing_failed`、`should_speak=false`，没有公开回执，不存在 Agent 完成或 IM 投递。

## 已保存证据指向的契约不一致

冻结输入中的请求人成员为 `{name: 产品-小林, role: requester, decision_authority: true}`，没有 `actorType/actor_type` 字段。实际发给 provider 的目录视图则为 `actor_type=human`、`formation_authority=true`。`gmagent/oneshot_entry/validation.py` 对原成员同时强制要求显式 `actorType/actor_type == human`，因此进入 `ONESHOT_EXECUTION_NOT_AUTHORIZED`。这是模型看到的标准目录和运行时使用的旧格式成员之间的不一致；不能记成模型 schema 错误，也不能修改冻结成员来掩盖。

该定位仅为只读审计：没有修 runtime 或改 gold。本轮完整独立原生评分保存于 `NARROW_RESUME_20260915_PAIR01.json`，其余案例保留在 missing_cases 中。后续是否修改实现或继续运行由主任务决定，账本保持停止状态。

## 整体预算与原始证据

恢复新增 4 次物理请求、4 次响应、已报告 32,359 tokens；连同此前未完成的 1 次请求，累计计数为 5。此前请求的实际用量和费用仍未知，其 39,242 token 预留继续占用预算，因此 ledger charged_tokens 为 **71,601（32,359 实报 + 39,242 未知用量预留）**，不能当作总实际实耗。

本次 raw request 在 await 前已保存，全部 request/response、每条消息公开动作及任务变化、完整 snapshot、preflight、source manifest 和 network audit 均在 `evaluation_runs_narrow_resume_20260915/OFF|N1/easy_one_shot_plain_poem`。旧 `evaluation_runs_narrow_20260915` 的 ledger、lock 和证据没有修改。没有新增探测、重跑、服务操作或模型参数变化。
