# I14r6：给可解析的工具协议错误提供反馈

开发候选，尚未真实测评，不切默认、不重启服务。
父提交31f05be2；安全标签safety/pre-lifecycle-i14r6-20260918。
分支codex/v696-lifecycle-i14r6-20260918，工作区gmagent-v696-narrow-20260915。

## 唯一运行时改变

工具数量/名称/空参数错误不再被当作普通网络瞬态错误原样重发。
provider_response_protocol仅补充结构元数据：预期工具、期望数量、实际数量、匹配名称数量。
新provider_protocol_retry模块据此构造有界dynamic user反馈；不携带原始返回名称或参数，不补字段，不合并或删除动作。
shared structured_llm保持原重试次数和backoff，仍要求模型重新输出完整决策并经原校验。
首个正常请求的Prompt、Schema、payload不变；不开思考、不增加常态调用阶段。
明确的retry_structured_output=false同时禁用这些工具协议重决策。
空体、null、HTML/无效JSON、网络异常仍原样重试；refusal仍不重试。
旧错误名和usage统计保留，新增attempt.retry_strategy=provider_protocol_feedback；共享provider调用者均受此协议修复影响。

## 验证与旧测试合同差异

旧bad_tool测试要求重发相同payload，现在改为保留system/schema而追加错误反馈；空响应原样重试测试不变。
新增多工具不可本地拼接、固定预算耗尽、禁用结构重试、返回名称/参数不转发、空参数恢复测试。
旧原始日志、黄金合同、报告不修改；不把最终成功当成首次协议正确。

冻结后完整真实官方deepseek-v4-flash，thinking disabled、temperature=0、连接复用，固定33会话/109消息全部完成。
预算最多420POST/2.9M tokens，逐例串行，模型负向不提前停止；网络/额度/源变动/未知请求停止并说明，不重放未知调用。
不连接真实IM/数据库/Agent/Dispatcher。每轮消费真实前轮合成状态。
使用新eval_i14_r6_20260918输出目录，比较I14r5、r4、r3、Sep12校准和Aug28最佳同例交集。
双轨输出：原严格黄金 + A1交互时机/内容/操作审阅；A1旧标注不能直接套新事件，须重新核对fingerprint与实际状态。
工具反馈能否修复确认后查询是首要观测，但所有普通协作、单任务、运行补充及批次全部复核。
派发无ACK、未来通知/不重跑保证、字段提取仍是独立欠账，本轮不混入额外Prompt调整。

冻结前完整离线回归：2945 passed、95 skipped、7 subtests passed，87.49秒。
A1旧库存105例的重评分结果逐字段不变，新增版本选择参数未改变旧审阅口径。
