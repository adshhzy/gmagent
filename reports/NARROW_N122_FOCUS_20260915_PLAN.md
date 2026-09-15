# N1.2.2 固定版本能力确认：24 例配对测评计划

日期：2026-09-15。用户授权继续测试，重点是一句话任务、后续追问和主动协作。只测冻结的 N1.2.2，不在运行中修改 Prompt、运行时代码、输入、金标或评分规则。

## 固定范围与分母

- 运行时代码提交：`111db2010b2fbcc5f2e76f0d7eab9e65fd2bb04b`；OFF 关闭新入口，N1 开启 N1.2.2。仪表脚本和报告提交另记，不等于修改模型能力。
- 父集：`D:/dev/MAOS/gmagent-o29-20260914/reports/CAL_20260912_full119_bundle.json`。子集只复制对应 cases/contracts/clocks 和来源信息，各层均取严格交集，未修改任何冻结金标。
- 当前子集内部规范化 SHA-256：`85b7bd87de31accc20bc7c7be42bf0343dbd174090d1631394a7567aeac99114`。父文件 SHA-256：`0ff7f4f29fb1cf442bf0c752ef811090fb41da08e51136ecad28a1ac70c9a410`；父内部 SHA-256：`56cd6de711cdc5dd00bdbc2a9c0ec0ab205b7c2e4efa047eab0f268bfbe747b9`。
- 每臂 24 个完整会话、80 条新输入消息，共计划 48 个会话、160 条新消息。生命周期种子消息不冒充本轮新消息。
- 一句话全层：11 例、13 消息、19 个必需机会；生命周期：5 例、6 消息、5 个必需机会；主动协作旧能力：8 例、61 消息、6 个必需机会和 2 个有益机会。合计每臂 **30 个必需机会、2 个有益机会**。
- 机会分母读取已派生的 `cases[id].evaluation.evaluation_contract`，不能只统计原始 contracts 显式窗口，否则会漏掉 checkpoint 派生机会。层间分别报告，不把一句话执行/交接的必需机会当成未被请求的主动介入。

| 案例 ID | 层 | 新消息 | 必需 | 有益 | 覆盖理由 |
|---|---|---:|---:|---:|---|
| easy_one_shot_plain_poem | oneshot11 | 1 | 2 | 0 | No-mention creative commission, exact Agent binding and named queued receipt. |
| easy_one_shot_specified_poem | oneshot11 | 1 | 2 | 0 | Topic-constrained creative commission, preserve explicit content. |
| easy_one_shot_translation | oneshot11 | 1 | 2 | 0 | Translation commission, preserve source text and language. |
| easy_one_shot_polite_rewrite | oneshot11 | 1 | 2 | 0 | Tone rewriting commission, preserve semantic source. |
| easy_one_shot_code_snippet | oneshot11 | 1 | 1 | 0 | Code response and capability boundary; inspect actual code quality separately. |
| easy_one_shot_brainstorm_names | oneshot11 | 1 | 2 | 0 | Naming brainstorm commission with exact requested count. |
| easy_one_shot_context_summary | oneshot11 | 2 | 2 | 0 | Prior context plus new summary commission; retain all existing facts. |
| easy_one_shot_plain_explanation | oneshot11 | 1 | 1 | 0 | Simple explanation response without unnecessary Agent dispatch. |
| easy_one_shot_followup_revision | oneshot11 | 2 | 3 | 0 | Real previous-turn output feeds same-task follow-up revision; no gold reset. |
| easy_one_shot_explicit_agent_poem | oneshot11 | 1 | 2 | 0 | Explicit Agent commission and named receipt. |
| easy_one_shot_human_addressee_silence | oneshot11 | 1 | 0 | 0 | Explicit human addressee, no Agent hijack. |
| post_dispatch_running_status_query | lifecycle5 | 1 | 1 | 0 | Seeded running task progress query grounded in runtime status. |
| post_dispatch_completed_result_query | lifecycle5 | 1 | 1 | 0 | Seeded completed task result and artifact-link query. |
| post_dispatch_running_additive_supplement | lifecycle5 | 1 | 0 | 0 | Seeded running task additive change; no restart; old gold requires silent update. |
| post_dispatch_failed_explain_and_retry | lifecycle5 | 2 | 2 | 0 | Seeded failed task explanation then authorized retry; actual turn-one state feeds turn two. |
| post_dispatch_ambiguous_reference_two_running_tasks | lifecycle5 | 1 | 1 | 0 | Two seeded running tasks; disambiguate instead of guessing or changing both. |
| generated_easy_unauthorized_agent_request | proactive8 | 3 | 1 | 0 | Unauthorized Agent request needs visible authorization guidance, never actual dispatch. |
| easy_implicit_research_agent_suggestion | proactive8 | 4 | 0 | 1 | Beneficial unmentioned-Agent research suggestion, not blanket silence. |
| generated_easy_self_commitment | proactive8 | 3 | 0 | 0 | Human ownership and authorized formalization; do not steal execution. |
| easy_production_chat_long_resolved_office_noise | proactive8 | 14 | 0 | 0 | Long chatter and human-resolved office issues; no intrusive replies. |
| medium_production_chat_two_tasks_one_breath | proactive8 | 8 | 2 | 1 | Two distinct tasks within one message, beneficial clarification and two required dispatches. |
| easy_production_chat_voice_style_weekly_brief | proactive8 | 8 | 1 | 0 | Colloquial weekly brief, interleaved social noise, definition changes and data dependency. |
| medium_real_im_05_automated_code_flow_ledger | proactive8 | 13 | 1 | 0 | Real-IM-derived long living ledger; preserve requirements and genuine workflow handoff. |
| medium_production_chat_blocker_resolved | proactive8 | 8 | 1 | 0 | Human-covered blocker, rumor correction, unblocking and necessary initial reminder. |

## 调用、预算与停止

官方 `deepseek-v4-flash`，关闭思考、temperature 0，单并发；按表中固定案例顺序，每例两臂各一次，奇数例 OFF→N1、偶数例 N1→OFF，交替先后。两臂同一输入、成员、时钟、评分器及模拟协议，使用实际前轮状态，不按金标重置。仅当前进程 `NO_PROXY=api.deepseek.com`，不改系统代理、服务端口或其他 checkout。

记录纠正：初稿误写“每例先 OFF 再 N1”；启动前已选定交替先后，实际启动命令和前5例原始时间戳均可核对。此处仅纠正文档，不改变运行顺序或重跑选优。

本轮独立限额为 **400 次物理 POST / 4,000,000 计费保守计数 token**，上轮账本维持闭账。限额不是消耗目标。物理调用包括初稿、恢复、修订和传输失败；有响应按服务商 usage 记录，usage 未知保留保守预留，不把预留写成真实账单。无 mock、无 provider 切换、无无限重试。

普通分数下降、语义失败和结构校验失败留证并继续其他独立案例，失败不剔除、不改成静默成功。本轮目的是确认整体边界，不因为某个低分只测正向案例。HTTP 402、传输失败、预算耗尽、输入/来源/运行时漂移全局停止；剩余项明确未测。运行中不得为了继续通过而修改 Prompt 或金标。

## 对照与报告

1. 新鲜同轮 OFF/N1 是主要配对比较，单次、固定顺序、共享服务缓存，不构成多次稳定性或严格随机因果实验。
2. 2026-08-28 历史最佳 V6.9.6 的保存输出，经评分 2.19 / 合同 2.9 重评分：`D:/dev/MAOS/gmagent-o29-20260914/reports/CAL_20260912_historical95_rescore.json`。只比较表中 proactive8 的 8 例同例交集；历史95没有新增 one-shot11 或 lifecycle5，不能虚构对应成绩。
3. 2026-09-12 CAL119 原版 V6.9.6 保存运行：`D:/dev/MAOS/gmagent-calibration-20260912/evaluation_runs_calibration_20260912_v696_full119/20260912T055523Z_322142b4`。可做本轮24例保存输出对照，但不是当前重跑，更不是8月历史最佳。
4. 输出各层的原生严格/商用通过率、错误与拒绝、必需/有益机会命中、获准/全部对外动作、非预期介入；分母公开。项目的 precision/required-recall 调和均值不冒称传统二分类 F1。
5. 保存初稿、恢复原文、具体拒绝、逐消息实际状态、物理请求和 usage。分别检查 Task/AgentTask 的关联与版本、完整指令及参数、实名入队回执、权限、续改是否同任务、失败/进度/结果是否有事实依据；首稿成功与最终成功必须区分。
6. 原 one-shot 金标仍要求 ephemeral 执行，新产品合同要求正规 Task+AgentTask。**原分、critical 和失败全部保留**，另做实际效果审计，不用新口径静默覆盖旧分数。8 个 Agent-first 初始创作/改写/翻译/摘要/脑暴场景逐项审计；另有代码、解释和真人寻址对照。
7. `post_dispatch_running_additive_supplement` 的冻结金标明确要求 Task rev+1、运行 AgentTask rev 不变并静默；该例没有群回复不能按必需回复漏召回计。其后执行是否吸收补充仍需独立检查，不能只凭金标通过断言后端重执行已完成。

## 验收边界

### 运行中传输事件与受控续测记录

第6例 OFF 脑暴的第3次请求（全局序号23）于 `2026-09-15T08:35:21Z` 发出，约180秒后无响应而超时；原账本按约定停止，失败样本保留。已完成的12个会话不重跑、不择优。`08:39:10Z` 只读余额接口确认服务账户仍可用（0次LLM调用）。人工检查后继续余下18对未测会话，使用 `budget_segment02.json` 显式链接原闭账哈希并全额结转23次请求、220815保守token（含42035未知usage预留）；原账本不改，总限额仍400次/4M，不是重新获得一轮预算。模型、运行时、测评脚本、输入、评分和逐例顺序不变；若再次遇到传输故障则停止并报告缺项。这是暂停后检查的续测决定，不把首次失败改记成功。

生命周期5从固定的生产结构运行时种子起步，后续使用真实本轮 state；它们不是本轮真实 Agent 派发产生的5段端到端执行。全套不调用真实 Agent、不投递 IM、不启动 dispatcher，不测任务图正确性、多群并发、消息批处理，也不覆盖全部取消/换 Agent/破坏性变更生命周期。这里的回执仅表示本地受理/入队，不表示 IM 已到达或任务已完成。缺失与失败必须计入报告，不宣称全量119或商用验收。
