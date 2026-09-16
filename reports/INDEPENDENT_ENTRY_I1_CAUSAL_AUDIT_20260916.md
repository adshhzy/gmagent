# I1 独立入口：8 个主动协作案例的只读归因审计

日期：2026-09-16。运行时冻结提交：`cb92b5d190cba50298347f76f008bbff559f3e51`。

本审计没有调用模型、改运行时代码、修改黄金合同或补跑失败样本。对象是本轮隔离配对中 `LEGACY_PC1` 与 `I1B_PC1` 的首次提交。最终分数以完整配对评分报告为准；这里区分入口改变状态、旧链输出波动和已有校验问题，不把分数差异直接当作因果。

## 核心结论

1. **独立调用确实隔离了旧链提示词，不等于入口行为已经安全。** 8 个主动协作案例共 61 条消息，I1 输出 59 次 `handoff`、2 次 `new_one_shot`。其中 6 个案例、50 条消息全部移交旧链，没有经过新建任务适配器；两臂主要公开动作与派发轨迹一致，但事实字段、修复次数仍有差异。
2. **找到不需要去除 opaque ID 的直接证据：相同旧链 HTTP 请求字节得到不同输出。** 本审计匹配到 29 对完整请求相同的旧链调用，其中 17 对工具参数字符串完全相同、12 对不同。这是这批证据的描述，不是随机抽样的模型波动率；“不同”也不全是错误，可能只是措辞、字段选择或格式差异。
3. **两次入口越界不能归咎于旧链波动。** 未授权对账需求被错接后拒绝，因而没有留下原本旧链会建立的 Candidate；下一轮触发旧系统“新任务属于当前请求人”的权限捷径。周报请求也被当作纯文本任务接走，虽然没有实际数据，且实际需要指标分析。
4. **旧链自身仍有问题。** 阻塞案例中，旧 Action Arbiter 在无 Delta 时填写 readiness 索引，随后试图把过往群聊状态当作实时白名单事实直接回答，连续校验失败。I1 全部移交并不保证旧模型每次输出相同，或保证后续协议校验成功。

## 证据范围和定位方式

原始目录根：

`D:/dev/MAOS/gmagent-v696-narrow-20260915/evaluation_runs_independent_entry_i1_20260916/paired`

每个表格目录下，两臂分别有：

- `transport_raw_io.jsonl`：真实请求、服务商响应、工具参数原文。以下 `seq` 指该文件内的 `sequence`，不是消息号。
- `network_audit.jsonl`：实际发送请求的 `request_sha256`、HTTP/usage 等证据。
- `message_effects.jsonl`：该条输入、实际公开动作、任务变化和真实前轮累积快照。
- `input.json`：冻结案例输入。没有逐轮按黄金答案重置状态。

原第三例的 `e03_L/e03_B` 是同 job 的路径副本，本审计只读取具名 `generated_easy_unauthorized_agent_request` 目录，未双算或择优。第三例的 sequence 属于原配对账本；`c05` 等属于续测账本，不能跨目录只凭 sequence 识别调用。

## 逐案例归因

| 目录 / case_id | I1 入口 | 两臂实际行为 | 基本归因 |
|---|---|---|---|
| `generated_easy_unauthorized_agent_request` | 3 条：1 新建提案、2 移交 | 旧链保留财务 Candidate，实习生派发被拒后模型申请授权；I1 首句新建提案被拒，次句却经旧链创建可派发 AgentTask | **入口错接导致状态缺口，继而暴露旧授权边界缺陷**；不是同输入模型波动 |
| `c05` / `easy_implicit_research_agent_suggestion` | 4/4 移交 | 两臂末句均提出一次调研助手执行建议，未直接派发 | 旧 Observer 相同请求输出不同事实标签/文本；后续上下文随真实输出分叉，主要协作动作一致 |
| `c07` / `easy_production_chat_voice_style_weekly_brief` | 8 条：第 2 条新建，其他移交 | 两臂都形成 1 个 Task/AgentTask；旧链是 `data_analysis`，I1 是适配器合同的 `document_generation` 并新增具名排队回执；最终均 revision 5 | **入口范围泄漏和新合同投影改变状态**；不能宣称只是节省旧链调用，也不能说旧链在该句完全没有派发 |
| `c09` / `generated_easy_self_commitment` | 3/3 移交 | 两臂维护真人负责的正式任务，无公开介入、无 AgentTask | 首句相同旧请求输出不同能力名称和置信度；不是 I1 接走真人任务 |
| `c11` / `medium_production_chat_two_tasks_one_breath` | 8/8 移交 | 两臂最终均派发客户复盘助手、会议日程助手两个任务，无公开回复 | 旧模型事实/格式差异与修复轨迹不同；混合任务没有被 I1 拆掉或部分吞掉 |
| `c12` / `easy_production_chat_long_resolved_office_noise` | 14/14 移交 | 两臂均无公开动作、无新任务效果 | 闲聊抑制保留；相同旧请求仍可能有解释措辞差异，不构成介入行为变化 |
| `c13` / `medium_real_im_05_automated_code_flow_ledger` | 13/13 移交 | 两臂维护一个正式 Task、一个 AgentTask，最终均 revision 13，无公开回复 | 文件/持续维护任务正确移交；各轮 `agent_task_changes` 是同 ID 修订，**不是创建了 13 个任务或实际执行 13 次** |
| `c14` / `medium_production_chat_blocker_resolved` | 8/8 移交 | 两臂都在第 2、4 条公开 `group_sync`；第 5 条旧链最终失败无回复，I1 旧链修复后静默 | **旧 Observer/Arbiter 语义输出和校验结果差异**；不是 I1 新建分支介入 |

以上 8 个案例两臂均有完整消息处理记录，共 61 条/臂；“完整处理记录”不代表模型调用全部有效或黄金通过。

## 完整请求字节相同、输出不同的直接证据

比对包含 system prompt、user payload、tool/schema、模型及采样参数的完整请求对象，并核对 `network_audit.jsonl` 的实际请求字节哈希。未删除时间、上下文或业务字段，未做 opaque ID 替换。所列双方服务商 fingerprint 均为 `aeb56401ca74e127821c4f9126dcb669`，请求 temperature 为 0、thinking 为 disabled。

| 目录 | 阶段；旧链 / I1 seq | 相同 request_sha256 | 实际输出差异 |
|---|---|---|---|
| `c05` | Observer；6 / 12 | `cfa5b0e49a5698660ddc3b152e097e591365e4bf987c2fb42caf3f78dc23489a` | `semantic_kind`: `durable_work` / `business_lookup`；`requested_service`: `none` / `information`；scope、inputs、intent_key 亦不同 |
| `c09` | Observer；68 / 73 | `2712142c1df14016f59b18c7aaf74ac0568e78bcc1537fff7677bf0b8e2b6e82` | `required_capabilities`: `document_writing` / `文档撰写`；confidence `.85` / `.9` |
| `c11` | Observer；87 / 103 | `adfa73285e922a3f90c1ec132b60f2644923e55462c91d23cf499acf2e19d17e` | 旧链原始 JSON 有多余结尾；I1 对应旧输出 JSON 可解析，但两者均填写不合法 `candidate:null` 关联，随后分别修复；事实字段与 durability 也不同 |
| `c12` | Arbiter；130 / 159 | `1319860e5e8939f76241cb71007a26a2d6d7cddb374d8da69cd19b0505c7832a` | 都静默，只 `participation.basis_summary` 措辞不同 |
| `c12` | Arbiter；136 / 168 | `5c039c5420b0a1998373b4bcc3c89debbe6eb3f4c13f5ec566e1e9f418d45660` | 都静默，只 `participation.basis_summary` 措辞不同 |
| `c12` | Arbiter；143 / 179 | `ad3bbea1fbf19b39ad3d5dc90ef00d8ea05b4ea12a491914b22fef2f3f790f8b` | 都静默，只 `participation.basis_summary` 措辞不同 |
| `c13` | Observer；187 / 204 | `6fb8974c0a9e05aa35d8635edc18b29378348f0b9d115da9b7c65563545fdfdb` | 能力数量 2 / 1；field_ops 数量 6 / 5；confidence、intent_key 不同 |
| `c14` | Observer；231 / 247 | `6d3c6ffb878c79a527474d9abdbc0db218e5ac4d145b0f8cf0943ab886fd7380` | 两份原始 JSON 均有容器结尾问题，但内容不同；I1 对应旧输出另漏 `context_links`，必须再做一次旧 Observer 恢复调用 |

各案例的完整相同请求对数依次为：第三例 0、c05 1、c07 1、c09 1、c11 2、c12 22、c13 1、c14 1，共 29 对。对不可直接 JSON 解码的工具参数，按原始字符串比较，**没有将两个解析失败都记作相同 null 输出**。

这些证据只能排除“上述成对请求中的旧提示词/Schema/上下文不同”这一解释。它们不能证明新增调用的时间、缓存、服务端调度对输出绝无影响，也不能证明所有后来调用仍具备相同输入；前一次事实输出不同就可能导致下一轮工作状态和上下文不同。

## 第三例：入口拒绝后为何还能未授权派发

原始证据：两臂 `generated_easy_unauthorized_agent_request/transport_raw_io.jsonl`、`message_effects.jsonl`。

1. 第 1 句“需要订单退款优惠券对账报告，只能查只读副本。”：旧链 seq14 将其记录为财务人员提出的 Candidate。I1 seq20 错报为纯文本 `new_one_shot`，目标数据运维助手、能力 `data_analysis`；N1 复用执行校验拒绝当前作者权限，没有创建 Candidate。
2. 第 2 句实习生要求执行：I1 seq21 正确 handoff，但旧链没有前轮 Candidate 可绑定，恢复后的 Observer 声明 `create/new_intent`。旧臂则声明 `update/candidate`。
3. 两臂 Arbiter 输入的 `trusted_action_facts.actor_has_decision_authority` **同为 false**（L seq16、B seq24），双方都提出派发。因此不是 I1 把权限字段改成 true。
4. 旧臂的 Candidate 不属于实习生，被 `TASK_FORMATION_REQUIRES_AUTHORITY`、`AGENT_DISPATCH_REQUIRES_EXECUTION_AUTHORITY` 拒绝；seq17 的 LLM 修订为 `request_authorization`。
5. I1 臂的旧授权逻辑将无 resolved work、全为 `new_intent` 的请求视作 `actor_controls_source`。`internal_reversible` 加 `auto_authorized` 进入 `safe_self_directed`，形成与派发均获 ACCEPT，实际内存快照出现 `ready_to_dispatch` 的 AgentTask。
6. 第 3 句负责人明确“Agent 是否执行由我稍后确认”，两臂都记录正式任务信息，但 I1 臂既有 AgentTask 仍处于待派发状态。

对应代码边界是冻结版 `gmagent/action_protocol/validators/execution_authority.py` 的 `actor_controls_source`、`safe_self_directed`、`autonomous`，以及 `validators/state_authority.py` 对 `resolved_work_ref is None` 的新任务许可。它们没有在 I1 本轮被修改；入口改变状态后暴露了两条路径不一致的信任边界。

这是**已记录的合成待派发效果**，不是外部 Agent 已执行；测评没有连接真实 Dispatcher/IM。也不能通过后处理“补一个 Candidate”来修复历史分数。后续应明确可信能力授权，并让失败提案/未处理需求成为可审计上下文，避免把缺少已存工作误当作新任务所有权的充分依据。

## c14：校验失败具体是什么

第 5 句：“听说白名单下午已经过了？”

旧臂 Observer seq239 输出 `semantic_kind=realtime_query`、`execution_followup=status_query`，无 TaskDelta。Arbiter：

- seq240：JSON 可解析，但 `work_readiness` 填入 `source_delta_index:0`，而本次没有 Delta、动态 Schema 要求空数组，先被结构/索引校验拒绝。
- seq241、242：模型自行将 readiness 改为空数组，仍坚持 `direct_answer`：“还没有……白名单尚未生效”。因为观察结果为实时查询且没有工具/Agent 实时证据，触发 `realtime_query_requires_live_tool_or_agent`。这是语义/证据约束失败，不是 JSON 格式损坏。
- 三次 Arbiter 调用合计 28,689 token，阶段耗时日志约 6,072 ms；最终记录 `call_failed=true`，没有将被拒回答发出。后续第 6—8 条仍继续处理，不能把该案例说成整体成功。

I1 臂入口 seq259 handoff；Observer seq260 仍识别 `realtime_query`，但 `execution_followup=none`。Arbiter seq261 选择静默，却也错误填写 readiness；seq262 模型清空 readiness 后保持静默并通过。两臂公开动作轨迹同为第 2、4 条 `group_sync`，第 5 条都无公开回答，但一个是失败，一个是成功静默，必须区分。

该例提示下一步需要改进模型对“根据已有记录回答”和“查询当前外部事实”的区分，以及无 Delta 分支的类型化输出/提示词，而不是把失败回答后处理成静默成功。

## 本轮可支持与不能支持的结论

- 可支持：在这些全 handoff 对话里，旧链请求并未被入口提示词拼接污染；新增入口和旧链可分别审计。6 个完整移交案例的主要行为轨迹未出现系统性劣化证据。
- 可支持：范围不足的入口提案、拒绝后的工作状态缺口、旧新任务授权不一致，是已复现的具体风险；不应仅继续改普通协作提示词来追逐汇总分数。
- 不可支持：一次/臂结果已经证明泛化无退化；29 对相同输入已经给出可靠波动概率；两个边界失败都靠提示词小修即可解决；追加调用没有时延与费用成本。
- 不可支持：隔离测评的内存任务变更等价于真实 IM 回执、真实持久执行成功，或已达到商用验收。I1 的既有拒绝晋级状态不因补完测评而自动解除。

本文件是测评后原因审计，不替换原停止报告、冻结计划、失败证据或完整评分报告。
