# I1.3：长聊连续交互的冻结对照评测

日期：2026-09-17。隔离目录 `D:/dev/MAOS/gmagent-v696-narrow-20260915`；父提交 `fdda1b96`。
不改变其他 checkout、服务端口、真实会话或任务执行服务。本文件登记方法，不预先宣称结果通过。

## 同日主对照

两臂都使用官方 DeepSeek `deepseek-v4-flash`、关闭思考、temperature=0、entry=i11、PC1启用。
真实开关为 **`GM_AGENT_LIFECYCLE_CONTRACT_VERSION`**：

- `I12_PC1`：值 `i12`。
- `I13_PC1`：值 `i13`。

两臂处于同一冻结提交，共用工程安全修复；不是分别 checkout 旧/新版本。历史报告另列，不能把不同时段差异作为纯因果结论。

| 套件 | 固定规模 | POST上限 | token上限 |
|---|---:|---:|---:|
| main19 | 19×2臂，75条消息/臂 | 450 | 3,500,000 |
| heldout5 | 5×2臂，8条消息/臂 | 100 | 800,000 |
| batch2 | 2×2臂，2/3条消息的真实批入口 | 40 | 300,000 |
| 事实×提示词 | 3个请求×2×2，12次首轮 | 16 | 200,000 |

主对照共52次首轮会话尝试。连续测试消费实际前轮状态，不按金标逐轮重置；批量测试仍实际调用一次 `ingest_message_batch`，内部重新理解、修复等全部物理请求计费。预算是硬上限，不是承诺实际消耗；已知实际用量与保守预留分别记录。

原 main19、heldout5、batch2 输入、目录和旧金标不变，保留集直接复用上轮封存的派生 bundle。不能称为全球从未见过的新测试集；它不用于本轮提示词编辑，但存在历史测评暴露。

模型语义负向、结构失败只结束对应失败案例并保留证据，继续后面的独立案例。提供商/网络错误、预算耗尽、源码污染、隔离失效仍硬停；不得自动重复不确定请求、重置账本或挑选高分。运行器只复用已严格核验完整 receipt 的首轮结果。

## 最小事实×prompt对照

使用上轮 I1.2 已封存的首个 Arbiter 请求：

1. c01 第2条：排队任务首次字数修改。
2. c13 第3条：排队任务连续补充，历史已有回执。
3. c06 第1条：确实 running 的任务追加交付物。

每个完整原始 provider request 生成 `F12_P12/F13_P12/F12_P13/F13_P13` 四个请求。只改变 `trusted_action_facts.lifecycle_contract` 和 system prompt；同一 schema、max_tokens、Observation、目录、消息和近期互动全部保持。旧 prompt 必须与原始请求逐字可复现，原 seed 与所有新请求、schema、源码均有 hash。

新事实和提示词只调用实际 runtime 的 `attach_lifecycle_facts/lifecycle_instructions`，没有评测器另造语义规则。交叉单元可能出现新旧合同形状冲突，这正是诊断信息，不是部署配置。新历史检索/未决义务变化**不在此隔离诊断中改变**，由完整会话对照覆盖。

这里没有任务提交、Agent执行，也不执行PC1输出归一化；只保留原始返回及与实际提交 schema 的匹配结果，随后审读语义。原始结构合法不等于正确回复。12个首轮都运行，模型输出不正确也不停止；不使用修复调用或自动重跑。中断时保留预算和原始日志，不自动续跑不确定请求。

## 源码冻结后执行

先提交全部 runtime、测试、实验代码和本文，再 prepare。未提交的 runtime 会被拒绝。不要在冻结前发起付费调用。

在隔离工作目录执行（可将 `python` 替换为项目虚拟环境 Python）：

```powershell
python -B -X utf8 -m experiments.independent_entry_i13.runner prepare --suite main19 --plan reports/INDEPENDENT_ENTRY_I13_MAIN19_PLAN_20260917.json --output eval_i13_20260917/main19
python -B -X utf8 -m experiments.independent_entry_i13.runner prepare --suite heldout5 --plan reports/INDEPENDENT_ENTRY_I13_HELDOUT5_PLAN_20260917.json --output eval_i13_20260917/heldout5
python -B -X utf8 -m experiments.independent_entry_i13.runner prepare --suite batch2 --plan reports/INDEPENDENT_ENTRY_I13_BATCH2_PLAN_20260917.json --output eval_i13_20260917/batch2
python -B -X utf8 -m experiments.independent_entry_i13.factorial prepare --plan reports/INDEPENDENT_ENTRY_I13_FACTORIAL_PLAN_20260917.json --output eval_i13_20260917/factorial

python -B -X utf8 -m experiments.independent_entry_i13.runner run-all --plan reports/INDEPENDENT_ENTRY_I13_MAIN19_PLAN_20260917.json --paid-authorized
python -B -X utf8 -m experiments.independent_entry_i13.runner run-all --plan reports/INDEPENDENT_ENTRY_I13_HELDOUT5_PLAN_20260917.json --paid-authorized
python -B -X utf8 -m experiments.independent_entry_i13.runner run-all --plan reports/INDEPENDENT_ENTRY_I13_BATCH2_PLAN_20260917.json --paid-authorized
python -B -X utf8 -m experiments.independent_entry_i13.factorial run --plan reports/INDEPENDENT_ENTRY_I13_FACTORIAL_PLAN_20260917.json --paid-authorized
```

无付费离线校验：`python -m pytest tests/test_i13_eval.py tests/test_i12_eval.py`。临时输出、receipt 和所有 budget 文件位于新目录，不覆盖旧结果。

## 评分、指标与人工式审读

完成 main19 或 heldout5 后：

```powershell
python -B -X utf8 -m experiments.independent_entry_i13.analysis --plan reports/INDEPENDENT_ENTRY_I13_MAIN19_PLAN_20260917.json --score-report reports/INDEPENDENT_ENTRY_I13_MAIN19_RESULT_20260917.json --stats-report reports/INDEPENDENT_ENTRY_I13_MAIN19_STATS_20260917.json --review-report reports/INDEPENDENT_ENTRY_I13_MAIN19_REVIEW_20260917.json
```

heldout5 替换对应名字。严格评分、模型有效率、主动协作 precision/recall/F1、非预期介入、分层分母、真实 POST/token/cache、消息 P50/P90、首次原始结构合法率和修复类别复用旧分析逻辑。历史 Aug28最佳、Sep12校准、上轮I1.1/I1.2只比较相同案例交集；无交集明确为空，不填零准确率。

`REVIEW` 只列每条真实可见回复、先前可见回复、原消息与实际执行信封。可见动作数是机械计数；重复 ACK、重新授权是否多余、执行状态是否虚构必须逐条结合上下文审读，不能以命中“收到”“确认”“运行”词语计算语义准确率。明确区分合理首次回执、用户新追问、新风险/新授权、重复未决问题、普通补充刷屏和错误执行状态。

重点审读 c01/c07/c13 是否消除 queued→running 错误、长聊重复确认，同时 c04不虚构验收、c06保留全部约束、c08重试真实回执不回退；保留集 pending、parallel_child及批量中文别名/真人指向继续检查。旧金标与正式任务/友好回执合同的差异单列，不改旧分、不以工作流成功替代模型正确。
