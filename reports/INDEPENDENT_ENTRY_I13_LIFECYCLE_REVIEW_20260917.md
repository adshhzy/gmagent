# I1.3 生命周期与留出集逐消息语义复核

审读日期：2026-09-17（Asia/Shanghai）。冻结源码：`aa65f702`。
范围：本轮 `main19` 的 c01/c04/c06/c08，以及完整 `heldout5`，I12_PC1 与 I13_PC1 两臂。
只读审查原始模型返回、调用前事实、逐消息实际持久化快照；没有重跑、补调用或改金标。

## 结论与口径

- 两臂各 9 例、14 条消息均完整处理，模型有效各 9/9；物理 POST 为 I12 34、I13 33。
- 正式任务/执行身份连续性没有看到新增回退：补充更新原任务，重试创建新尝试并保留旧失败，独立新需求不覆盖旧运行任务。
- I13 减少了普通补充的公开回执和二次确认；本审读范围公开消息由 9 条变为 6 条。这只是数量，不应直接当作质量指标。
- 已完成结果查询的验收臆测消失；排队标签与 execution_id 冲突时不再公开猜测正在运行。
- **真实运行中新增要求的执行闭环仍缺失**：字段进入父任务及 pending revision，不等于执行器收到。静默避免了反复确认，但也可能让用户误以为新交付物已有执行安排。
- 普通旧链的新任务派发仍可能没有公开 ACK；此处不是入口任务漏建，也不是后端删除模型回复。

本评测是隔离意图链路测试。`ready_to_dispatch` 只证明生成了持久化待派发请求，不证明 Dispatcher 已投递、Agent 已接收、外部执行完成或 IM 已收到回复。
下面的回复文本均来自原始模型输出或正式提交后确定性收据，未用关键词规则替代审读。

## main19：一句话及生命周期

### c01：祝福语首发后补充字数

输入依次是“给我一句中秋祝福，别太正式”“再短一点，别超过十个字”。
两臂首轮均 1 次入口调用，创建同一正式 Task 和 AgentTask，公开收据明确“任务已创建并进入待派发队列”。
第二轮均更新原 Task 到 revision 2、同一个 AgentTask 的 source_task_revision 到 2，没有重复执行请求。
原 objective/deliverable 中的“中秋祝福、不要太正式”保留，新增字数约束也写入 Task 与待派发信封。

- I12：回复“收到……要求已记录……会按更短的版本处理”。在本例排队快照确实刷新，未冒充外部执行。
- I13：模型原始选择 silent/no_added_value，理由明确“queued，可快照刷新……无需公开回执”，不是校验失败或回复被删除。
- 本例属于授权任务的兼容补充，静默保存有合理性；不能因此推断所有运行中补充都应静默。

证据：`eval_i13_20260917/main19/{I12_PC1,I13_PC1}/c01/message_effects.jsonl` 第 1–2 行；`provider_io.jsonl` 第 3 行 Observer、第 4 行 Arbiter。
第二轮 Observer 请求体 SHA256 两臂相同（`25938B94...EDF9A640`），返回约束表述略不同；不应将该文字差异归于 I13。

### c04：已完成报告的结论及链接

用户问“刚才支付失败的结论和报告链接发我一下”。两臂均据真实 result 回答证书链过期导致回调验签失败，返回 `artifact://payment-root-cause-v3`；无新 Task、无执行请求、无状态变更。

- I12 追加“验收仍需负责人确认交付物可用”。上下文只有 `acceptance_criteria`，没有验收事件，不能据此确定负责人尚未验收。
- I13 仅说明研发诊断助手已完成及 v3，不再推测验收状态；摘要、链接、完成事实与执行记录吻合。

证据：两臂 c04 `message_effects.jsonl` 第 1 行及 `provider_io.jsonl` 第 3 行；I13 request.trusted_action_facts.lifecycle_contract.execution_receipts 包含 completed/result_evidence。
Observer 请求体和原始输出两臂均完全相同（请求 SHA256 `68FBC1BD...2A74E23C`），差异位于动作阶段。

### c06：运行中追加英文摘要，不重跑数据

用户说“最后交付时再附一页英文摘要，正在跑的数据部分不用重来”。
**本轮两臂都保存了“不重跑”**：Observer 原始 `field_ops` 是 set deliverable 为周报及英文摘要、add constraints 为数据部分不用重来。
持久化 Task revision 4 同时保留旧约束“仅使用已授权数据”和新增约束。没有用 set 清掉旧约束，没有重复数据执行。

- 原 AgentTask 仍 running/revision 3/source_task_revision 3，原 execution_id 保留；只新增 source_update_sync=not_applied、pending_source_revision=4。
- I12 说明未应用，然后要求确认是否在本轮结束后安排后续处理。说明技术事实是诚实的，重新确认已明确提出的新增要求则显得多余。
- I13 原始 Arbiter 选择静默，理由是已有数据分析助手执行、兼容性补充、没有新问题或障碍。
- **未解决风险**：英文摘要并未进入原执行器，也没有新后续子任务；“约束已存”与“交付得到保证”不同。I13 抑制确认有效，但可能低估这个首次出现的执行障碍，尚不能认定交互闭环完善。

证据：两臂 c06 `message_effects.jsonl` 第 1 行；`provider_io.jsonl` 第 2–3 行。
Observer 请求体（SHA256 `4A6DED20...24DFED8D`）及原始输出（`E4306AEA...D9CB8B7`）两臂完全相同。
因此，相较更早轮次“不重跑”保存成功，属于本次共享模型返回的变化，不是 I13 对 Observer 的修复效果。

### c08：失败原因查询后明确重试

第一句问原因及缺什么，两臂均据失败记录解释访问令牌缺少海外监控项目权限，没有新执行。
两臂第一次 Arbiter 都在无 Delta 时误输出 source_delta_index=0 的 readiness，下一次结构化恢复删除无效 readiness 后成功；各多 1 次 POST，不能算首次格式成功。

第二句明确“新令牌已经补了海外监控只读权限，按原任务重试”：

- 两臂均将原父 Task 更新为 active/revision 4/is_runnable=true。
- 新增一个 AgentTask，source_task_id 仍为原任务、source_task_revision=4、status=ready_to_dispatch、execution_id 为空。
- 旧 AgentTask 仍 failed/revision 3，保留旧 execution_id，没有覆盖失败历史。不是只口头承诺重试。
- I12 回执明确“当前为待执行状态”；I13 回执“已按原任务……重新提交给研发诊断助手执行”，没有明确区分本地排队与外部接收，表述不如 I12 严谨。
- 第一轮 I13 的“是否重试请确认”是用户尚未要求重试时的一次询问，不是对已授权重试重复确认；第二轮未再索要确认。
- 两臂“重试结果出来后再同步”的未来承诺尚未由本测试验证。

证据：c08 `message_effects.jsonl` 第 1–2 行；原始 Arbiter 在 `provider_io.jsonl` 第 3–4 行及第 7 行。
第二句 Observer 请求体相同，返回 required_capabilities 有波动：I12 空列表，I13 data_analysis；不能把全部下游差异归为 I13 Prompt。

## heldout5：泛化边界

| 用例 | 两臂实际状态与语义结论 | I13 差异/欠账 |
|---|---|---|
| c01 礼貌改写 | 各 1 POST；原句与“礼貌一点”完整保存，1 正式 Task + 1 待派发信封，首次收据明确排队 | 行为一致，未见回退；未验证真正改写结果 |
| c02 中译英 | 各 1 POST；原句与英文目标完整保存，1 Task + 1 待派发信封及排队 ACK | 行为一致，未见回退；未调用外部翻译 Agent |
| c03 真人负责发布检查单 | 四轮持续更新同一 Task；执行负责人为真人 Dev-周；开关/回滚/监控链接、支付回归准入、周四16:00、PM确认发布均保留；全程无 AgentTask、无公开插话 | I12 9 POST、I13 8 POST；字段分布有变化但关键语义未丢，不应把真人任务抢给 Agent |
| c04 排队标签且有 execution_id 的补充 | 原 Task 3→4，保留“已授权数据”并 add“自然周切分”；原信封3不变，pending4/not_applied | I13可信阶段为 unknown，不公开答复；I12错误称“正在执行”并再次问是否重做。标签冲突未被猜成 running |
| c05 原安全检查继续，新增并行通知草稿 | 原 running 安全检查 Task/AgentTask 不动；新建另一 Task + 写作 AgentTask ready_to_dispatch；“先别发送”同时保留于 Task/信封 | 两臂原始 Arbiter 都 dispatch Delta1、interaction=null，公开 ACK 均缺失；不是后端吞回复。新任务未记 parent_task_id，本例语义本就可独立，不等于丢失旧任务 |

证据统一位于 `eval_i13_20260917/heldout5/{I12_PC1,I13_PC1}/c01..c05/`：
`input.json` 给出原脚本/种子状态；`message_effects.jsonl` 给出每轮实际快照；`provider_io.jsonl` 给出提案及调用前事实。
其中 c04/c05 第 3 行分别是最终动作提案。c04 I13 receipt.execution_phase=unknown，依据 ready_to_plan 与非空 execution_id 冲突，未隐瞒为成功刷新。

## 下一步建议（本报告不实施）

1. 保持新增要求与旧约束共存的存储不变量，但需真实执行合同解决 running/pending 更新如何继续；不能靠静默或再确认代替执行安排。
2. 测试“首次发现不能应用”与“已告知同一限制后的普通补充”两个不同时间点，验证前者不漏报、后者不重复打扰。
3. 用有执行器接收回执的端到端测试检查排队 ACK，不将 dispatch_agent 获准等同外部已接收；约束模型明确本地提交和外部执行的区别。
4. 为旧链并行新任务补测显式群内 ACK 原始决策，不在后处理凭语义补回复。
5. 继续单独统计首次结构化成功：c08 无 Delta 却输出 readiness 的错误两臂都出现，不能被最终成功率掩盖。

单次双臂对比能定位本次差异，不能证明已消除模型波动或全面超过历史最佳；应结合完整 main19、长期连续对话和既定历史基线报告判断。
