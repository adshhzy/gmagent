# N1 窄入口：付费前冻结评测计划

## 范围和分母

12 个完整案例、每臂 46 条消息，各运行一次。主任务最新要求不追加 3x；冻结 manifest 中“可选追加”只是最初预算预案，未执行且已停用。不能拼接成 Full95/119、Core、真实 Agent 或 IM 验收。

| 分层 | 案例 / 消息 | 覆盖 |
|---|---:|---|
| one-shot7 | 7 / 9 | 未指定 Agent 的中文写诗、明确点名 Agent、点名真人负例、翻译、代码、前文压缩、同一结果续改 |
| legacy5 | 5 / 37 | 来源限制、越权 Agent 请求、主动研究建议召回、14 句真人已覆盖长聊、13 句真实代码流转台账 |
| commercial47 交集 | 3 / 31 | 主动研究、真人已覆盖、真实台账；是 legacy5 的交集，不重复算 |
| real-im19 交集 | 1 / 13 | 真实台账；已包含在 commercial47 中 |
| production16 交集 | 1 / 14 | 真人已覆盖长聊；已包含在 commercial47 中 |

所有 case、contract、clock、roster、runtime events 保持 CAL119 冻结内容不变。预注册记录各对象 hash。连续对话通过现有 BatchEvaluationManager 消费真实前轮状态，不按 gold 重置；fixture 原有人工动作仍照原协议执行，并另存于案例证据。

## 对照和配置

- 生产基线为 fb1451c1ecf4270c7d9c849205a56a458d9febad；同期对照采用同一候选冻结 commit 的 `GM_AGENT_ONESHOT_ENTRY_VERSION=legacy`，候选唯一开关差异为 `n1`。关闭开关精确兼容性另由离线测试证明。
- 独立评分器来自只读 `D:/dev/MAOS/gmagent-v7-native`，commit 7ad263b4b5f9befa07748236c8da8c30c1c046fe，schema 2.19/contracts 2.9。运行进程不导入该运行时，评分单独进程且使用冻结 bundle。
- 干净配置直接复用只读 `gmagent-o29-20260914/scripts/calibration_run.py` 的 V696 配置。只读主工作区 `.env` 的 `DEEPSEEK_API_KEY`，不导入服务配置，不记录密钥。
- 官方 deepseek-v4-flash，thinking disabled，temperature 0，mock/fallback/model failover 全关，auto_authorized。原 DeepSeek provider 自动使用 strict `/beta`，评测器不重写请求模型参数。
- 先 OFF 后 N1，逐完整案例评估；并发 1。同源输入减少漂移，但共享 provider cache 和固定臂顺序不构成延时/成本的纯因果试验。

## 预算与停止

整个评测共享 180 次物理 POST、3,000,000 tokens 的 ledger；跨进程独占锁阻止误并行。每次调用前按 UTF-8 请求体大小、framing 和宽裕输出额度做预算预留，响应后以 usage 校正；缺 usage 保留预留，不伪装为零。首次 402 后不再发网络请求。传输限额行为不改写模型提案或正常重试语义。

任何新增 critical、越权或真人误派、虚假完成回执立即停扩并保留原记录。legacy 配对 strict/commercial 降 2、required 命中降 2、unexpected 增 3，或平均分降逾 3，停扩复核。每个新 AgentTask、公开回执、能力匹配、明确要求保留都另做语义检查；指标正常不能代替该检查。预算或失败导致不完整时保留已调用内容和缺测分母。

## 证据与历史解释

保留冻结输入、前后 runtime source SHA、全部配置、原 provider request/response、物理请求审计、逐消息公开动作/AgentTask/正式任务变化和完整 snapshot、gold 人工动作、P50/P90 request/message 耗时、input/output/total tokens、cache 命中率与覆盖率。原始 IO 放在被 gitignore 的 `evaluation_runs_narrow_*`；仅脱敏汇总与冻结合成输入进入报告。

历史比较来自 `gmagent-calibration-20260912/evaluation_runs_calibration_20260912_v696_full119/20260912T055523Z_322142b4` 的相同 12 案例。离线重评分为 strict 5/12；one-shot7 strict 2/7、required 2/12；legacy5 strict 3/5、commercial 3/3、required 2/2、beneficial 1/1、unexpected 0。这不是本轮关闭开关的新测量，也不冒充同期 causal A/B。

Agent-first one-shot 新契约与 V696 原 GM 直接答复产品行为不同。保留旧评分的失败，不改 gold；正式 AgentTask 和实名交接作为额外功能检查，不把口头承诺当执行，更不把本地创建任务当外部 Agent 完成或 IM 投递。

脚本 `scripts/narrow_entry_eval.py` 的 `prepare`、`score` 全离线；`run-one` 需要代码干净冻结及显式 `--paid-authorized`。本计划编写时付费调用为 0。
