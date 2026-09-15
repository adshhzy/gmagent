# 数量要求与撤回范围修复（2026-09-15）

本轮落实GF-06/22/25：不丢未完成要求，不后处理改写LLM决策。仅修改participant建群模块、相关测试/评分器；不修改通用意图，不切换默认协议，不部署或重启。

## 行为与协议

真人、Agent、总成员各有独立目标与上限。降低上限与旧目标矛盾时整批拒绝；不自动清目标。明确同时撤回目标并降低上限的完整提案可以执行。

| 用户要求 | legacy数量操作mode / typed relation | ParticipantEdit执行字段 |
| --- | --- | --- |
| 只取消Agent上限 | `clear_max`，value=null | `clearLimits=[max_agents]`，保留目标；恢复系统硬上限8及default来源 |
| 只取消真人/总成员上限 | `clear_max`，value=null | `clearLimits=[max_humans/max_total_members]`，保留目标 |
| 只撤回精确目标 | `clear_target`，value=null | 对应target_*，不改上限 |
| 撤销目标与上限两项限制 | 原有`clear`，value=null | 原有全清含义，不静默变成clear_max |

仅取消上限的原句若LLM输出clear，整批拒绝，不能后台改成clear_max。证据中的否定、条件、其他主体和非法兄弟项不被丢弃。clear_max本身不请求Agent、不刷新推荐；数量专用变化继续复用原用途，缺少数量基数不再付费重读同一句。

撤销操作须检查证据所在的原始分句：不能通过截短 evidence 绕过“不能／不允许／不准取消”的否定。拒绝不能变成 keep 等另一成功动作，也不能为纯否定语句制造数量待办；混合请求仍须保留真正未执行的要求。

现有数量撤回的前置语义分流补充“上限”：取消上限不得被泛Agent快捷入口吞成重新推荐。此判断在LLM之前，不改变模型返回后的决策权。

无需新增HTTP端点或修改通用意图。宿主继续调用专用场景事件接口`POST /api/v1/special-scenarios/group-formation/events`，按既有作用域/revision/outbox更新同一草稿。以上操作JSON是内部小解析协议，不是可绕过宿主授权的外部邀请命令。集成概览见[独立接入说明](group-formation-standalone-im-integration.md)。

## 数量待办

完整通过语义授权、但因真实数量状态冲突而拒绝的纯数量提案，保存为**不可执行的字段槽**：

```json
{
  "reason": "count",
  "text": "Agent上限降到2个",
  "messageId": "synthetic-source-message",
  "quantityTargets": ["agent"],
  "quantityRequirements": [
    {"field": "max_agents", "relation": "max", "value": 2, "evidence": "Agent上限降到2个"}
  ]
}
```

沿用原requirementId来源规则。原始LLM提案留在decisionAudit，拒绝时effectiveOperations为空；这里不是待自动重放的操作队列。

- 只改target_agents，不解除max_agents槽；改名、查询、选择和确认也不解除。
- 本轮明确成功写入/撤回同一字段，才解除对应槽；不自动补执行另一条历史要求。多主体只解除已处理字段。
- 混合请求无法完整表示时，全句保留`opaque=true`，不能截取数量前缀后遗失用途/人员等要求；必须明确撤回再重提。不会自动重放被阻塞的创建。
- 旧待办不批迁、不猜数值；仅能证明完整字段范围时解除，否则保留。未知或损坏的槽保留待办，不因未知结构崩溃或清空。

例如：目标4/上限4→要求上限2（冲突待办）→只把目标改2（上限仍4，待办仍在）→查看/确认（不绕过）→明确把上限改2（完成待办）。这与偷偷执行历史上限要求不同。

## 事务及前后端边界

所有经过`apply()`的数量字段写入在持久事务内复验，不依赖是否携带decisionAudit；start使用新草稿默认，不借旧草稿上限。冲突回滚整个批次，保留原审计；同字段clear+set和未知clear字段拒绝。推荐前使用相同数量投影，已确定冲突时不调用推荐器、不把目标置空来凑推荐。

卡片手动选人/Agent的独立API仍遵守GF-12：ordinary推荐目标可按用户手选名单派生，严格目标不自动放宽；超硬上限保存待确认计划时显示needs_input且最终不能创建。本轮不扩大该既有API为新的强制拒绝规则，不声称所有卡片计划始终满足目标≤上限。

## 验证与评分边界

新增7段26轮合成连续集`conversations_quantity_scope_20260915_v1.json`，包含正确系统反应、明确初态和逐轮持久状态断言。错误clear仍由负向pytest验证拒绝，不注入错误提案再要求后台纠正。原金标、冻结基线及旧报告保持不变。

评分器为新待办形状增加独立来源校验，不能调用生产helper来自证；宽证据、未覆盖复合尾句、opaque等不予豁免。clearLimits只允许金标指定字段的变化；清max_agents的来源切换是已声明表示效果，清真人上限不能获准修改Agent来源。

配对比较必须统一使用本轮评分器重新跑基线70148cd1与候选，不能把评分器变化算成产品提升。离线默认13套新金标+本轮专项各一次；真实LLM核心/追问各三次，专项双协议与代码缺省legacy另测。配置均3秒/256输出token，推荐及创建仍是桩，不证明商业验收。

旧测试中仍有“只降低上限却期待隐清目标”“只取消上限却注入clear并期待全清”等契约冲突；本轮保留失败，不改旧金标换分。最终测评、逐轮差异、已知欠账与未测项另见本轮reports/20260915_quantity_scope_validation.md。
