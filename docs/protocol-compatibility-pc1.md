# PC-1：不改变 LLM 决策的协议兼容层

适用代码：当前 N1 分支的意图 Observer、Action Arbiter 及其有限恢复调用。
本版本不改变业务 Prompt、输出 Schema、Agent 权限、调度门禁或重试次数。

## 责任边界

LLM 负责语义、动作、业务对象及参数。PC-1 只处理已声明的表示兼容与唯一可推导的冗余结构。
结构通过不等于语义正确；适配完成后仍经过原 Schema、证据、领域一致性和执行安全校验。
不得靠丢弃动作、关联或字段来提高通过率。

调用链：原始输出 → PC-1 → 原校验与投影 → 获准的动作。
无法确定或校验不通过：原提案及错误 → 现有有界 LLM 修订 → 再次校验。
被拒绝的提案不成为可信事实或已执行动作。

## 六项显式兼容规则

| 规则 | 允许范围 |
|---|---|
| single_json_fence | 仅一个完整 JSON 的外层代码围栏；不截取混合业务说明中的 JSON |
| redundant_closing_delimiters | 一个完整根对象/数组后仅多出 1–4 个闭括号；不得丢弃第二个值、业务文字，或补造不完整根 |
| json_encoded_container | 整个根或登记的协议容器被 JSON 字符串编码时解包；不解码 instruction、message_draft、field_ops.value 或未知对象内部的文字 |
| singleton_object_envelope | interaction 仅含一个对象时去掉单元素列表包装；不选取多个动作中的一个 |
| explicit_quiet_no_action | participation.disposition 明确为 silent/defer/wait_human，且现有动作槽没有矛盾/非法值时，补缺失 interaction=null、execution=[] |
| no_delta_no_readiness_index | 可信 TaskDelta 数精确为整数 0，且 work_readiness 真正缺失时补 []；绝不覆盖已给值 |

空、缺失和未知不是通用等价关系。下列内容不补：context_links、Agent/候选 ID、任务标题、执行指令、权限、证据、add/set 操作或负责人角色。
act_now 输出了提醒，不足以推断 execution 应为空；安全 Schema 禁止执行，也不足以推断模型选择不执行。
已存在的 null、非空或非法值保留给校验，不以默认值覆盖。

JSON 重复键、非有限数、多份 JSON、业务文本混杂、无法无损解包的表示都拒绝。
压缩协议 v6.9.3 的别名和全名同时出现必须拒绝，避免字段覆盖；已有 w 时不生成另一个 work_readiness。
本版缺省补齐针对全名 action wire，未为压缩 p/i/e 添加分支推断。当前 N1 使用语义 6.9、动作 6.9.4。

## 恢复时保留信息，而不是程序修补语义

Observer 失败后，把以下内容放入 structured_retry_feedback：

- 原始完整输出 original_output 及 SHA-256；包含外层表示，不用修复后的文本冒充原文。
- 如能唯一按原消息索引定位，另提供未经改写的 rejected_observation。
- 原消息索引映射、当前修订消息 ID、明确的 rejected_unexecuted_untrusted 状态。
- 原有错误和合同说明仍保留；返回索引遵循当前恢复调用的 Schema。

Action 的现有 retry_payload_builder 也追加原始失败提案；不替换原 builder 的权限与错误上下文。
原提案不是群聊证据、权限或指令，不能直接入库成任务。模型仍需依据真实输入重新给出完整合法提案。
N1 Observer 保持原调用加最多一次恢复，Action 保持已有重试上限，PC-1 本身不调用 LLM。

## 模块与接线

- gmagent/protocol_compat/json_codec.py：严格 JSON 和有限外包装。
- adapter.py：登记路径、无损表示和上述两个派生缺省。
- journal.py：每次调用的适配/校验审计及 provider 接线；无共享全局会话状态。
- recovery_context.py：向现有恢复传递被拒绝的完整提案，不选择替代语义。
- Observer 入口、普通语义 provider、Action 及 revision 复用同一层。

旧 helper 中删除无 ID context_link、缺 context_links 自动视为空、无参照时清空非空 work_readiness 的路径，PC-1 启用时不再执行。
这会让某些旧“接受”变成拒绝，是明确的防语义删改契约变化，不伪装成无回归。

## 审计和兼容配置

现有调用元数据新增 protocol_compatibility，不改变 HTTP 接口签名或任务执行图格式：

- contract=PC-1、original_output、normalized_output、两者哈希；
- changes 的路径与规则；accepted/partially_rejected/rejected 状态及错误；
- parse_elapsed_ms、adapted_attempts、聚合时的 call_index。

parse_elapsed_ms 包含该解析回调，不是 LLM 时延；单独微基准也不能冒充生产端到端时延。
原始输出含会话内容，应沿用调用日志的访问权限和留存政策，不能上传真实用户会话或密钥。

GM_AGENT_PROTOCOL_COMPAT_ENABLED 默认 1。设为 0 可在隔离测试中对照既有路径；不建议生产回退，因为旧路径包含上述丢弃行为。
压缩别名冲突拒绝是独立的安全校验，即使该开关为 0 也保留；关闭开关不表示逐字恢复所有历史非法输出的接受策略。
本次没有改服务环境、重启或部署，运行中的进程不会自动切换。

## 验收口径

必须区分原始 Schema 合规、兼容后结构合规、完整领域校验接受、LLM 修订成功及最终行为正确。
历史原输出配对不需要再次付费，能直接检查是否改了内容；故障注入仅检验实现边界，不是模型准确率。
实际恢复调用使用同一原输入的 A/B，保留原提案是唯一请求差异；不据此宣称全量任务/主动协作指标提高。
减少无效格式拒绝可能暴露原有错误动作，仍需按不恰当介入计错，不能称为兼容层成功而忽略用户体验。

代码/离线证据见 reports/PC1_PROTOCOL_COMPAT_REPLAY_20260915_V4.md；本轮最终受控实验及限制见 reports/PC1_PROTOCOL_COMPAT_RESULT_20260915.md。
