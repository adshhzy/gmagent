# GF-34：零 Agent 完成校验与长字段证据

日期：2026-09-18。基于 GF-33；不更改 LLM 决策，不新增通用意图逻辑，不改 HTTP 路径、SQL、卡片结构或默认模型。仍使用 legacy、1024 输出上限、3 秒、零自动重试。同步代码不代表服务已加载。

## 1. 零 Agent 的存储等价，不是语义改写

已有执行协议把明确 `count/agent/exact/0` 或减至零的 delta 保存为 `agent_policy=forbidden`、`target_agents=None`，清空 Agent 选择、推荐与请求。旧完成校验直接比较 `None == 0`，导致正确完整提案执行后又抛 `pending_resolution_effect_unfulfilled`、事务回滚。

新增只读零目标视图：仅 forbidden、目标为 None、无选择 ID/方案、无推荐和请求的既有组合读作目标零。缺失目标、requested 或残留选择不等于零；不修改草稿表示，不改 count 的原始 mode/value，不从用户文字猜数量。

- exact/delta 的结果完成检查、已有 typed 数量槽完成检查共享这一只读表示。
- max、clear_target、clear_max 仍分别校验原字段和关系，零目标不能完成零上限，也不能代替清目标。
- partial 仍保留整项；opaque 是否完整完成仍由模型显式决策。没有补 complete、删兄弟动作或后台重放。
- 既有同槽同值重述记账仍单列 `quantityCompletionAudit`；不伪造模型操作。

## 2. 失败返回与宿主集成

已验证的完成提案若实际关联效果未落实（例如人员未解析或推荐失败），现在使用已有专用拒绝通道。`routingTrace.rejectionCode=pending_resolution_effect_unfulfilled`，`failureStage=execution`，原始提案保留、`decisionAudit.outcome=rejected`、`effectiveOperations=[]`。

业务批次全部回滚；拒绝审计与非执行 opaque 待办可以保存。已有独立事件 API 返回可审计澄清卡片，HTTP 200 不是业务成功。宿主采用返回的新 revision；同 messageId 重试不重复解析、不追加卡片、不重放操作。

只处理这个既定客观效果错误；ID、来源摘要、版本、身份绑定等校验和其他 ValueError 不被笼统吞掉。不得将失败改成 complete、partial 或“部分成功”。GF-32 两个旧测试由异常传输断言改为明确拒绝断言，业务回滚和不注册检查继续保留；这是接口错误处理契约修订，不是模型理解能力提升。

## 3. 长字段生成提示

基础提示词、wire schema、evidence 1–120 字限制不变。仅当前原句长度超过 120 字时，在生成前追加一段少于 100 字的提示，要求 evidence 取短连续片段、字段 value 保留完整用途/群名。触发只读原句长度，不识别业务意图，不为短句增加开销，不在模型返回后截 evidence、补 value 或去掉语言前缀。

这是 legacy 紧凑操作提示的局部增量，未改 typed 提示或切换默认协议。输出若仍不合法，继续整批拒绝；模型把“群用途改成：”纳入用途的语义错误不能后台剥除。本轮一批新样本确实出现过该错误，后续批次没复现不代表已修复。

## 4. 验证范围

新增 36 项 pytest（含 SQLite、真实 HTTP 路由/核心/outbox、幂等、正确/错误提案、长度边界）；新增 4 段 8 轮连续开发集。v1 查询轮漏检上轮用途的传播，保持 v1 不变，v2 只加状态断言，输入、初态、动作金标和离线提案保持相同。

长字段/零目标专项在同配置真实模型下 0/16 → 16/16，但旧集仍有逐轮退化，冻结门禁未通过。完整结果、版本差异和剩余问题见 [GF-34 验证报告](../reports/20260918_gf34_validation.md)。推荐仍为合成 stub，注册仍为 Mock，不代表真实 IM 验收。
