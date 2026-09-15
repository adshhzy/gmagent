# N1 恢复评测结果：首对后暂停

原计划 12 对、每臂 46 条消息、一次回放；实际仅执行首对 `easy_one_shot_plain_poem`（“帮我写一首诗”），后 11 对未测。OFF 和 N1 都收到真实官方 DeepSeek 响应；N1 原生结构化提案通过解析后被运行时拒绝，按既定异常门禁停止。当前无残留 `narrow_entry_eval.py run-one` Python 进程，无自动重跑、额外探测、服务操作、代码或金标修改。

两臂 HEAD 均为 `4ff8c61a0fb89707367acc15fde57af5460966d0`，生产 runtime SHA 均为 `180c7d41be09ef57d5e394397619e7f785b5d86c8b24c28946017b5f13e541be`。OFF/N1 仅入口开关不同；官方 `deepseek-v4-flash`、thinking disabled、temperature 0、mock/failover 关闭。bundle SHA `eb7387ec88499dd3a69b884800782e6fb8e822765a381ba665fba9079469a313`；独立评分器 2.19/contracts 2.9、commit `7ad263b4b5f9befa07748236c8da8c30c1c046fe`。

## 每个物理调用

序号包含此前未完成的第 1 次请求。以下为本次恢复新增的全部 4 次，均 HTTP200、usage/cache telemetry 均可观察。

| 序号 / arm | 阶段与结果 | 耗时 ms | input / output / total tokens | cache hit / miss tokens |
|---|---|---:|---:|---:|
| 2 / OFF | Observer：识别即时 one-shot request，无 TaskDelta | 861.945 | 7,517 / 106 / 7,623 | 7,296 / 221 |
| 3 / OFF | Arbiter 首提案：invoke_agent；schema 拒绝 execution 非空 | 1,307.644 | 7,876 / 239 / 8,115 | 7,680 / 196 |
| 4 / OFF | Arbiter schema-error 重试：改为 silence，解析成功 | 1,346.550 | 8,196 / 171 / 8,367 | 7,808 / 388 |
| 5 / N1 | Observer 新入口：提案通过解析，随后 runtime 授权拒绝 | 854.562 | 8,149 / 105 / 8,254 | 0 / 8,149 |

OFF 共 2 个语义阶段（Observer、Arbiter），3 次物理请求，含 1 次 schema repair retry；不是 3 个独立任务。第 3 次物理调用的原始 Arbiter 提案要将写诗交给 `agent-content-writer`，错误为 `action_provider_schema_mismatch:execution:... is expected to be empty`。随后错误交回模型，第 4 次请求的模型完整重决策为 silence。没有证据表明这次执行曾获准或已创建任务。最终 OFF 因未满足 Agent 执行和交接两项 required 机会而不通过。

N1 原始提案保留 `instruction=帮我写一首诗`，选择 `agent_ref=agent-content-writer`、`capability_ids=[creative_writing]`，证据指向当前消息。HTTP200、tool/schema 解析成功、0 schema retry、0 Arbiter；随后运行时拒绝 `ONESHOT_EXECUTION_NOT_AUTHORIZED`，记录 `call_failed=true`、`model_run_valid=false`。失败分层是 runtime 校验拒绝，不是 provider 超时或模型 schema 错误。

冻结请求人成员是 `{name: 产品-小林, role: requester, decision_authority: true}`，无 `actorType/actor_type`。实际 provider payload 的同一目录成员则是 `actor_type=human, formation_authority=true`。运行时 `gmagent/oneshot_entry/validation.py` 对原成员要求显式 `actorType/actor_type == human`，导致模型可见目录与执行校验输入不一致。这是只读定位，没有修改旧成员、金标或实现，也没有替模型补写动作。

## 评分、公开动作与实际任务效果

独立原生评分文件为 `reports/NARROW_RESUME_20260915_PAIR01.json`。仅首对可比较：OFF/N1 均 78 分、strict 不通过、required 命中 0/2。这里的 2 项机会是同一条消息的执行与 handoff，不是两句话。OFF `model_run_valid=true`，N1 为 false；不把无效提交移出分母，也不把同分解释为功能相当。

两臂公开发言、新 Task、新 AgentTask 均为 0。OFF 持久化 silence；N1 持久化内部 `processing_failed`，`should_speak=false`，无公开回执或执行承诺。没有 Agent 完成和 IM 投递结果。

| 单案例诊断指标 | OFF | N1 |
|---|---:|---:|
| 消息端到端耗时 ms | 3,908.970 | 940.652 |
| 请求 P50 / P90 ms | 1,307.644 / 1,338.769 | 854.562 / 854.562 |
| 已报告总 tokens | 24,105 | 8,254 |
| 可观测 input token cache 命中率 | 96.59% | 0% |

N1 的约 0.855 秒只是该次模型响应时延，不是任务成功时延。N1 未产生成功效果，且 OFF 包含错误修复调用；因此 **不能把 1 vs 3 次请求称为性能改善**。固定 OFF→N1 顺序、不同缓存命中和仅一例也不支持成本/时延或准确率的因果结论。后 11 对全部保留为未测；历史 V696 不补入本轮分母。

## 预算和证据

恢复新增 4 次请求、4 次响应、32,359 已报告 tokens。累计计数 5 包含此前未完成的 1 次请求；其实际用量及供应商端费用仍未知。ledger `charged_tokens=71,601` 是 **32,359 已知实报 + 39,242 未知用量预算预留**，不是总实际耗费。当前 stop 为 `runtime_or_model_failure_requires_review`，不自动清除。

所有本次真实请求在 await 前写入 `pending_request.jsonl`（不含 headers）；完整原始 request/response、network audit、逐消息公开动作/任务变化/完整 snapshot、preflight 和 source manifest 保留于 `evaluation_runs_narrow_resume_20260915/OFF|N1/easy_one_shot_plain_poem`。旧 `evaluation_runs_narrow_20260915` 的 ledger、lock、报告和记录只读保留。本轮主任务复验的 61 项冻结隔离门禁与 8 项 harness 检查通过；两臂配置 dry-run 也通过，全部无网络/LLM 调用。但这些测试未覆盖“旧目录成员缺少 actorType”的 N1 执行分支，不能代替真实语义、实际任务效果或端到端验收。

## 建议的下一步（尚未执行）

1. 最小修复只统一已有目录协议的成员表示，使 prompt 和执行校验使用同一身份/权限语义；不改冻结成员、金标、权限值或模型提案，不因这次失败猜测身份或放宽权限。
2. 补离线回归：原封不动的旧格式授权真人必须能走 N1；显式真人/Agent、未授权、未知及歧义成员仍按既有协议安全拒绝；同时断言 Task、AgentTask、实名交接、无效应拒绝以及 OFF 精确隔离。
3. 运行相关回归与冻结门禁后冻结新的 commit，继续保存旧失败证据和累计预算。按新的独立 run ID 先重新验证首对 OFF→N1；仅在真实提案、授权和持久化效果均通过后，再继续原剩余 11 对，不以重跑替换或删去这次失败记录。
