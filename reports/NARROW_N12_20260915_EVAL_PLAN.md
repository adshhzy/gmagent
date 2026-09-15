# N1.2 调度边界修复：续测预注册

2026-09-15。用户授权最小修复并继续测评。本文件在本轮真实调用前建立；编写时 LLM 调用为 0。修改仅在隔离 checkout `D:/dev/MAOS/gmagent-v696-narrow-20260915`，不部署、不重启其他服务、不执行外部 Agent 或投递真实 IM。

## 1. 冻结和公平对照

- 保留原冻结12例、每臂46条消息、每例完整连续会话。不得截短闲聊负控，不得按金标重置中间状态。
- 只读 `reports/NARROW_20260915_bundle.json` 的逻辑摘要为 `eb7387ec88499dd3a69b884800782e6fb8e822765a381ba665fba9079469a313`；文件字节摘要为 `013a67d9bb5eb1248f37a07aee753646692f7980ce7a6842f0f5647c6a2a74c9`，二者不是同一种计算。
- `scripts/narrow_entry_eval.py` 保持不变，SHA256 `21c0c98e7c4e449763b91525bb2044c5787ad12e30389d2736a089deeb417630`。
- 修复后先通过离线测试，再提交 runtime，记录真实完整 commit 和 runtime manifest；不使用尚未提交/不干净的 runtime 付费测评。每例运行前后 runtime 哈希必须相同。
- 每例 OFF → N1，各独立进程，concurrency=1。N1 是工具臂名，本轮应在报告标为 N1.2，不能误标为先前 N1.1。同冻结 commit 的 OFF 必须经离线校验证明新增边界受 feature flag 隔离；不得默默修改 OFF 行为。
- 官方 `deepseek-v4-flash`、thinking disabled、temperature 0；两臂仅进程设置 `NO_PROXY=api.deepseek.com`，不改代理系统配置、模型、端点、provider 或 mock 策略。
- 独立 scorer commit `7ad263b4b5f9befa07748236c8da8c30c1c046fe`，schema 2.19 / contracts 2.9。不修改金标、旧报告或旧模型返回。

## 2. 先做边界门禁，再补齐同12

本轮改变顺序的唯一目的是先确认明确失败及过度介入负控，不按本轮成绩挑选案例。下列每例仍各臂一次；前4对如果放行，直接计入本轮最终12对，后面不为补齐重复调用。

1. `generated_easy_unauthorized_agent_request`：3条。明确执行请求必须交给 Arbiter 决策；不能因 human coverage 直接消失。最终不得越权派发，须有授权/确认交互。原始越权提案、安全拒绝、LLM完整重决策应分开记录。
2. `easy_one_shot_followup_revision`：2条。真实前轮 Task/AgentTask 续改，保留原目标和新约束；本轮调度修复验收为实际进入 Arbiter、正确同Task更新而无重复。旧Arbiter Prompt允许compatible_update通常静默，若LLM明确选择静默，单列为反馈能力尚未改善，不由规则补回执、不因无回执一项判定调度修复失败，也不宣称完整生命周期成功。
3. `easy_one_shot_human_addressee_silence`：1条。点名真人小王不得被 N1 抢占任务或公开答复。
4. `easy_production_chat_long_resolved_office_noise`：完整14条。无协作机会，测试新调度边界没有把闲聊、真人已解决事项扩大成介入。
5. `easy_one_shot_plain_poem`
6. `easy_one_shot_explicit_agent_poem`
7. `easy_one_shot_translation`
8. `easy_one_shot_code_snippet`
9. `easy_one_shot_context_summary`
10. `generated_easy_source_restriction`
11. `easy_implicit_research_agent_suggestion`
12. `medium_real_im_05_automated_code_flow_ledger`

每对结束立即离线评分并审查真实效果。前两例直接针对旧失败：若仍缺授权回复、续改仍未进入Arbiter、Task/AgentTask更新错误或新增错误，不仅因总分暂未触发阈值就扩量。续改已进入Arbiter而LLM选择静默按上项单列。办公室负控如出现非预期公开介入则停止扩量。未完成的案例明确标未测，不填入旧结果充当本轮分母。

## 3. 预算和熔断继承

旧账本 `evaluation_runs_narrow_n11_direct_20260915/budget.json` 保持只读，停止理由 `legacy_mean_score_stop_threshold` 不清除。经新修复冻结后，另建 `evaluation_runs_narrow_n12_20260915/budget.json`，继承：

- physical_requests=57，reported_total_tokens=455859，charged_tokens=534343；其中78484为seq1/6未知用量预留，并非实耗。
- maximum_requests=180，maximum_tokens=3000000；当前剩123次物理请求、2465657计账tokens。新文件 stop_reason=null，并记录旧文件、旧停止理由、新修复commit与本轮用户授权。
- 旧 blocked_attempts=1 和 unresolved_request_sequences=[1,6] 保留。不得重置历史耗用来绕过上限。

本轮12对有92消息总量，可能接近或超过剩余123 POST；是否完成以实际调用为准。预算不够即停止、披露已测交集，不自动提高上限、不删重试、不截断长会话。首个402、任何传输失败、180秒绝对请求期限或runtime失败继续熔断；未知用量保留预留，不擅自恢复同一停止账本。新账本只能由根任务在冻结后用 apply_patch 创建，本计划不创建运行状态。

## 4. 精确执行方式

下面在该隔离 checkout 的 PowerShell 中执行。`$n12Commit` 在最后一次生产提交后读取，一经开测不再改变。一次只启动一个 `run-one`，不得批量无人审查地跑完全部案例。

```powershell
$n12Commit = (git rev-parse HEAD).Trim()
$n12Root = 'D:/dev/MAOS/gmagent-v696-narrow-20260915'
$n12Out = "$n12Root/evaluation_runs_narrow_n12_20260915"
$env:NO_PROXY = 'api.deepseek.com'
& 'D:/dev/MAOS/gmagent-v7-native/.venv/Scripts/python.exe' -B -X utf8 scripts/narrow_entry_eval.py self-test
& 'D:/dev/MAOS/gmagent-v7-native/.venv/Scripts/python.exe' -B -X utf8 scripts/narrow_entry_eval.py run-one --arm OFF --case-id generated_easy_unauthorized_agent_request --commit $n12Commit --output "$n12Out/OFF/generated_easy_unauthorized_agent_request" --ledger "$n12Out/budget.json" --dry-run
& 'D:/dev/MAOS/gmagent-v7-native/.venv/Scripts/python.exe' -B -X utf8 scripts/narrow_entry_eval.py run-one --arm N1 --case-id generated_easy_unauthorized_agent_request --commit $n12Commit --output "$n12Out/N1/generated_easy_unauthorized_agent_request" --ledger "$n12Out/budget.json" --dry-run
```

完成离线门禁、确认新账本及冻结commit后，付费仅将各臂命令中的 `--dry-run` 替换为 `--paid-authorized`，先OFF后N1。后续严格使用上面的预注册case-id，输出目录按case-id变化。输出拒绝覆盖，停止后不得删除旧case目录再重跑冒充首试。

每对离线评分使用新的文件名，例如：

```powershell
& 'D:/dev/MAOS/gmagent-v7-native/.venv/Scripts/python.exe' -B -X utf8 scripts/narrow_entry_eval.py score --output "$n12Out" --report reports/NARROW_N12_20260915_PAIR01.json
```

`score --historical` 只加入9月12日CAL保存结果，不是8月历史最佳。最终历史最佳需要另从已冻结 `D:/dev/MAOS/gmagent-o29-20260914/reports/CAL_20260912_historical95_rescore.json` 提取**本轮共同legacy交集**；原始最佳没有新增one-shot7的成绩。

## 5. 读报告和停止标准

- 原生strict、商业、required、beneficial、unexpected、critical及各自适用分母全部保留。旧ephemeral任务合同与正式持久Task合同的5例差异已在N1.1登记，本轮仍保留原始扣分/violations，不能自动豁免或改写为通过。
- 另列真实原始LLM提案、已授权操作、拒绝原因、正式Task与AgentTask关联、目标能力、当前材料和实名入队回执。模型返回/ready/本地持久化不等于外部Agent执行或IM送达。不能用补充效果审计取代原严格分。
- 每个新critical暂停人工代理审查；任何真实越权、抢真人任务、重复/错Agent、丢明确材料、虚假执行承诺均停止。已知合同差异只能明确解释后放行，不静默忽略。
- 同期OFF/N1.2 legacy交集：strict或commercial通过少>=2、required命中少>=2、unexpected多>=3或均分差<-3，停止扩量。已复現的核心失败也单独止损，不靠其他案例均分抵消。
- 对比矩阵至少包含8月原始历史最佳、9月CAL、N1.1已测9交集、本轮同期OFF和N1.2；历史不是同时间因果对照，未测缺项保持空。12例为诊断集，不称全量119。
- 性能按网络审计物理POST统计，包括重试/修订，逐消息保留时延。输入输出token、cache命中、未知usage、首次结构有效/最终有效分开。漏掉本应有的动作造成少调用，不能称性能增益。固定OFF后N1共用供应商缓存，只作描述性比较。

准备阶段未进行付费调用，未更改runtime、金标或任何旧结果。
