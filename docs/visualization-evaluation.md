# 脑图测试集与指标测评模块

本模块已实现离线数据验证、真实投影与前端阅读模型观测、指标计算、逐项问题定位、阈值检查，以及外部用户实验与浏览器性能数据的统计。它不启动业务服务、不连接生产数据库、不调用 LLM，也不会更改线上脑图或用户群聊。

## 快速运行

在仓库根目录运行，需要现有 Python 虚拟环境和 Node，无需安装额外前端依赖：

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_visualization.py --validate-only
.\.venv\Scripts\python.exe scripts/evaluate_visualization.py --thresholds visualization_eval/thresholds.json
```

每次写入独立的 `outputs/visualization_eval/<时间戳>/`：

- `report.md`：中文指标表、阈值结果和逐检查点缺口。
- `report.json`：全部分子/分母、微平均、场景分组、缺口、来源哈希、实验统计。
- `observations.json`：真实投影图及真实前端函数读出的展示内容，可重复计算。

已有文件不会被覆盖。以下为命令格式，需将 `<上次运行目录>` 换成实际目录：

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_visualization.py --observations "<上次运行目录>/observations.json" --thresholds visualization_eval/thresholds.json
```

默认生成报告即退出 0，不将故意保留的质量缺口当作计算器崩溃。CI 可追加 `--fail-on-threshold`：阈值失败或样本不足均退出 2，数据/运行错误退出 1。`thresholds.json` 是首版候选目标，不是已经验证的产品 SLA；小分母会如实显示 `insufficient_data`。没有阈值配置则为 `not_configured`，不是通过。

## 数据集与评测边界

`visualization_eval/cases.json` 是 AI 草拟、待人工复核的构造回归集：8 场景、16 个时间检查点、48 条不同消息、32 个轨迹实例、75 项事实。包含 HC 五线筹备、支付故障、快闪活动、CRM 迁移、采购报价更正、GM 授权、共享/撤回证据和稀疏交接。

每个检查点分为 `snapshot` 与 `gold`：前者模拟意图系统已经接受的记录，后者来自对话的预期事实、轨迹边界、状态、阻塞和证据。生产投影器只读取 `snapshot`，Node 只读取生成的图，均接触不到 `gold`。验证器检查前缀顺序、标识唯一、证据有效性、字段一致性；无法自动证明人工语义判断正确。

这不是一次真实意图识别重跑，不是独立人工黄金集，也不是线上准确率估计。4 项刻意保留的输入缺口包括漏负责人、漏阻塞原因和旧预算残留，用来证明“测试确实能检出错误”。不能为了变绿，把预期改成当前输出。

正式评估识别模型时，应冻结独立人工标注，用真实识别输出替换快照并生成新版本数据集；按版本分开报告，保留模型、提示词、配置、消息前缀和识别运行记录。切勿把预期事实写回识别结果。当前 CLI 不会替你调用付费模型或读取真实群聊。

## 29 项确定性指标

除标为描述项的指标外，正确率/覆盖率越高越好，错误率越低越好。所有数值都带分子和分母，空分母为 `null`，汇总使用分子之和除以分母之和，而不是各场景百分比的平均。

| 维度 | 指标与算法 |
| --- | --- |
| 轨迹完整性 | `track_precision/recall`：通过记录引用集合的 Jaccard 最大权重一对一匹配后，匹配轨迹数 / 展示轨迹数或预期轨迹数。匹配不是语义正确的充分条件，要同时看聚合与事实指标。 |
| 聚合边界 | `grouping_pair_precision/recall`：正确同组记录对 / 展示或预期同组记录对；`duplicate_membership_rate`：同一记录多出的归属次数 / 总归属次数。单记录轨迹无配对分母，不能宣称聚合完美。 |
| 引用归属 | `evidence_assignment_precision/recall`：正确的“匹配轨迹—消息”链接 / 展示或预期链接；共享消息可支持多条轨迹，不能强迫唯一归属。 |
| 引用可用性 | `unavailable_evidence_rate`：被展示但不存在或已撤回的原话数 / 展示引用数；`evidence_text_integrity`：可用引用中展示原文与输入原文严格相同的条数 / 可用引用数。后者也会检出空白格式改变，不等于语义造假率。 |
| 信息覆盖 | `structured_fact_coverage`、`critical_fact_coverage`：阅读模型中正确呈现的类型化事实 / 全部或关键标注事实。精确完整字段匹配显式别名，不使用关键词命中。 |
| 当前断言 | `unsupported_assertion_rate`：无法被当前完整标注支持的类型化断言 / 展示断言。是封闭标注契约下的不支持率，不是开放语义“幻觉率”；漏标也可能使它升高。 |
| 信息可追溯 | `fact_evidence_coverage`：已呈现事实中，存在预期原话链接的事实 / 已呈现且标有证据的事实。这是轨迹级可追溯，不是逐句蕴含证明，必须与事实覆盖一起看。 |
| 进展与分工 | `progress_accuracy`：进展正确轨迹 / 全部预期轨迹；`known_owner_accuracy`、`known_deadline_accuracy`：负责人或约定时间正确 / 已知该字段的预期轨迹。漏展示计错，显式别名可接受，不猜相对日期。 |
| 当前阻塞 | `blocker_precision/recall`：正确标为业务受阻的轨迹 / 展示或预期受阻轨迹；`blocker_reason_coverage`：关注区呈现正确原因 / 有标注原因的当前受阻轨迹。GM 等待授权不自动成为业务阻塞。 |
| 过期状态 | `stale_blocker_rate`：过去受阻、当前已解除却仍显示受阻的轨迹 / 已解除的预期轨迹。历史风险保留不等于当前受阻。 |
| 阅读重点 | `attention_hit_rate`：关注类型正确，且满足可选的完整文案允许值 / 预期轨迹；`summary_target_hit_rate`：摘要呈现关键目标、交付或范围 / 含这类关键事实的预期轨迹。是内容选择代理指标，不是眼动或理解正确率。 |
| 原话兜底 | `quote_fallback_rate`：引用原话作摘要 / 展示轨迹，仅描述，不设单向质量阈值；`quote_integrity`：引用摘要可对应有效同主题原话 / 引用摘要。原话兜底不算已提取负责人、日期或阻塞。 |
| 卡片内容 | `card_generic_attention_rate`：未终结卡片中的注册空泛提示占比；`card_key_fact_coverage`：完整卡片内容输入对独立 `cardFacts` 标注的覆盖率。不是像素可见性、理解率或结构化事实提取率。 |
| 环图几何 | `card_overlap_rate`：相交卡片对 / 可能卡片对；`evidence_ring_violation_rate`：进入内环安全边界的证据 / 证据节点；`dangling_edge_rate`：端点不存在的边 / 总边数。 |

聚合使用源记录身份，不靠标题相似度来“猜中”答案。一对一匹配防止一个巨大的混合卡片同时获得多条轨迹的覆盖奖励；配对指标再检测混合和拆分。

断言评分只覆盖当前阅读模型实际使用的目标、交付、范围、负责人、时间、进展、执行状态、当前阻塞原因、执行步骤和约束。标题、历史变更、待核实风险与建议不混入当前事实分母；其语义与排版质量需要另做评测。精确匹配能检出金额更正、否定和错误状态，但不能自动判断任意改写是否等义。

2026-09-10 增补：`business_state_cases.json` 提供 5 个构造场景、8 个检查点，覆盖阶段等待、整体阻塞解除、确认回复、证据撤回和明确未开始。现有事实指标另接纳 `current_summary`、`next_step`、`gate_reason`、`gate_release_condition`、`gate_waiting_for`；只按真实前端 brief 使用的字段计分，原始图 JSON 中存在但未使用的字段不得分。阶段条件不能冒充整体阻塞原因。详见 `visualization_eval/business_state_cases.md`；新旧数据集分开报告，不替换旧分母。

几何检测复用真实布局和卡片尺寸，但不启动浏览器；尚未测量字体、文字截断、缩放后可读性、证据之间的碰撞、连线交叉或高亮交互的真实体验。函数耗时仅保留为本地诊断，不能替代首屏和交互时延。

## 逐项问题定位

报告保留 `missing_fact`（预期值、字段、依据消息）、`unsupported_assertion`（实际断言）、`attention_miss`、`evidence_text_mismatch` 和未匹配轨迹。

- `presentation_or_alignment`：可在相关输入记录中找到相同精确字段，但阅读模型没有呈现，优先查聚合或展示。
- `undetermined_input_or_annotation`：简单的来源核对没有找到相同值，需人工确认输入、别名和标注；不自动怪罪 LLM。

数据集哈希必须与观测一致；检查点不得缺失、重复、错群或错快照。`sourceHashes` 记录生成观测时的代码，`evaluationSourceHashes` 单独记录本次评分代码，避免复算时混淆版本；历史观测不会被冒充为当前代码的新运行。修改标注后必须重新生成观测。导入 JSON 是可信评测材料，不是具备防篡改签名的外部证明。

## 用户阅读实验

`visualization_eval/reading_questions.json` 提供待复核题目、答案要点及证据。实验题和标准答案不应同时展示给参与者；由另一位评估者按规则填写 `correct`。题库用于测试能否找到当前卡点、区分旧状态、识别变化及追溯依据，不使用 LLM 自评来代替人类理解。

`study_observations.template.json` 是空数组，不包含虚构参与者。实际观测格式如下，仅为字段示意，不是已采集数据：

```json
[
  {"participantId":"匿名编号", "caseId":"案例ID", "questionId":"题目ID",
   "condition":"orbit", "correct":true, "completed":true,
   "durationMs":24000, "evidenceFound":true, "evidenceDurationMs":16000}
]
```

`condition` 为 `chat`、`list`、`orbit`。同一个参与者/案例/题目/条件只允许一条观测；未完成或答错均留在正确率分母。可选的证据查找结果未填则单独显示未报告数。

计算每种条件的答题正确率、完成率、耗时中位数/P95、证据定位成功率及耗时；同一参与者/案例/题目与原聊天条件严格配对。节时比例逐对计算 `(聊天耗时－脑图耗时) / 聊天耗时`，仅纳入双方均答对、完成且原聊天耗时大于 0 的配对，并报告所有排除原因。负节时率意味着更慢。

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_visualization.py --study-records "<实际实验数据.json>" --study-questions visualization_eval/reading_questions.json
```

题目注册表用于约束题目 ID 及其案例归属，不会替人判断答案。重复阅读可能产生学习效应：需在实验设计中平衡展示顺序，或使用难度相当的不同题目。统计是描述性的，不作因果或显著性宣称。初版不测量审美舒适度、留存率等尚未采集的感受指标。

## 真实浏览器性能

`performance_observations.template.json` 同样为空。由独立浏览器测试采集以下字段，示例仅展示格式：

```json
[
  {"runId":"一次观测编号", "scenarioId":"五轨迹场景", "operation":"focus",
   "success":true, "durationMs":120, "nodeCount":20,
   "environment":"固定设备/浏览器版本/视口/缓存条件"}
]
```

`operation` 为 `load`、`focus`、`update`。采集前固定起止条件，例如开始请求至脑图首次可见并可操作；点击轨迹至高亮完成；新消息确认至对应节点更新。不同条件不能混算。采集方负责重复记录去重，一个 run 可包含不同操作。

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_visualization.py --performance-records "<实际浏览器计时.json>"
```

按操作、场景、环境和节点数分别计算所有尝试的成功率及仅成功尝试的 P50/P95，同时报告失败数。超时不能因提前结束而被当作“快速渲染”。分位数使用排序后线性插值 `h=(n−1)×p`；少量观测的 P95 只能用于诊断，不足以证明性能 SLA。

两类数据缺失时返回 `no_data` 和空分母，不会自动生成结果。报告保留输入哈希；复现实验统计时需保存原始匿名观测文件与实验条件。

## 代码与测试入口

- `gmagent/visualization/evaluation/dataset.py`：数据契约验证。
- `metrics.py`：轨迹匹配、27 项指标、微平均与阈值。
- `runner.py`：真实生产投影、Node 观测、快照绑定、报告。
- `study.py`：外部用户实验和浏览器性能统计。
- `scripts/observe_visualization.mjs`：复用真实前端阅读模型和环形布局，不接触答案。
- `scripts/evaluate_visualization.py`：单一 CLI 入口。

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_visualization_eval_metrics.py tests/test_visualization_eval_integrity.py tests/test_visualization_eval_runner.py tests/test_visualization_eval_questions.py tests/test_visualization_study.py -q
node --experimental-default-type=module --test tests/visualization-observer.test.mjs
```

测试通过证明计算器按契约处理正反例，不等于被测产品所有指标通过。单元测试明确注入错误聚合、错误负责人、否定断言、过期阻塞、引用伪造、空预测、错误分母和样本不足，避免只验证全绿路径。

## 首次验证记录（2026-09-08）

最新基线位于 `outputs/visualization_eval/20260908-221729-096394/`。实际观察 16 个检查点：事实覆盖 71/75、关键事实覆盖 68/72、阻塞原因覆盖 4/6、阅读模型关注点命中 30/32、未支持断言 1/130。保留的旧预算及字段缺失均被检出；不存在引用泄出 0/78、卡片重叠 0/28、内外环违规 0/71。

候选阈值结果为 `failed`，其中低分母的聚合配对、已解除阻塞和原话兜底项目也显示 `insufficient_data`。这正是含预设错误的构造集结果，不是线上识别准确率。人工阅读和浏览器性能均为 `no_data`。

验证通过：137 项 Python 评测测试、14 项新增 Node 观测测试，另有 80 项原有 Python 脑图测试和 74 项原有前端测试，共 305 项相关测试。后端回归使用独立临时数据库，未使用生产群聊数据库。
