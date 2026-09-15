# N1.2.3 响应协议最小修复后的独立19例验证

日期：2026-09-15。用户重新授权修复服务响应协议错误后继续测试。本轮只允许 provider 响应协议和可观测元数据修复；不改 Prompt、动作语义、任务识别边界、金标或语义恢复策略。**这是新冻结代码下的独立轮次，不是对上轮24例续写成绩。**

## 版本与来源

- 新运行时代码提交由 root 冻结后写入每次 preflight/source manifest；本计划不虚构尚未产生的提交号。
- OFF/N1 两臂共同使用相同 N1.2.3 协议修复。OFF 表示关闭新入口的旧语义模式，**不是未经改动的 fb1451c1 二进制**；Prompt 与动作语义仍保持原模式。
- 父集：`reports/NARROW_N122_FOCUS_20260915_bundle.json`，文件 SHA-256 `ead742eccb17ac0649dff334e453290899b01fd893c5e29688cd37e14ef0b223`，内部 SHA-256 `85b7bd87de31accc20bc7c7be42bf0343dbd174090d1631394a7567aeac99114`。
- 本子集：`reports/NARROW_N123_PROTOCOL_20260915_bundle.json`，内部规范化 SHA-256 `8be4c5d4add05236c8a451a9fcbaf8b46d2239d919154278d67d83babc6017d7`。cases/contracts/clocks 与父逐项一致，每个既有层严格取本19例交集；继承的 focus24/full119 等层名仅表示来源层，不能把其子集计数当成全量。
- 建议隔离输出目录：`evaluation_runs_narrow_protocol_focus_20260915`。新独立账本不得复用/覆盖上轮失败目录。

## 选例与顺序

保留此前未提交的17例，加上2例出现传输失败或中断的复测。优先真实前轮续改、生命周期和主动协作正负案例，后测其他单句及故障复测。每例 OFF→N1，各一次、单并发。共 **19对、38提交、每臂75条新消息**；每臂 **21必需机会、2有益机会**。按已派生 case.evaluation.evaluation_contract 计分母，不漏掉 checkpoint 派生窗口。

| 顺序 | 案例 ID | 层 | 新消息 | 必需 | 有益 |
|---:|---|---|---:|---:|---:|
| 1 | easy_one_shot_followup_revision | oneshot11 | 2 | 3 | 0 |
| 2 | post_dispatch_running_status_query | lifecycle5 | 1 | 1 | 0 |
| 3 | generated_easy_unauthorized_agent_request | proactive8 | 3 | 1 | 0 |
| 4 | post_dispatch_completed_result_query | lifecycle5 | 1 | 1 | 0 |
| 5 | easy_implicit_research_agent_suggestion | proactive8 | 4 | 0 | 1 |
| 6 | post_dispatch_running_additive_supplement | lifecycle5 | 1 | 0 | 0 |
| 7 | easy_production_chat_voice_style_weekly_brief | proactive8 | 8 | 1 | 0 |
| 8 | post_dispatch_failed_explain_and_retry | lifecycle5 | 2 | 2 | 0 |
| 9 | generated_easy_self_commitment | proactive8 | 3 | 0 | 0 |
| 10 | post_dispatch_ambiguous_reference_two_running_tasks | lifecycle5 | 1 | 1 | 0 |
| 11 | medium_production_chat_two_tasks_one_breath | proactive8 | 8 | 2 | 1 |
| 12 | easy_production_chat_long_resolved_office_noise | proactive8 | 14 | 0 | 0 |
| 13 | medium_real_im_05_automated_code_flow_ledger | proactive8 | 13 | 1 | 0 |
| 14 | medium_production_chat_blocker_resolved | proactive8 | 8 | 1 | 0 |
| 15 | easy_one_shot_explicit_agent_poem | oneshot11 | 1 | 2 | 0 |
| 16 | easy_one_shot_human_addressee_silence | oneshot11 | 1 | 0 | 0 |
| 17 | easy_one_shot_plain_explanation | oneshot11 | 1 | 1 | 0 |
| 18 | easy_one_shot_brainstorm_names | oneshot11 | 1 | 2 | 0 |
| 19 | easy_one_shot_context_summary | oneshot11 | 2 | 2 | 0 |

层分别为：one-shot6（8消息、10必需）、post5（6消息、5必需）、proactive8（61消息、6必需及2有益）。8月历史最佳仅与proactive8有同例交集，19例整体不能声称都有历史最佳对照。

## 服务错误与预算规则

官方 `deepseek-v4-flash`，关闭思考、temperature 0，无 mock、无 provider 切换；仅进程 `NO_PROXY=api.deepseek.com`。不改系统代理，不启动服务、真实 Agent、dispatcher 或 IM 投递。

本轮独立上限 **400物理POST / 4,000,000保守计数token**，不是消耗目标。初稿、原有有限恢复、协议重试和失败均计入物理调用；已知 usage 与未知预留分开报告。不得新增隐藏内层重试，或把协议错误当成字段错误追加语义纠错 Prompt。

- 单次协议失败：原样保留失败/中断会话，继续下一个独立会话。不修改原 manager，不伪造成功静默，不用金标状态补齐。未处理的剩余消息标记未测，不能计完整会话。
- 普通分数下降、语义/结构校验失败：保存全部初稿、恢复和真实状态，按既有限额执行，失败留在分母，不为了得到正向结果修改运行时或金标。
- HTTP402、预算耗尽、来源/运行时漂移、连续两次服务传输异常：全局停止，剩余案例未测。协议诊断与传输诊断、模型结构失败分开记录。
- 有效语义响应但 usage 缺失不能直接算0消耗或100%观测覆盖；保留未知usage。恢复成功也不能覆盖原始失败计数。

上轮两个原账本保持只读；第二账本累计包含第一账本，不能重复相加：

| 已闭账来源 | 累计POST | 已知token | 未知保守预留 | 总保守计数 | 停止原因 |
|---|---:|---:|---:|---:|---|
| budget.json | 23 | 178780 | 42035 | 220815 | absolute_post_deadline |
| budget_segment02.json | 28 | 211982 | 84758 | 296740 | ingest_exception_AttributeError |

上轮最终累计为28 POST、211,982已知token、84,758未知预留、296,740保守计数。新轮从独立账本计数不等于清除旧成本或未知账单；原文件及SHA已登记在bundle中。

## 报告与边界

分别报告新鲜 OFF/N1、8月历史最佳同8例、9月CAL119保存输出同19例；历史保存输出不是本轮同时间重跑。保留上轮所有失败，禁止将本轮19例与旧轮5个完成例拼成同代码24例。

原生严格/商用分数保留；one-shot原金标期待 ephemeral 与新产品正规Task+AgentTask的差异另列实际效果审计，不悄悄改分。对任务关联、revision、完整指令、实名入队回执、越权、同任务追问、进度/结果/失败依据分别审计。post运行中兼容补充金标明确静默更新，不能将其无回复错判为必需召回失败。

post5使用固定生产结构种子，后续必须消费实际前轮状态；不代表真实外部Agent端到端。公开入队回执不等于IM已送达或任务完成。这里不测规划器、多群并发、全部生命周期、19/24/119全量稳定性或真实IM验收。
