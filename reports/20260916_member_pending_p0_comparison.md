# 固定错误提案：未完成加人要求的实际创建出口对照

本报告是离线执行安全验证，不是 LLM 准确率或真实 IM 验收。所有身份为合成测试名录；未调用网络模型或生产 IM。每个版本的两种错误形状各用独立临时 SQLite，拒绝和随后确认连续消费真实持久状态，未在轮间按金标重置。

基线为 `02a9500d97a47a04b59dcd92c429017d185f0cb9`，候选为 `5da663e82a2b0e93df2def1c06b78f1eccf99408`。各自从已冻结 source 目录独立导入；报告含实际加载的 `participants.py` 和 `participant_pending.py` SHA-256，另用 Git blob ID 核对快照文件与对应提交一致。

## 完全相同的两轮输入

1. 已保存可创建草稿，真人名单为发起人和查勇。用户说“把石磊带上”。固定注入两类真实失败形状之一：非法 `op=add`（schema 拒绝），或 `op=set,target=members,mode=add`（编译拒绝）。通过生产 `service.interpret` 解析与 `apply` 保存链路，模型替身只返回固定 JSON，不执行任何业务。
2. 用户说“确认建群”。注入合法 `control/create` 提案，经编译后执行。registrar 直接深拷贝其实际收到的完整 draft，不用回复文本、`createdGroups` 计数或数据库名单推测创建载荷。

| 错误模型形状 | 基线拒绝后待办 | 基线确认后实际出口 | 候选拒绝后待办 | 候选确认后实际出口 |
| --- | ---: | --- | ---: | --- |
| schema 非法 `op=add` | 0 | created；registrar 调用 1 次；缺少石磊 | 1 | needs_input；registrar 调用 0 次 |
| 编译非法 `set/members/add` | 0 | created；registrar 调用 1 次；缺少石磊 | 1 | needs_input；registrar 调用 0 次 |

两版均原样保留注入提案，拒绝编辑均没有执行操作或加入/删除成员。schema 失败发生在构建操作对象之前，因此该分支 `rejectionAudit=null`，错误分类与原始固定提案单独记录，不伪造“模型已正确解析”的审计。编译拒绝分支保存原始操作和空 `effectiveOperations`。

候选没有自行把石磊加入名单：最终持久草稿仍为发起人和查勇，但存在未完成要求，不能创建。修复的是“错误模型输出被拒后原要求丢失”的执行安全问题，不是将错误模型改写成正确加人动作。

本探针没有在基线创建后重置状态或伪造恢复。重新明确添加、逐人撤回、指定待办 ID 撤回及最终准确创建名单，由独立连续 pytest 覆盖。

原始合成证据：[基线](20260916_member_pending_p0_baseline.json)、[候选](20260916_member_pending_p0_current.json)。运行脚本在隔离临时目录 `.tmp/member_pending_20260916_v1/probe_rejected_member.py`，不属于冻结业务源码，也不提交到交付代码。

最终候选复核：后续边界修订冻结为 `94578e1d701a5eab1541bb36d01962d023c6eb6d` 后，已从 `.tmp/member_pending_20260916_v4/current` 对两种错误形状重新执行独立探针。[最终原始证据](20260916_member_pending_v4_p0_current.json)仍为拒绝后各保留1项待办、确认时 registrar 0次、最终 needs_input。上文初始候选证据不覆盖、不替换；最终报告引用本次新证据。
