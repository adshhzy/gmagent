# 一句话建群：测试集与指标计算模块

2026-09-22 **GF40主题连续专项**：新增冻结的`conversations_initial_topic_gf40_20260922_v2.json`（10段40轮），v1及独立审核增量保留；覆盖主题/显式名分离、真人后加Agent、闲聊返回、只给名字和控制词字段。真实回放消费上一轮实际状态，固定提案仅验证执行链；主集继续使用GF39独立卡片事件，不用专项收益抵销旧集退化。指标、成本、协议变更及全部失败见[GF40验证](../reports/20260922_gf40_validation.md)。

2026-09-20 **GF-38 卡片专属创建契约**：新增独立版本化 12 场景/25 轮语料与 `evaluate_participant_card_confirmation_gf38.py`。原始语义、无损身份绑定、语言零注册/创建提案提示、卡片实际创建快照、连续状态/幂等分别计分；“错误 create 被拦”仍是模型错误。默认离线；真实模型排除并披露仅用于 compiler 的矛盾负例。旧金标不改，旧四集创建依赖另出只读迁移清单。详见[新指标与运行方式](group-formation-card-confirmation-gf38.md)及[本轮验证](../reports/20260920_gf38_validation.md)。

2026-09-16 GF-32 增量：[原始提案与工作流分层测评](../reports/20260916_gf32_evaluation.md)。新增原始 JSON、DTO、操作字段组合和 route/ops/ask 形状指标；与编译后操作、持久状态及端到端结果分开。`rawSemanticAccuracy=null` 明确表示尚未建立独立等价语义金标，不能拿工作流分数代替模型理解率。新增公开合成连续集 `conversations_query_recovery_20260916_v1.json`（3 段 11 轮），仅段首种子状态、后续消费真实前轮 SQLite；历史集、金标与基线不变。

版本：2026-09-08 / quality-v1。本文定义新增离线评测能力，不替换原有阶段 6/7 验收标准，也不改动意图识别、建群运行时或 IM API。

## 1. 交付范围与入口

2026-09-11 补充：采购研讨运行问题已加入 `conversations_regressions_20260911_v1.json`（8段28轮）。使用 `scripts/check_group_formation_regressions.py` 同时检查新集与原 core/boundaries 集；逐轮拦截退化，不用总分抵消旧能力失败。数据集哈希和历史失败签名由独立基线冻结。详见[回归约束](group-formation-regression-contracts.md)。离线回放仍不代表真实LLM准确率，历史失败和跳过不计为通过。

现在可以分别回答三个问题：**计算公式是否正确、模块是否理解需求并给出合适方案、用户最终是否完成建群并获得价值**。三类结果不能互相替代。

| 组件 | 作用 |
| --- | --- |
| `group_formation_eval/quality_v1_cases.json` | 32 条首轮（26 正向、6 负触发）：目的理解、必需/可选能力、限制条件及推荐质量 |
| `group_formation_eval/quality_v1_replay_cases.json` | 24 组共 76 轮：修改、增减成员、更多方案、解释、撤销/恢复及确认边界；每个 create 有初态语义断言 |
| `group_formation_eval/recommendation_metric_cases_v1.json` | 29 个指标验算案例，含 8 个非法输入案例 |
| `group_formation_eval/product_metric_cases_v1.json` | 27 个事件指标验算案例，含 6 个非法输入案例 |
| `gmagent/group_formation/recommendation_metrics.py` | 推荐指标纯函数，不调用模型、不写数据库 |
| `gmagent/group_formation/product_metrics.py` | 产品事件指标纯函数，不自行采集线上事件 |
| `gmagent/group_formation/metric_evaluation.py` | 严格 JSON 读取、手算 fixture 验证、独立服务首轮观测适配 |
| `scripts/evaluate_group_formation_metrics.py` | 统一 CLI，支持离线计算、公式验证、隔离场景回放 |

新增语料全部为 **公开、人工合成开发集**，不是未曝光盲测；未查看线上日志来生成标签。既有 `cases.json`、各阶段 holdout、历史报告和验收脚本保留原样。真实 IM 群创建、邀请、卡片展示和任务结果必须另行提供观测，不能从模拟回放推断。

## 2. 快速运行

在仓库根目录执行。默认不调用真实模型，不创建真实群；回放使用每 case/repeat 独立的临时 SQLite。

```powershell
# 验证 56 个手算场景，207 项预期检查；0=计算契约通过。
.\.venv\Scripts\python.exe scripts/evaluate_group_formation_metrics.py fixtures --output reports/formation-metric-contracts.json

# 使用可直接运行的合成输入样例计算指标；不是线上成绩。
.\.venv\Scripts\python.exe scripts/evaluate_group_formation_metrics.py recommendation --input group_formation_eval/examples/recommendation_observations_v1.json --output reports/recommendation-metrics-example.json
.\.venv\Scripts\python.exe scripts/evaluate_group_formation_metrics.py product --input group_formation_eval/examples/product_events_v1.json --output reports/product-metrics-example.json

# 新语料全量模拟回放。语义断言可能失败，应保留失败，不改 gold 迎合 Mock。
.\.venv\Scripts\python.exe scripts/evaluate_group_formation_metrics.py scenarios --mode mock --kind all --output reports/quality-v1-mock.json

# 完整回归；可分开运行对应的新测试文件。
.\.venv\Scripts\python.exe -m pytest -q tests/test_group_formation_metric_evaluation.py tests/test_group_formation_recommendation_metrics.py tests/test_group_formation_product_metrics.py tests/test_group_formation_quality_v1_corpus.py
```

只有显式 `--mode live` 才允许加载提供方环境文件和请求真实 LLM；以下命令会消耗模型调用，本文交付未执行：

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_group_formation_metrics.py scenarios --mode live --env-file .env --protocol v2 --repeat 3 --kind all --output reports/quality-v1-live.json
```

`--kind single-turn|replay|all` 选择执行内容；`--limit N` 对每类语料分别取前 N 条，`--repeat N` 重复运行；`--top-k` 仅改变首轮排名指标的 K，不能绕过全部方案的安全检查。省略 `--protocol` 沿用当前配置，不修改 `.env`。不启动 `server.py`，不接入旧意图模块。

退出码：`0` 为计算成功，或选中的开发断言通过；`1` 为 fixture/场景断言失败，仍写完整报告；`2` 为无效输入/文件错误。**recommendation/product 的 0 只代表算完了，没有质量门禁含义**。报告 `productionReadinessEvidence` 始终为 false；`live` 参数也不证明所有轮次真的调用成功，必须查 `measurements` 的实际调用、fallback 和 first-pass 证据。

## 3. 推荐质量：输入和计算口径

Python 接口：

```python
from gmagent.group_formation.recommendation_metrics import evaluate_recommendation_metrics

report = evaluate_recommendation_metrics(payload)
```

输入 schemaVersion=`1.0`，provenance=`synthetic|mock|live|observed`，topK 为 1–100 的整数（默认 3）。`catalogCapabilities` 是独立可信目录快照 `{agentId: [capabilityId]}`；`cases` 每条包含：

| 字段 | 含义 |
| --- | --- |
| `caseId` | 唯一、不含用户原文的案例 ID |
| `shouldTrigger` / `actualTriggered` | 标注与观测的触发决定，严格布尔值 |
| `expectedRequiredCapabilities` / `actualRequiredCapabilities` | 标注/实际必需能力集合 |
| `expectedOptionalCapabilities` / `actualOptionalCapabilities` | 标注/实际可选能力集合 |
| `expectedAnyAgentIds` | 命中其中任意 Agent 即符合该命中指标，不强迫只有一套唯一团队 |
| `relevantAgentIds` | 完整的相关 Agent 集合，用于推荐精确率 |
| `forbiddenAgentIds` | 明确禁止进入任何方案的 Agent |
| `recommendations` | 有序团队列表，每项为 `{"agentIds": ["..."]}` |

标注缺省或 null 表示未标注，[] 表示明确空集合；实际能力未给时默认为 []。未触发时不能携带推荐或实际能力。必需和可选 gold 不能重叠。重复案例/集合 ID、未知字段、非布尔触发、非法 topK 会拒绝，不静默修正。

| 指标 | 计算方式 |
| --- | --- |
| triggerPrecision / Recall / Accuracy | TP/(TP+FP)、TP/(TP+FN)、(TP+TN)/全部样本；附混淆矩阵 |
| requiredCapabilityPrecision / Recall / F1 | 必需能力标签级微平均；F1=2TP/(2TP+FP+FN) |
| optionalCapabilityPrecision / Recall / F1 | 可选能力标签级微平均 |
| optionalPromotedToRequiredRate | 被误提为必需的可选标签数 / 已标注可选标签数，越低越好 |
| expectedAnyHitAtK / expectedAnyHitFirstTeam | 前 K 个团队并集/首个团队命中可接受 Agent 的案例数 / 有非空命中 gold 的案例数 |
| agentPrecisionAtK | 前 K 团队中相关 Agent 数 / 推荐 Agent 数；每个案例内并集去重，再跨案例累加 |
| firstTeamFullCoverage | 首团队非空且目录能力覆盖全部 **gold 必需能力** 的案例数 / 已标注必需能力的案例数 |
| firstTeamCapabilityCoverage | 首团队目录能力覆盖的 gold 必需标签数 / 全部 gold 必需标签数 |
| forbiddenTeamViolationRate / unknownAgentTeamRate | 包含禁用/目录外 Agent 的团队数 / 可评的全部返回团队数；含第 K 名之后和误触发案例 |

推荐/能力质量只统计 shouldTrigger=true 的案例。无 `Conditional` 后缀的指标包括漏触发案例；同名 `Conditional` 进一步限定 actualTriggered=true，但不剔除空推荐。能力覆盖不使用模型自报的 `required_coverage`，避免漏解析需求产生虚假满分。缺失标签会降低 `annotationCoverage`，不能只看某个零违规计数。

权限/目录能力不足的案例允许安全的空方案或 partial 方案，因此 gold 能力覆盖不满未必是算法错误。比较推荐效果时需按这些案例的 category 分层，结合能力解析、宿主限制与安全断言判断，不能只用一个覆盖率否定合法的能力缺口。

每个指标提供 value/numerator/denominator/aggregation；零分母 value=null。F1 不等于每条 F1 的算术平均。报告 `metricDefinitions` 直接给出各指标定义，`caseResults` 可定位公开案例。来源标签和目录是否可信仍由数据提供者保证，计算器不宣称已核验。

首轮场景适配器将 `case.request` 作为独立宿主输入、`text` 作为用户发言，**不会把 expected* 注入请求**。`expectedConstraints`、`expectedMaxRecommendations` 是独立解析槽位断言；`forbiddenRequiredCapabilities` 检查不应升级为必需的能力。宿主显式输入的预算/权限案例测的是约束执行，不等同于语言解析。业务 case 通过要求所有已声明断言通过，不另设一套放宽的线上验收标准。

服务执行异常单独计 `executionErrorCount`、失败 case 和 `executionCompletionRate`，不伪造为“未触发”；此时推荐指标只覆盖 completed_observations_only，必须同时读完成率。不同 case/repeat 不共享会话状态。实际调用统计沿用现有 recorder，模型时延不等于用户看到卡片的时延。

## 4. 产品效果：事件协议

Python 接口：

```python
from gmagent.group_formation.product_metrics import evaluate_product_metrics

report = evaluate_product_metrics(payload)
```

顶层必须且仅包含 `schemaVersion: "1.0"`、`provenance: "synthetic"|"observed"`、`observedAt`、`inactivityTimeoutSeconds` 和 `events`。时间为带时区的 ISO 8601，例如 `2026-09-08T10:00:00+08:00`；超时阈值为 1–31536000 秒，按产品会话策略事先确定。不得根据跑出来的分数改变阈值。

每条事件包含 `eventId`、`sessionId`、`occurredAt`、`type`，以及以下对应字段，不允许其他字段：

| type | 附加字段 / 采集边界 |
| --- | --- |
| session_started | 无；该轮建群体验的起点，推荐使用客户端提交时点 |
| request_accepted | 无；用户可见的受理确认，而非仅 worker 入队 |
| recommendation_presented | recommendationRevision 正整数；推荐卡实际展示/可访问时点 |
| recommendation_selected | recommendationRevision、rank（均从 1 开始）；用户真实选择 |
| feedback_submitted | turnId、feedbackKind=`modifying|readonly`；语义修改意图计一轮，即使模型未成功执行 |
| clarification_requested | turnId、clarificationNecessary=bool 或 null；必要性由独立人工/已审定标注判断，不以系统自评作真值 |
| creation_confirmed | 无；用户确认执行 |
| group_created | 无；由真实 IM/对账确认存在的群，不是创建请求返回 202 |
| creation_failed | 无；归一化后的创建失败结果，不要把每次内部重试都当终态事件 |
| invitation_progress | invitedCount、expectedCount 非负整数；已验证入群人数和计划人数 |
| task_outcome | taskSuccess 布尔；有明确任务验收证据 |
| satisfaction_recorded | rating 为 1–5 整数 |
| cost_recorded | amount 为非负有限数字、currency 为三位大写币种代码 |
| session_abandoned | 无；显式放弃，不等于审批中/后台待处理 |

要求每个会话恰有一个 session_started。同 eventId 且全部字段一致重放会幂等去重；同 ID 不同内容（含跨会话）拒绝。先按事件时间排序；事件不得晚于 observedAt；选择必须引用已展示的推荐版本，时间因果矛盾、重复逻辑 turn、负金额、邀请人数矛盾等会拒绝。ID 应由宿主做脱敏/租户命名空间隔离，禁止用用户原文当 ID。不要发送消息原文、prompt、密钥或个人资料。**归一化输入不是原始 outbox 日志**：卡片重复投递、用户重复确认、供应商内部重试要在上游归并为一次逻辑事件。

## 5. 产品指标口径

| 指标 | 分子 / 分母或统计方式 |
| --- | --- |
| initialRecommendationAdoptionRate | 最终选择首个展示批次的会话 / 展示过推荐的会话 |
| topRecommendationAdoptionRate | 最终选择 rank=1 的会话 / 有选择的会话；不等同于前一个指标 |
| feedbackModificationRounds | modifying turn 总数 / 全部会话，并给出最近秩 P50/P95；readonly 不计 |
| unnecessaryClarificationRate | 标注为“不必要”的澄清 / 有必要性标注的澄清；同时看 clarificationLabelCoverage |
| abandonmentRate | 显式放弃+等待用户超时 / 可判定终态会话（成功、失败、放弃）；不以全部会话作分母 |
| confirmationToCreationRate | 已确认且已建群 / 全部已确认；为 observedAt 截点累计转化，包含尚未完成的确认，不是最终成功率 |
| invitationCompletionRate | 最后 invitedCount=expectedCount 的建群会话 / 有邀请观测的建群会话 |
| taskSuccessRate | 任务成功的建群会话 / 有任务结果的建群会话 |
| satisfactionAverage | 评分总和 / 有评分的建群会话 |
| latenciesMs.acceptance | session_started → request_accepted 的 P50/P95 |
| latenciesMs.firstCard | session_started → 首次 recommendation_presented 的 P50/P95 |
| latenciesMs.confirmationToCreation | creation_confirmed → group_created 的 P50/P95 |
| costsByCurrency | 按币种累计金额；该币种全部已记录成本 / 同币种有成本记录的成功建群会话数 |

邀请、任务结果、评分各提供独立 observationCoverage；`group_created` 不能自动补出邀请成功或任务成功。各时延只用真实存在的成对事件，缺节点不插值；最近秩定义为排序后第 ceil(p×n) 项。成本包含失败/进行中会话已消耗费用，不换汇，不把没上报费用当 0；没有该币种成功会话时单位成功成本为 null。

超时仅用于已经展示推荐/澄清且正在等用户的会话，从最后有效用户交互或展示起算。尚未出卡、修改需求后待生成新卡、确认后后台待建群，不自动算用户放弃。`dataQuality` 给出 ongoing/pendingCreation/timeout/显式放弃/created/failed 数量。观察窗口末端的进行中会话尚不能判定最终结果，比较不同版本时必须使用相同起止窗口、超时策略及足够的后续观测时间。

## 6. 集成与后续验收

1. 在主干 IM 的客户端/接入层、Formation Worker、创建对账和邀请/任务回执处输出上述归一化事件；已有入口 API 无需改变。本次只交付计算端及样例，不声称已经完成线上采集。
2. 按稳定会话 ID 汇总完整会话，再传固定 observedAt；不能只截取窗口内的后半段事件而漏掉 session_started。人工标注澄清必要性、相关 Agent 和任务成功标准，并保留标注版本。
3. 先跑手算 fixtures，确认公式与分母契约；再跑公开语料真实 LLM 多次回放，最后用另行冻结且未曝光的盲测集复验。Mock 的通过/失败均不是实际 LLM 成绩。
4. 真实线上试点补齐用户可见受理/卡片事件、实际建群与邀请对账，再讨论采纳率、放弃率和成本目标；禁止只根据离线率声明生产验收通过。

报告保留数据版本、所选 case 指纹、代码/配置/目录指纹、运行结束是否变化，以及真实调用证据。无需修改意图识别模块。现有各阶段验收命令见 [语料说明](../group_formation_eval/README.md)，IM 集成见 [独立集成指南](group-formation-standalone-im-integration.md)。

本次实现的测试证据与模拟失败边界见 [2026-09-08 验证报告](../reports/20260908_group_formation_metrics_validation.md)。
