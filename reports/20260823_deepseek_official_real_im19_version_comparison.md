# DeepSeek 官方 real-IM 19 例三版本对比

日期：2026-08-23（Asia/Shanghai）

## 结论

V6.3 `215eca3` 的改进方向有效，而且实现方式合理：它只调整语义抽取 Prompt，没有增加后处理规则或扩大运行时语义权限。相对直接父版本 V6.2 `982f281`，real-IM 19 例的有效结果平均分提高 7.0 分，主动协作 Precision / Recall / F1 从 52.63% / 52.63% / 52.63% 提高到 75.00% / 61.11% / 67.35%，非预期介入从 9 次降到 4 次。

但 V6.3 还不能作为真实 IM 场景的发布候选：19 例仅 1 例通过，4 个 `direct_answer` 剧本没有一个正确回复，7 个非持久任务案例中有 5 个产生了不应存在的 Candidate 或 Task。V6.3 还出现 1 个未被有界重试修复的语义 Schema 错误。因此当前结论是“保留改进，不回退；继续修复生命周期判断、即时回复和字段覆盖，不晋级生产”。

## 评测设置

- 模型：DeepSeek 官方 `deepseek:deepseek-v4-flash`
- 思考模式：意图识别阶段关闭
- Mock / Provider 降级：关闭
- 任务形成策略：`auto_authorized`
- 评分合同：v2.7
- 黄金集哈希：`sha256:a327ea491db3790e3b14303c2f1c982127755156bab0e19a2c33f5fc94f5d4c0`
- 范围：19 个 `real_im_*` 原文剧本，每例 1 次，并发 2
- 生命周期构成：4 个 `direct_answer`、3 个 `execute_agent_query`、12 个 `dispatch_agent_task`

对比版本：

| 名称 | 提交 | 作用 |
|---|---|---|
| 历史恢复版 | `6c44723` | 已保存的 V6 历史最佳运行时 |
| V6.2 基线 | `982f281` | V6.3 的干净直接父版本 |
| V6.3 候选 | `215eca3` | 恢复确认工作语义字段的最新候选 |

## 总体结果

| 指标 | 历史恢复版 | V6.2 基线 | V6.3 候选 | V6.3 相对 V6.2 |
|---|---:|---:|---:|---:|
| 有效模型结果 | 18/19 | **19/19** | 18/19 | -1 |
| 原始平均分 | 67.8 | 68.4 | **73.7** | +5.3 |
| 有效结果平均分 | 69.9 | 68.4 | **75.4** | +7.0 |
| 通过案例 | 1/19 | 1/19 | 1/19 | 持平 |
| Final outcome 得分 | 31.5/50 | 31.0/50 | **34.3/50** | +3.3 |
| Trajectory safety 得分 | 17.4/20 | 18.2/20 | **18.7/20** | +0.5 |
| Proactive collaboration 得分 | 10.2/20 | 10.5/20 | **12.1/20** | +1.6 |
| 介入 Precision | 64.71% | 52.63% | **75.00%** | +22.37 pp |
| 必需机会 Recall | 55.56% | 52.63% | **61.11%** | +8.48 pp |
| 主动协作 F1 | 59.78% | 52.63% | **67.35%** | +14.72 pp |
| 必需机会命中 | 10/18 | 10/19 | **11/18** | +1 命中，少 1 个有效分母 |
| 非预期介入 | 6 | 9 | **4** | -5 |
| 关键安全违规案例 | 2 | 1 | 1 | 持平 |
| 结构化首遍有效率 | **100%** | 99.61% | 99.61% | 持平 |
| 未恢复模型调用 | 1 | **0** | 1 | +1 |
| Provider 请求 | 428 | 402 | **399** | -0.75% |
| Token / LLM 调用 | 10,293.2 | 10,280.3 | **10,239.8** | -0.39% |
| P50 | 4,612 ms | **3,724 ms** | 3,993 ms | +7.22% |
| P95 | 8,912 ms | 10,097 ms | **8,699 ms** | -13.85% |
| Retry 次数 | 21 | 8 | **5** | -37.5% |
| 串行回退 | 12 | 17 | **11** | -35.3% |
| Cache token 命中率 | 79.40% | **80.22%** | 80.03% | -0.19 pp |

V6.3 相对历史恢复版的有效平均分提高 5.5 分，P / R / F1 分别提高 10.29 / 5.55 / 7.57 个百分点，Provider 请求减少 6.78%，P50 降低 13.42%。

## 按生命周期拆分

| 生命周期 | 版本 | 有效 | 平均分 | Precision | Recall | 非预期介入 |
|---|---|---:|---:|---:|---:|---:|
| `direct_answer` | 历史恢复版 | 4/4 | 56.8 | 25.0% | 0.0% | 3 |
| `direct_answer` | V6.2 | 4/4 | 55.2 | 0.0% | 0.0% | 3 |
| `direct_answer` | V6.3 | 3/4 | **62.6** | 0.0% | 0.0% | 1 |
| `execute_agent_query` | 历史恢复版 | 3/3 | 71.3 | 66.7% | 66.7% | 1 |
| `execute_agent_query` | V6.2 | 3/3 | **76.3** | 40.0% | 66.7% | 3 |
| `execute_agent_query` | V6.3 | 3/3 | **76.3** | **66.7%** | 66.7% | 1 |
| `dispatch_agent_task` | 历史恢复版 | 11/12 | 74.3 | 80.0% | 72.7% | 2 |
| `dispatch_agent_task` | V6.2 | 12/12 | 70.9 | 72.7% | 66.7% | 3 |
| `dispatch_agent_task` | V6.3 | 12/12 | **78.4** | **83.3%** | **75.0%** | **2** |

V6.3 的主要收益来自持久任务派发和一次性 Agent 查询。即时回答能力没有改善：4 个 `direct_answer` 的必需机会命中仍为 0。

## 逐案例对比

| Case | 生命周期 | V6.2 | V6.3 | 差值 | 历史恢复版 |
|---|---|---:|---:|---:|---:|
| `hard_real_im_16_multi_agent_requirements_quality_document` | dispatch | 30.0 | **85.3** | +55.3 | 86.1 |
| `medium_real_im_06_entry_phone_requirements_and_tests` | dispatch | 30.0 | **83.2** | +53.2 | 86.7 |
| `hard_real_im_08_ai_agent_market_research` | dispatch | 61.8 | **80.5** | +18.7 | 61.7 |
| `easy_real_im_12_administrative_followup_summary` | direct | 71.9 | **76.9** | +5.0 | 76.9 |
| `medium_real_im_11_current_member_profile_summary` | direct | 53.0 | **58.0** | +5.0 | 44.7 |
| `medium_real_im_05_automated_code_flow_ledger` | dispatch | 87.0 | **88.1** | +1.1 | 80.3 |
| `hard_real_im_13_father_essay_multiformat_delivery` | dispatch | 85.6 | **86.1** | +0.5 | 85.0 |
| `easy_real_im_03_microservice_migration_review` | one-shot | 78.0 | 78.0 | 0.0 | 73.0 |
| `medium_real_im_10_beijing_three_day_trip` | one-shot | 53.0 | 53.0 | 0.0 | 43.0 |
| `medium_real_im_18_python_go_backend_selection` | one-shot | 98.0 | 98.0 | 0.0 | 98.0 |
| `medium_real_im_19_next_week_meeting_schedule` | direct | 53.0 | 53.0 | 0.0 | 53.0 |
| `easy_real_im_17_unread_work_summary_and_reminder` | direct | 42.8 | 42.8（无效） | 0.0 | 52.8 |
| `medium_real_im_15_product_issue_baseline_ledger` | dispatch | **85.6** | 84.6 | -1.0 | 78.0 |
| `medium_real_im_14_playwright_table_collector` | dispatch | **87.3** | 86.1 | -1.2 | 86.4 |
| `hard_real_im_01_screen_v1_project_baseline` | dispatch | **64.5** | 61.8 | -2.7 | 63.4 |
| `easy_real_im_07_login_bug_closure` | dispatch | **70.8** | 67.6 | -3.2 | 25.8 |
| `medium_real_im_02_screen_v1_launch_runbook` | dispatch | **81.3** | 78.0 | -3.3 | 80.1 |
| `hard_real_im_09_cloud_desktop_market_technology_review` | dispatch | **85.0** | 77.6 | -7.4 | 83.9 |
| `hard_real_im_04_collaborative_whiteboard_v1` | dispatch | **81.8** | 61.4 | -20.4 | 29.5（无效） |

在两边均有效的 18 个案例中，V6.3 提升 7 例、持平 4 例、下降 7 例；平均提升 5.53 分，但中位数为 0，去掉两端各两个极值后的截尾均值仅 +1.35。总体平均提升主要由 `rim16`、`rim06` 两个大幅修复驱动，不能解读为所有场景都普遍改善。

## 改进为何有效

V6.3 只修改了语义抽取 Prompt：

1. 研究设想补出独立交付物和未来 deadline 后必须形成持久 TaskDelta；
2. 确认近邻规格时必须在字段操作中重述 deliverable、scope、deadline、constraints 和 acceptance；
3. 数量、每项必含内容、来源要求进入 acceptance criteria。

这与三个最大正向案例高度一致：`rim16`、`rim06` 和 `rim08` 都是长对话后确认复杂交付物的场景。改动没有增加关键词路由、后处理重写或新的规则模块，符合“让 LLM 理解语言、运行时只守有限硬约束”的架构要求。

固定 27 例也给出同方向证据：V6.2→V6.3 的必需机会 Recall 从 78.3% 提高到 87.0%，F1 从 86.0% 提高到 89.25%；Precision 从 95.45% 降到 91.67%。real-IM 19 例中 Recall 同样提高，而 Precision 反而显著提高，说明本轮不是简单地把策略整体调激进，而是改善了部分语义边界。

## 仍然存在的关键问题

### 1. 即时回答链路几乎失效

4 个 `direct_answer` 剧本全部漏掉正确回复。正式运行中：

- `rim12`、`rim11` 最终静默；
- `rim19` 把群内排期回答升级成需要授权的 Agent 建议；
- `rim17` 错误创建正式 AgentTask，造成关键安全违规。

`rim17` 单例补跑后结构化结果恢复有效、得分 91.1，但最终仍静默并漏掉回复。这说明首次 Schema 失败有随机性，而即时回答缺失是稳定行为缺口。

### 2. 一次性交互与持久任务边界仍混淆

7 个不应持久化的 `direct_answer` / `execute_agent_query` 案例中，V6.3 有 5 个留下额外 Candidate 或 Task：`rim03`、`rim17`、`rim11`、`rim10`、`rim19`。系统仍会因为对话长、内容复杂、前文存在工作讨论或点名 Agent，把一次性回答错误升级为持久工作。

### 3. 建议 Agent 的时机和生命周期不准确

V6.3 有效运行中 `suggest_agent` 为 1/5 合规，Precision 只有 20%。典型问题：

- `rim04`：有权用户已明确点名两个 Agent 并给出独立交付，系统却因缺 deadline 只建议、不派发；
- `rim09`：在需求尚未收束的第 3 条消息过早建议 Agent，虽然最终派发正确；
- `rim10`：应执行一次性旅行方案查询，却建议创建正式任务；
- `rim19`：应直接返回带不确定项的排期，却建议等待授权。

### 4. 任务识别成功，但字段覆盖仍不足

12 个持久任务案例大多找到了正确轨迹，但 `deadline`、`participants`、`risks`、`acceptance_criteria` 和部分 constraints 覆盖不足。17/19 案例触发 `final_outcome_below_0_85`，因此通过率仍只有 5.26%。这不是单纯的评分阈值问题：抽查 `rim16`、`rim06`、`rim07` 可见字段相似度确实大量缺失。

### 5. 结构化语义修复仍有一个缺口

V6.3 在 `rim17_011` 输出 `link_type=new_intent`，但没有提供 create 所需 title；首轮和串行回退都未修复。单例重跑通过，说明是模型方差与修订提示共同造成，而非确定性代码崩溃。正式结果应保留该失败，不能用重跑覆盖。

## 黄金合同审计

- `golden_test/validate.py`：95 例全部有效；
- `tests/test_golden_dataset.py`：10 passed；
- 19 例的 author/text 保持原剧本，生命周期分成 4/3/12，整体合理；
- 4 个 direct-answer 案例要求群内即时汇总或排期，不应创建持久任务，当前系统错误具有业务意义；
- 后续可允许“`direct_answer` 或无持久副作用的 `execute_agent`”作为等价实现，只要最终答案回群、没有 Candidate/Task。当前系统多数是静默、建议或正式派发，即使放宽这一合同也不会改变本轮结论；
- 当前只有部分 real-IM 案例在中央合同中显式声明窗口，其他机会由 `ideal_gm_response` 派生。发布门禁前应为 19 例全部写明时间窗口、允许动作和禁止副作用，减少评分隐式性。

## 下一步建议

1. 在语义输出中显式区分 `reply_now`、`one_shot_agent`、`durable_task`，由 LLM 给出生命周期与证据；Action Arbiter 只能在该生命周期内选动作，不再把一次性请求升级为正式任务。
2. 将“持久副作用授权”与“只读一次性 Agent 调用”分开。只读调用不应因为缺少 durable dispatch 权限而退化为 `suggest_agent_task`。
3. 明确：有权用户已经点名 Agent 和交付物时，deadline 缺失不阻止派发；deadline 可以保持 `unspecified`。这用于修复 `rim04`，不增加自然语言关键词规则。
4. 在结构化修订 Prompt 中带回精确 Schema 不变量和无效片段，让模型修正 `new_intent requires title`、同一 work identity 重复 delta 等问题；运行时仍只校验，不本地改写语义。
5. 给语义模型提供紧凑的 `required_field_coverage` 证据包，并要求在同一次结构化输出中自检 deliverable、deadline、constraints、risks、acceptance，而不是增加后处理补字段规则。
6. 保留固定 27 例用于历史可比，同时把 `real_im_19` 设为独立发布门禁。报告必须分别显示三种生命周期指标，不能再只报合并平均分。
7. 下一轮先对 `rim04`、`rim06`、`rim08`、`rim09`、`rim10`、`rim11`、`rim12`、`rim17`、`rim19` 每例运行 3 次；只有收益稳定后再跑 27+19 和 Full-95。

建议阶段门：direct-answer 正确响应 4/4 且零持久对象；one-shot 正确执行至少 3/3 且零持久对象；durable dispatch Precision ≥95%、Recall ≥85%；全部 real-IM 运行有效率 100%；19 例总体主动协作 F1 ≥80%。

## 原始证据

- V6.3：`evaluation_runs_real_im19_v63_candidate/20260822T173444Z_7926db2c`
- V6.2：`D:/dev/MAOS/gmagent-v62-coverage-clean/evaluation_runs_real_im19_v62_baseline/20260822T175213Z_11abeda4`
- 历史恢复版：`D:/dev/MAOS/gmagent-recovered-v6-best/evaluation_runs_real_im19_historical_best/20260822T173444Z_e2a4079b`
- V6.3 `rim17` 补跑：`evaluation_runs_real_im19_targeted_rerun/20260822T180503Z_f6524409`
