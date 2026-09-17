# I1.4r3：初始授权交互协议修复

状态：修复与固定33会话/109消息测评已完成；仍为开发候选，不通过发布门禁。
实测冻结提交 `5ef3eb49`。完整报告：`reports/INDEPENDENT_ENTRY_I14R3_COMPLETION_20260917.md`。
未切默认、未重启服务。
前版安全快照 `safety/pre-lifecycle-i14r3-20260917` → `95af6946`。
分支 `codex/v696-lifecycle-i14r3-20260917`，工作目录为隔离的 `gmagent-v696-narrow-20260915`。

## 单变量修改

仅修改 `action_schema_scope.py`：I14 中 Observer 已明确输出
`execution_commitment=agent_handoff` 且 `explicit_agent_handoff` 证据时，
初始 Schema 保留可选 `request_authorization`。它不再依赖 N1 入口是否启用或 IM 是否带 @。
这与既有修订阶段的结构化 handoff 判据一致，不需要先尝试一次不获准的执行。

不改 Prompt、Observer、路由、权限校验、后处理、金标或模型调用阶段。
不根据聊天关键词强制选动作；静默、等待、其他合法交互仍可选。
`invoke_agent`、`request_approval` 原先的执行限制不变；同一信息不会因此获得派发权限。
legacy/i12/i13 恢复后与冻结源码一致。当前文件保持150行，不新增运行时模块。

## 验证与边界

脱敏归档：上轮 c003 m2 原始错误提案仍因 action/purpose 不一致被拒，绝不改写。
前版真实修订产生的合法授权提案原样进入初始 parser/compiler，一次通过且无执行。
既有 `effective_plan_status` 本来就将正确授权交互标为 NEEDS_APPROVAL；不新增状态“补分”。
另测普通需求不扩张授权动作域、N1 开关不影响此修复、真实执行仍拒绝无权用户。

真实回归固定33会话/109消息：main19、heldout5、batch2、notice1、boundary6一次。
官方 DeepSeek deepseek-v4-flash，thinking disabled、temperature 0、连接复用；
与已归档 I14r2/I14r1、同期 I13 和历史最佳的同案例交集比较，非随机同期 A/B。
新预算独立计费台账，最多420 POST、2.9M总token（含保守请求预留），预计约2.0M。
完整跑所有预注册首轮；模型负向不提前停。网络/额度/来源/不确定请求停止并如实披露。
连续对话消费真实前轮状态；不连接外部IM、Agent、Dispatcher，不冒充商用全量测试。

授权请求修复不包含普通派发ACK、失败状态回答和多工具协议问题；这些仍单独审阅，
不能用一次模型成功或总体分数掩盖。旧归档报告与冻结金标只读。

冻结前离线全套：2870 passed、95 skipped、7 subtests passed，63.93秒。

真实结果：32/33模型有效，298 POST，1,947,928 token，输入缓存命中88.80%。
main19严格8/19（上版7/19），P8机会F1 93.33%（上版76.92%，同8例历史最佳100%）。
目标授权请求首次原生正确，但Observer状态权限错误仍引入一次无效Action修订。
不得遗漏负向：无人承接诊断三轮静默；旧实时查询拦截再现，main19有效18/19、商用口径4/6。
确认前不执行、一句话任务6/6、长聊仅末句回复均守住；普通派发无ACK、失败状态无依据承诺仍未解决。
