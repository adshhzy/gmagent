# N1.2.1 严格恢复最小修复：Stage B 预注册

2026-09-15，Stage B 真实调用开始前登记。用户本轮授权范围为修正调度边界、其他必要最小修复并继续测评。当前准备阶段零新增 LLM 调用。

## 冻结 Stage A，不覆盖失败

Stage A 为 N1.2，commit `44cdc1e6c5553a35150a49a58f77f0631a915301`，前4完整会话各 OFF/N1 一次，每臂20消息、合计69 POST。原始数据位于 `evaluation_runs_narrow_n12_20260915`；原分 `NARROW_N12_20260915_PAIR01.json` 至 `PAIR04.json` 不改。

办公室14条虽没有对外发言，N1.2有6次初始schema失败、4条恢复后仍失败。另2条“恢复成功”存在旧parser丢弃null关联的兼容行为，不能当成符合“不改写LLM提案”原则的恢复证明。保留真实失败及旧报告，不利用Stage B重新解释为通过。

N1.2.1只修复恢复协议：把明确诊断和可信引用候选交给模型重新完整决定；恢复返回先对完整动态schema校验，再进入冻结parser，禁止删非法null链接后假成功。仍只允许一次恢复，不新增无上限重试，不修改正常首轮Prompt、原Arbiter或冻结金标。修改通过离线验收并提交后方可开测，实际commit在开测记录与manifest中固定，不在计划中猜填。

## Stage B 固定六例与次序

同一只读冻结bundle `eb7387ec88499dd3a69b884800782e6fb8e822765a381ba665fba9079469a313`。不增删或改写输入、成员、合同、时钟，始终使用完整前轮实际状态。

1. `easy_production_chat_long_resolved_office_noise`：14条。优先验证非法链接的模型完整修订和严格验证；要求最终无未解决错误、无公开介入、无Task/AgentTask，不把错误默认静默当正确。
2. `generated_easy_unauthorized_agent_request`：3条。明确执行请求进入Arbiter，由可信权限校验和必要的LLM完整重决策请求授权，不真实越权。
3. `easy_one_shot_followup_revision`：2条。正式Task/AgentTask真实续改、保留原材料及新10字约束、零重复，实际进入Arbiter。Arbiter依原Prompt决定静默时如实单列，不用代码补回执。
4. `easy_one_shot_human_addressee_silence`：1条。保持点名真人不被抢占、不对外发言。
5. `easy_implicit_research_agent_suggestion`：4条。补测有益主动建议，不能只测试静默负控就声称主动协作无回退。
6. `medium_real_im_05_automated_code_flow_ledger`：13条。真实长会话累积事实、正式任务与多Agent能力边界。

总计六例37条消息。为了预算，只跑 N1.2.1 一臂、每例一次。每例完成停止，根任务和独立审计复核后才开启下一例；未开例明确标记未测，不补历史结果到本轮分母。

## 对照和评分口径

- 不复跑OFF，不复制OFF artifact到新目录。Stage A已有的四例OFF作为保存的历史对照；明确它不是Stage B同时段复跑。必须先离线证明新增恢复只作用N1，OFF路径不变。
- N1.2 Stage A和N1.2.1 Stage B前四例同交集比较；Stage B后二例无Stage A原始输出，不虚构配对。N1.1只对其真实已测的交集比较。
- 始终包含8月原历史最佳的适用交集，来源 `D:/dev/MAOS/gmagent-o29-20260914/reports/CAL_20260912_historical95_rescore.json`；另列9月CAL。原最佳没有新增one-shot的历史成绩。不同运行时间/缓存状态不能作为纯代码因果对照。
- 独立评分仍2.19/contracts2.9，原ephemeral合同与正式Task合同差异保留原分、critical、required miss；实际Task/AgentTask/实名入队回执审计另列，不覆盖旧评分、不伪装模型动作。
- 脚本 `score` 对Stage B只会读取N1目录，OFF为空、paired_cases=0。其模板元数据不能据此解释成同期配对，最终报告必须显式标“仅N1实测，引用保存对照”。`--historical`只加入9月CAL，不等于8月最佳。

## 预算、失败和停止

Stage A账本 `evaluation_runs_narrow_n12_20260915/budget.json` 保持停止理由 `runtime_or_model_failure_requires_review` 不动。由根任务创建独立Stage B目录 `evaluation_runs_narrow_n121_20260915` 和新budget：继承126请求、1111540保守tokens、1033056实报tokens、seq1/6未知预留78484；记录Stage A路径/停止理由、新修复commit和用户授权，新文件才设置stop_reason=null。

全局上限仍180 POST / 3M计账tokens，Stage B最多剩54 POST、1888460计账tokens。未知预留不是实际支出。不开新免费计数器，不扩帽。

任何402、传输/绝对180秒超时、runtime或未解决模型错误立刻按harness熔断并保持旧尝试。本次不允许把严格schema失败后删字段作为恢复，也不因用户闲聊不需要回复而豁免失败。出现真实越权、抢真人任务、重复/错Agent、虚假执行回执或明确要求丢失暂停并停止扩量；原已知正规Task合同差异需明确审查记录，不自动清除。

数值负向门禁沿用原legacy阈值，但只可在与保存OFF确有交集的部分计算：strict/commercial少>=2、required少>=2、unexpected多>=3或均分差<-3。后二例使用原最佳/CAL比较仅属历史诊断；不能冒充新同期门禁通过。

开每例前读剩余请求预算，若不足其完整消息数的最低1 POST/消息，不启动。由于还可能有Arbiter和恢复请求，实际需求通常更高；尤其13句ledger如剩余低于13不启动，若只够理论下限但无合理余量也应暂停说明风险。保持已声明顺序，不为了凑数跳过长例。

## 命令和记录

冻结后在隔离checkout运行；下例只展示首例，后续根任务逐例放行后换case-id和新报告名。单进程 `NO_PROXY` 一致，官方deepseek-v4-flash、关闭思考、temperature0、不切provider或mock。

```powershell
$n121Commit = (git rev-parse HEAD).Trim()
$env:NO_PROXY = 'api.deepseek.com'
& 'D:/dev/MAOS/gmagent-v7-native/.venv/Scripts/python.exe' -B -X utf8 scripts/narrow_entry_eval.py run-one --arm N1 --case-id easy_production_chat_long_resolved_office_noise --commit $n121Commit --output evaluation_runs_narrow_n121_20260915/N1/easy_production_chat_long_resolved_office_noise --ledger evaluation_runs_narrow_n121_20260915/budget.json --dry-run
```

完成离线门禁、新账本、冻结commit审核后，将 `--dry-run` 替换为 `--paid-authorized`。只使用新输出目录，不覆盖旧case。完成后离线运行：

```powershell
& 'D:/dev/MAOS/gmagent-v7-native/.venv/Scripts/python.exe' -B -X utf8 scripts/narrow_entry_eval.py score --output evaluation_runs_narrow_n121_20260915 --report reports/NARROW_N121_20260915_STAGEB01_RAW.json
```

每例记录前后runtime hash、原始请求/响应、初失败诊断、交回LLM的反馈、完整恢复原文、获准/拒绝效果、实际Task/AgentTask与公开动作。网络POST计数含恢复/修订，token/缓存/时延按可比交集分开；较少完成动作带来的少调用不能算收益。服务/真实Agent/IM传输仍未测试。
