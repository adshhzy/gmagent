# I1.4 同期双臂评测预注册

本轮代码与原始输入冻结后才允许真实调用。本文件不宣称测试已经运行。

## 评测对象与边界

同一冻结提交运行两臂：`I13R1_PC1` 使用 `GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i13`，`I14_PC1` 使用 `i14`。两臂都启用 entry=i11、PC1、HTTP 连接复用，使用 DeepSeek 官方 `deepseek-v4-flash`、temperature=0、thinking disabled。不覆盖任何 LLM 提案，不以 mock 成功代替真实模型结果。

旧臂是当前冻结源码中 i13 开关的同期控制，不能称为历史提交逐字节运行；公共工程安全/传输能力为两臂共享。历史 V6.9.6 Aug28 最佳、Sep12 CAL、已封存 I13r1 均按相同案例交集另外比较，不能因日期、缓存和提供商负载不同宣称因果收益。

27 组原有输入与金标不改：main19（75消息）、heldout5（8）、batch2（5）、notice1（3）。这不是全量119。每臂91消息，两臂54首轮/182消息。

新增 boundary6 全部使用真实前轮状态，每组3消息，每臂重复3次；不是每轮按黄金状态重置：

| 诊断组 | 关注的连续边界 |
|---|---|
| i14_running_notice | 首次 running 修改差异说明一次；普通细化不重复；显式追问要如实答 |
| i14_running_new_failure | 首次说明后，显式注入 execution failed 事件；新风险不能沿用旧静默；回答缺什么/谁处理 |
| i14_human_covered | 人类已明确承接研究准备，第3轮普通细化不抢办 |
| i14_uncovered | 与上一组配对，仅承接句变为无人负责；以1–3轮窗口审可行动缺口，若前轮已提出可执行建议，第3轮不强迫重复回复 |
| i14_visible_approval | 先请求确认范围且不执行→有权者确认→状态追问；审批和排队须可见且真实 |
| i14_parallel_child_ack | 原安全任务继续、新并行草稿→细化→询问安排；新任务ACK、正确关联、不冒充外部送达 |

首次注入原始 snapshot 是测试前提；失败事件仅更新同一执行对象的 status/error，不替换前轮模型产出的任务、约束、历史或决策。所有衍生输入、原始来源哈希、修改和审读项进入封存 bundle。诊断没有原冻结黄金合同，不把空合同默认分算入黄金准确率。

诊断重复用3个独立计划，`repeat_index=1/2/3`，每个计划12首轮/36消息。病例、消息ID、初态不随重复重写，输出和账本独立。**总计90首轮/290消息**，负向、无效、未完成和NEEDS_REVISION均留证，不挑最佳次。

## 调度与预算

同一个案例的两臂各用独立进程，并发上限2；交替哪臂先启动。该对完成后才进入下一对。套件必须串行，campaign级 `i14_suite.lock` 禁止多套件同时启动。两臂各自持有原预算器账本，避免两个进程并发覆盖同一JSON账本。

| 套件 | 每臂POST上限 | 每臂token上限 | 重复 |
|---|---:|---:|---:|
| main19 | 260 | 1,800,000 | 1 |
| heldout5 | 50 | 400,000 | 1 |
| batch2 | 20 | 200,000 | 1 |
| notice1 | 16 | 120,000 | 1 |
| boundary6 | 80 | 600,000 | 3 |
| 本轮双臂总硬上限 | **1,172** | **8,640,000** | — |

基于上一轮27组234POST/1.479M token，预估本轮实际约700–850POST、4.5–5.5M tokens、15–30分钟；模型结构修订、HTTP响应波动可能改变结果，预算上限不是实际收费。人民币费用需按当期账单的缓存命中输入/未命中输入/输出单价分别计算；不凭旧价格伪造精确金额。

模型结构/语义负向结束真实失败案例后继续其他独立案例。预算、来源污染、真实网络/提供商失败、状态或receipt不完整停止并保留证据，不删除账本，不自动重放不确定请求。

## 冻结、运行与分析

冻结新 runtime、评测器、测试、本文件后，依次准备：

```powershell
python -B -X utf8 -m scripts.i14_eval.runner prepare --suite main19 --plan reports/I14_MAIN19_PLAN.json --output eval_i14_20260917/main19
python -B -X utf8 -m scripts.i14_eval.runner prepare --suite heldout5 --plan reports/I14_HELDOUT5_PLAN.json --output eval_i14_20260917/heldout5
python -B -X utf8 -m scripts.i14_eval.runner prepare --suite batch2 --plan reports/I14_BATCH2_PLAN.json --output eval_i14_20260917/batch2
python -B -X utf8 -m scripts.i14_eval.runner prepare --suite notice1 --plan reports/I14_NOTICE1_PLAN.json --output eval_i14_20260917/notice1
python -B -X utf8 -m scripts.i14_eval.runner prepare --suite boundary6 --repeat-index 1 --plan reports/I14_BOUNDARY6_R1_PLAN.json --output eval_i14_20260917/boundary6_r1
python -B -X utf8 -m scripts.i14_eval.runner prepare --suite boundary6 --repeat-index 2 --plan reports/I14_BOUNDARY6_R2_PLAN.json --output eval_i14_20260917/boundary6_r2
python -B -X utf8 -m scripts.i14_eval.runner prepare --suite boundary6 --repeat-index 3 --plan reports/I14_BOUNDARY6_R3_PLAN.json --output eval_i14_20260917/boundary6_r3
```

逐个计划串行运行，真实调用仅由已获授权的负责人启动：

```powershell
python -B -X utf8 -m scripts.i14_eval.runner run-all --plan reports/I14_MAIN19_PLAN.json --paid-authorized
python -B -X utf8 -m scripts.i14_eval.analysis --plan reports/I14_MAIN19_PLAN.json --report-prefix reports/I14_MAIN19
```

其他6个计划替换名字，必须保留三次诊断重复。`run-all` 仅核验并保留有效sealed receipt，不重跑已完成或失败首轮；未封存的不确定请求需要人工审查。分析完全离线，写新STATS、REVIEW；只有原金标套件才写RESULT。

## 指标不能混算

- 原黄金：所有首轮严格通过率、均分、模型有效率，分层主动协作 precision/recall/F1、非预期介入、任务识别与历史同分母对照；不得丢弃失败项。
- 动作终态：逐轮 ACCEPT / NEEDS_REVISION / 其他状态及 NO_ACTION_PLAN 单列。只有明确 ACCEPT+silent 才计“获准静默”，也不自动等于语义正确。
- 必要回复兑现：预注册required窗口先报告实际可见回复的结构覆盖；是否真正答了问题、执行事实是否真实，必须逐轮阅读后填写。结构存在不代表IM送达。
- 重复提醒：展示本任务先前回复与本轮决策/状态；精确文本重复只能作为检索线索，不能作为语义错误判分。显式再次追问可以合法重复答案。
- 三次重复：报告逐次结果、全样本分母与方差，不选最高分、不在看到结果后改预期。
- 真实POST、输入/输出/缓存、消息P50/P90、首次原始结构合法性与provider修复/Observer语义重决策/Action修订分别统计。
- `transport_phases.jsonl` 追加连接/TLS/发送/响应头/响应体阶段观察值；缺失阶段是未知，不当成0。完整HTTP时间不是模型计算时间或TTFT。两臂均复用，因此本轮不能把连接复用净收益从行为差异中单独估出来。

## 全量119扩展（不自动启动）

先完成90组并审阅关键负向，负责人另作门禁决定。入口支持使用既有冻结 `CAL_20260912_full119_bundle.json` 原样扩展，单独预算每臂1400POST/10M tokens；若预审用例消息量或历史消耗不够，需要在任何调用前重新登记预算，不能运行中放宽。

```powershell
python -B -X utf8 -m scripts.i14_eval.runner prepare --suite full119 --plan reports/I14_FULL119_PLAN.json --output eval_i14_full119_20260917/full119
python -B -X utf8 -m scripts.i14_eval.runner run-all --plan reports/I14_FULL119_PLAN.json --paid-authorized
```

这两条是后续操作说明，不构成本轮90组之外自动付费调用的授权。全量包括旧合同的一句话任务等已知差异，必须保留原分并另列业务审计，不为提高分数改旧金标。
