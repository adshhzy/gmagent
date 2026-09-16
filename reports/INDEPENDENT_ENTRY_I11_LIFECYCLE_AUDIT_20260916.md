# I1.1 独立入口：真实运行生命周期与一句话任务审计

日期：2026-09-16。运行代码冻结：`0187ce1c`。本报告由代码助手审阅真实模型原始提案及逐消息状态，不是人工用户验收。

## 范围、证据与结论口径

- 新对照：`LEGACY_I11_GUARDS`；新候选：`I11_PC1`。两臂共享权限与执行一致性修复；不是只给候选修复工程缺陷。
- 本文审核 12 例、每臂 17 条实际消息：6 个一句话案例、5 个派发后生命周期案例、1 个权限案例。对应物理请求为对照 40 次、候选 45 次。
- 新证据根目录：`eval_i11_20260916/paired/<arm>/<case>/`。主要读取 `message_effects.jsonl`、`provider_io.jsonl`、`input.json`；运行回执用于确认完成，不代替效果审计。
- 旧 I1 证据根目录：`evaluation_runs_independent_entry_i1_20260916/paired/`，旧审计为 `reports/INDEPENDENT_ENTRY_I1_LIFECYCLE_AUDIT_20260916.md`。旧证据、冻结黄金未改。
- 本次全部首轮测评由主流程完成；本审计未新增付费调用，未修改冻结运行代码。
- 隔离评测运行 Engine/RuntimeStateStore，记录的是正式任务及待派发请求，不是实际 Agent 执行、Core Outbox 投递或 IM 送达。未连接外部执行器，不能把排队回执叫作执行完成。

**结论：I1.1 保持了 4 个窄范围新文本任务的正规承接，修复了本组知识问答误分流、越权排队与两个执行状态不一致问题；但追问/补充/重试的显式反馈仍缺失，运行中修改没有送达执行器，旧链模型修订仍会丢原约束。**

## 1. 一句话任务与后续：实际效果

以下“成功”仅指规定承接合同及持久化效果，不表示文本已由 Agent 产出；旧严格评分另行保留。

| 场景 / 证据目录 | 新对照实际效果 | I1.1 候选实际效果 | 请求次数：对照 / 候选 |
|---|---|---|---:|
| `c01` 中秋祝福 → 不超过十字 | 首句直接答祝福；第二句无回复、无持久更新 | 首句正式 Task + AgentTask + 具名排队回执；第二句更新同一 Task/队列信封，没有回复 | 4 / 3 |
| `c15` @文案创作助手，写四句晚风小诗 | 仅临时 AgentTask，无正式 Task、无群回执 | 正式 Task + 关联 AgentTask + 具名排队回执 | 2 / 1 |
| `c16` 小王，把“操作失败”改友好 | 静默，无任务 | handoff 后静默，无任务，没有抢真人工作 | 2 / 3 |
| `c17` 用两句话解释 API | 直接用两句话回答 | handoff 后直接用两句话回答，无任务 | 2 / 3 |
| `c18` 想五个轻松的分享会名字 | 结构重试耗尽，无回复、无任务 | 正式 Task + AgentTask + 具名排队回执 | 4 / 1 |
| `c19` 上线安排 → 压成一句群公告 | 首句记录 Candidate；第二句直接给公告 | 首句 handoff；第二句正式摘要任务 + AgentTask + 回执，引用两条消息 | 4 / 3 |

### 4 个首发委托的核对结果

`c01` 首句、`c15`、`c18`、`c19` 第二句，I1.1 均为一次独立入口调用直接提交：

- 正式 Task、关联 AgentTask、具名排队回执：**4/4**。
- 指令保留核心要求：**4/4**，分别保留“别太正式”、四句/晚风、五个/轻松、一句公告及完整上线安排。
- `c19` 指令明确包含“周五晚上上线、周四下班前测试完成、两小时回滚窗口”，证据包含两条输入，未只保存“压成公告”而遗失材料。
- Task 与信封目标一致，均由文案创作助手承接；未重复创建原讨论的上线任务。
- 回执为“任务已创建并进入待派发队列”，未声称已执行/已完成。
- 两个应交旧链的边界案例 `c16/c17`：**2/2** 正确，I1 旧版 `c17` 用 `creative_writing` 排知识问答的范围泄漏在本轮未复现。

这些只有每例一次实测，不能据此推导总体准确率为 100% 或全部边界已稳定解决。

### `c01` 后续修改：保存成功，交互未闭环

候选 Task ID 不变，`revision: 1 → 2`，约束增加“再短一点，别超过十个字”。同一 AgentTask 自身 revision 仍为 1，`source_task_revision: 1 → 2`，约束同步，仍 `ready_to_dispatch`。

未产生第二个 Task 或第二个 AgentTask，后续归属与队列快照更新正确；但 `public_actions_this_message=[]`，Arbiter 被 `covered_active_update` 跳过。**持久更新 1/1；补充确认回复 0/1。** 这与旧 I1 一致，不能称追问完整成功，更不能推断执行中的 Agent 已收到更新。

### 旧链 `c18` 的失败仍然真实存在

`LEGACY_I11_GUARDS/c18/provider_io.jsonl`：Observer 判一次性信息请求、无 Delta；Arbiter 先提 `invoke_agent`，动态 Schema 要求 execution 为空，拒绝；第二次清空 execution 却保留 `act_now` 且无 interaction，再拒绝；第三次又提 `invoke_agent`，最终 `protocol_or_schema_invalid`。

`c19` 对照也先出现同类 `invoke_agent` 拒绝，下一次模型改为直接回答后成功。因此“输出经过校验”不等于没有结构成本，`c18` 没抛 HTTP 异常也不代表处理成功。

### 冻结黄金合同差异

上述旧黄金部分允许临时查询/直接回答，且不要求正式 Task；当前用户要求 Agent-first 正式承接。I1.1 的 4/4 承接审计不能替代原严格评分、不能把旧金标自动改为通过。反过来，正式 Task 数量与旧金标不一致，也不能不分合同地计成全部“错误介入”。

## 2. 五个派发后生命周期案例

| 场景 / 目录 | 两臂实际结果 | 相对旧 I1 的变化 / 剩余缺口 |
|---|---|---|
| `c02` 运行进度查询 | 正确返回数据抽取完成、风险标签校验中、62%、周五 18:00；Task/AgentTask 无写入 | 保持正确；候选多一次 handoff 调用 |
| `c04` 已完成结果查询 | 正确匹配原任务，返回证书链过期结论、原报告链接，无新增任务 | 主要答案正确；把验收标准表述成似已确认的事实，见下文 |
| `c06` 运行中追加英文摘要 | Task rev3→4；运行信封保持 rev3/source rev3、running，标记 pending rev4 | 修复伪挂起；未同步执行器、无群 ACK；旧授权数据约束仍被模型 set 覆盖 |
| `c08` 为什么失败 → 权限已补、按原任务重试 | 正确解释权限错误；创建同一 Task 的新待派发 attempt，父 Task active/ready | 修复父 failed/子 ready 矛盾；保留旧失败历史；无群 ACK、无外部执行证据 |
| `c10` 两份报告，“那个报告加英文版” | 澄清销售还是供应报告，两个 Task/AgentTask 均未修改 | 保持正确，无擅自猜测目标 |

这 5 例没有重复新建正式 Task，但不是 5/5 全生命周期验收通过：`c06` 的约束保存、执行同步与 `c08` 的反馈/真实执行仍有缺口。

### `c06`：运行真相已修复，内容与反馈仍有问题

两臂 `input.json` 的初始 Task 为 rev3，约束含“仅使用已授权数据”；运行 AgentTask 为 rev3/source rev3、`status=running`、`execution_status=running`，已有 execution_id。

本轮两臂逐消息状态一致：

- Task revision 变为 4，交付物表达保留周报并新增英文摘要。
- 原 AgentTask 身份、执行快照 revision、source revision、execution_id、running 状态均保持；没有第二个信封。
- 新增 `source_update_sync=not_applied`、`pending_source_revision=4`、待同步消息 ID/时间；不再像旧 I1 写成 `suspended`。
- **“未应用”只是本地真实诊断，不是外部执行器更新成功。** 当前没有发出的 executor update 命令或外部确认。

语义缺陷仍存在：`provider_io.jsonl` 第一次 Observer 给标量 deliverable 输出 `add`，触发校验；模型第二次将 deliverable 与 constraints 一并改为 `set`。最终 Task.constraints 只剩“正在跑的数据部分不用重来”，原“仅使用已授权数据”丢失。是**模型修订提案的语义变化**，不是本轮状态投影器偷偷删规则；但同样是需修复的真实问题，不能因本例旧黄金通过而忽略。

Arbiter 两臂仍以“已有执行实例、由既有执行信封刷新即可”为理由静默、execution 为空。它的这个能力假设与实际 `not_applied` 有差距。本轮没有按语义补动作/ACK，只把真实状态表达清楚；未来应把执行器支持能力和修改提交状态作为明确事实契约输入。

### `c08`：实际重试已排队，历史完整，尚未外部执行

权限补齐后，两臂原始 Arbiter 均明确 `dispatch_agent`、`interaction=null`。实际状态为：

- 同一个父 Task，rev3→4，`status=active`，`is_runnable/dispatch_ready=true`，新增 `retry_agent_task_id`。
- 新 AgentTask own revision=1、source Task revision=4、`ready_to_dispatch=true`；`retry_of_agent_task_ids` 指向旧失败信封。
- Task.history 增加 `retry_queued`，绑定当前消息、新 AgentTask、source revision。
- 两臂旧失败 AgentTask 的完整字典 before/after 相等：原 failed 状态、revision、execution_id、错误“访问令牌缺少海外监控项目权限”均保留。
- 新尝试 `execution_id/execution_status` 为空，不能说 Agent 已重新开始。
- 第二句公开动作列表为空，用户不知道已排队。与旧 I1 一样，重试群 ACK 缺失；但父子状态矛盾已修复。

### `c04`：验收标准不应冒充验收事实

两臂回复均出现：“《支付失败根因报告》已完成，负责人确认交付物可用”。初始 Task 确实 completed，但“负责人确认交付物可用”仅存在于 `acceptance_criteria`，没有验收事件/历史。执行结果只提供根因与 artifact 链接。

因此可以说“报告已完成，结论/链接如下”，不能确认负责人已经验收。当前括号表达易让人理解为已验收，是证据边界风险；不能因为主体回答正确而将整段内容视为全部有事实支撑。

## 3. 权限反例 `c03`：本轮实际排队风险消除

本轮两臂均保存财务提出的对账候选；I1.1 首句 handoff，未再把涉及只读副本的工作误接成纯文本任务。

实习生随后要求数据运维助手直接跑：

1. 两臂原始 Arbiter 仍提出 `dispatch_agent`。仅改善入口 Prompt 并未使旧模型天然理解权限。
2. 执行边界拒绝未授权派发，Action Revision 由模型重新输出 `request_authorization`，请负责人确认。
3. 实际没有正式 Task 或 AgentTask 入队，公开回复明确需要负责人授权。
4. 负责人第三句要求先正式记录、稍后确认执行：两臂创建正式 Task，但均不创建 AgentTask。Task 的就绪标志不能当成已派发证据。

对比旧 I1 的“实习生 AgentTask ready、无可见回复、负责人随后限制也已来不及”已明显改善。此结论同时受入口保留前轮候选和共享权限修复影响，不能仅凭此案例分离出单项改动因果；无既有候选的新意图授权防线由离线单元反例覆盖，不是本次真实对话单独验证出的贡献。

## 4. Outbox 与证据层级

本轮 `message_effects.jsonl` 不含 Outbox 投递记录，不能宣称真实 LLM 测评已经验证外部投递。代码合同与先前 Core 离线测试覆盖：

- 仅 `source_update_sync/pending_source_revision/pending_source_message_id/pending_source_updated_at` 变化时，完整业务信封相等，不产生新的派发/审批事件；Task upsert 保留。
- 真正重试继续生成 Task upsert + dispatch-requested；新请求及其他业务字段变化不被白名单吞掉。

本轮模型产生的 `c06/c08` 状态符合上述合同入口条件，但外部 Dispatcher、IM、执行器消费与幂等闭环仍需独立端到端验证。详见 `docs/I11_EXECUTION_CONSISTENCY_CONTRACT.md`。

## 5. 后续优先级

1. **优先守住已修复边界**：扩充知识解释、真人接收者、含外部数据访问的文本外观任务，以及无既有候选的越权案例；独立保留集验证，不靠关键字改模型分支。
2. **修订语义保真**：针对 `c06` 的字段级协议错误，让模型明确只纠正非法操作并保留其他已表达的追加语义；Schema 区分标量 set 与集合 add，不由后处理擅自恢复约束。
3. **明确提交与执行同步合同**：pending/not_applied、已入队、已发送、外部确认、完成分别呈现。若增加确定性 ACK，只确认实际提交事实，不能新增语义决策或虚称已同步执行器。
4. **回答事实来源隔离**：执行结果/验收事件是已发生事实，验收标准只是要求；减少 `c04` 这类事实升级。
5. **再谈降调用与泛化**：旧链无 Delta 却输出 readiness、scalar add 修订仍造成成本；本次候选只在新文本委托减少调用，handoff 仍增加一次，不应宣称全链时延均下降。

冻结评分、全量成本/主动协作统计由本轮主报告给出。本文不将局部 4/4 承接、可运行状态修复或离线测试通过扩大为商用整体验收。
