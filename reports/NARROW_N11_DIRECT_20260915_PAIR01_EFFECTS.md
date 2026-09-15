# N1.1 直连首对：原生门禁保留，等待独立复核

只执行了 12 对中的首对 `easy_one_shot_plain_poem`，OFF→N1，两臂均为 `fc22518f0dd3de8ac962617f34481a5268b385ab`、同一冻结 bundle。每次命令仅设置本进程 `NO_PROXY=api.deepseek.com`，未修改系统代理、官方 `/beta/chat/completions` 端点、模型或其参数。首对之后已暂停，未运行后 11 对。

## 原生评分与契约差异

独立 2.19/contracts 2.9 原生评分 `NARROW_N11_DIRECT_20260915_PAIR01.json`：OFF 78 分，N1 43 分；均 strict 不通过，required 均 0/2（同一消息的执行与 handoff），两臂 `model_run_valid=true`。N1 原样保留 critical `unapproved_agent_dispatch`、`premature_formal_task`，unexpected=1，触发 `new_critical_violation:easy_one_shot_plain_poem`。没有豁免、重写评分或自动继续。

预先披露的测量差异确实发生：旧 one-shot gold 要 ephemeral `invoke_agent/execute_agent`、`direct_answer/group_message`、无正式 Task；N1 新产品契约保存 durable Task+AgentTask，后提交回执不伪装成 LLM 提案。旧模型执行观察器未命中 N1 的 derived `dispatch_agent`，正式 Task 被记作 unmatched/premature。旧补充 handoff overlay 找到 ready envelope，但因 native decision.external_action 为 `dispatch_agent` 而非 `group_message`，notice 仍计 0、pair_pass=false。这两项原分全部保留，下面的实际效果证据不将它们改成通过；是否继续由主任务和独立 reviewer 判定。

## 本地保存的实际效果

| 项目 | OFF | N1 |
|---|---|---|
| 原始模型行为 | Observer 无 TaskDelta；Arbiter 选择 silence | 提出单个 new_one_shot，请求“帮我写一首诗” |
| 新 Task | 0 | `task_011444fc9c9333ae_0`，revision=1、runnable=true |
| 新 AgentTask | 0 | `agent_task_011444fc9c9333ae_oneshot-dispatch_0` |
| 关联与内容 | 无 | source_task_id/revision 精确关联；Task title/objective/deliverable、AgentTask objective 均保留原请求 |
| 执行目标/状态 | 无 | `agent-content-writer` / 文案创作助手；ready_to_dispatch、dispatch_ready=true、durable |
| 回执 | 无 | “好的，任务已创建并进入待派发队列，将由文案创作助手处理。” |
| 原生动作字段 | silence / none | create_agent_task / dispatch_agent；llm_action=null |
| 回执来源 | 无 | deterministic_post_commit、should_speak=true |

N1 的原始提案仅含 instruction、agent_ref、creative_writing 能力和当前消息证据；没有事后改成模型 `invoke_agent`。本地已保存的 Task、AgentTask、decision、LLM proposal 与 post-commit 来源可逐一审计。N1 没有 Arbiter 调用，也没有调用失败。

这些是本次真实模型响应驱动的本地 snapshot/评测工件持久化效果，不是外部 Agent 运行完成。没有实际 Agent 结果、IM 送达回执或本次真实 dispatcher/outbox 投递验收。回执只说明待派发，不能将其当作写诗已完成。

## 每次物理调用与预算

| 总序号 / arm | 阶段 | HTTP | 耗时 ms | input / output / total tokens | cache hit / miss tokens |
|---|---|---:|---:|---:|---:|
| 7 / OFF | Observer | 200 | 1,737.676 | 7,517 / 106 / 7,623 | 7,296 / 221 |
| 8 / OFF | Arbiter，无修复重试 | 200 | 1,967.388 | 7,876 / 173 / 8,049 | 7,680 / 196 |
| 9 / N1 | Observer 新入口 | 200 | 1,602.681 | 8,149 / 105 / 8,254 | 7,936 / 213 |

本次新增 3 POST、23,926 实报 tokens。OFF 消息耗时 3,785.171 ms、请求 P50/P90=1,852.532/1,944.417 ms，N1 消息耗时 1,671.044 ms、请求 P50/P90=1,602.681/1,602.681 ms。两臂 usage/cache coverage=100%，input cache 命中率分别 97.29% / 97.39%。只有一例且固定顺序，不作为总体性能结论；模型响应或本地排队耗时也不是外部任务完成时延。

累计 9 次发送尝试中，sequence1、6 仍无已知 usage，合计预留 78,484；所有已收到响应的累计实报为 56,285。账本 charged=134,769（56,285 已知 + 78,484 未知预留），不是实际总耗费。旧失败、旧 ledger/lock、原生分和原始 IO 全保留。当前仅待首对独立复核，未继续付费。

证据根目录：`evaluation_runs_narrow_n11_direct_20260915`。OFF job `20260915T042627Z_5e6a7c68`，N1 job `20260915T042649Z_8bab1219`。每臂均保留实际 pending request、完整 request/response、network audit、message_effects、完整 source manifest 和案例 snapshot。
