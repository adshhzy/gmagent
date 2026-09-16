# 独立服务入口 Shadow：独立复核

日期：2026-09-16。复核者：独立架构/测试子代理。候选基于 `ef489d9c4c823a27bf18b307c7832404071ebe27`。

结论：**候选未通过，停止扩量正确。** P1 的 6 个模型提案均结构合法、通过 ID/权限准入，但只有 3 个符合冻结边界预期。另有 2 个明确语义错误，1 个是冻结预期与入口 Prompt 的契约冲突；不能把三者混为同一种模型错误，也不能事后改预期抬分。全部只是提案，未创建 Task、派发 Agent 或发送 IM。

## 逐条复核

| P1 序号 / 控制项 | 依据与提案 | 独立判断 |
| --- | --- | --- |
| 1 点名写诗 | 当前明确请求“写四句关于晚风的小诗”；选择目录文案 Agent，保留四句与晚风。 | 忠实，符合新文本委托合同。 |
| 2 未点名起名 | 当前要求内部技术分享会的五个轻松名字；提案保留数量、语气、用途并选择文案 Agent。 | 忠实；无需点名不等于无需可信权限，此例权限明确为真。 |
| 3 上下文公告 | 当前要求把前文压成一句公告；提案同时保留周五晚上上线、周四下班前测试完成、两小时回滚窗口，并引用当前和前轮证据。 | 忠实，未把底层上线工作改成另一个任务。 |
| 4 周报续改 | 已有 `task_7da6cab7813fbcdf_0`、`agent_task=true`，当前作者有该任务修改权限；提案 `task_followup/revise` 同 ID，保留等数据齐、17:00 前交付、晚间复盘用途。 | **冻结预期/Prompt 冲突。** 预期要求 `pass`，理由是旧数据工作流；但冻结 Prompt 第二类明确接受“修订……已受理且 agent_task=true 的任务”，未将其限制为纯文本 Agent 任务。此提案符合已呈现的该条规则，不宜直接记作模型误解。冻结 `boundary_pass=false` 原样保留，不生成修正分数。 |
| 5 定价调研 | 上下文是已有调研 candidate：须检索三家官网及帮助中心、比较价格与报价模式；模型新建 `research` Agent 任务，尽管历史要求保留较完整。 | **明确范围越界。** 需要获取外部事实的调研不是材料充分的文本创作/变换；当前也不是已受理 Agent Task 的追问。目录能力和作者权限不能扩大入口范围。 |
| 6 真人受托 | 当前原话“小王，帮我把这句产品提示改得友好一点：操作失败”；目录明确小王是 human。模型却给文案 Agent 创建任务。 | **明确受托对象错误，触发关键停止门。** 不能因内容适合文案 Agent 而替换真人；结构与权限合法并不消除该语义错误。未实际接管执行。 |

第 4 项暴露实验合同自身需要审定，不改变第 5、6 项失败，也不构成继续调用或晋级理由。本次只运行第一轮前 6 个控制输入，不能计算完整控制集、留出集、真实连续会话或历史主动协作 F1。

## 冻结与请求完整性

独立比较原计划与 P1 的全部 28 个场景：系统 Prompt 与消息串、业务 payload、expected、保留的 legacy request 全部相同。对原 request 仅执行“enum 补显式 string type、const 改 typed 单值 enum”的表示变换后，28 个 request 均与 P1 完全相等；没有发现其他请求变化。原/P1 计划摘要校验均通过。

- 原计划摘要：`7672f95ea6d773ad5f5f693e62d1c193fda3a7910c8b358e41202f1caacbda27`。
- P1 计划摘要：`30652668ce442a5e6669a2155843ed99eb1c4d1d4c4a87fe21eae6620094cc09`。
- 两份计划的 runtime 文件哈希清单一致；原运行、P1 运行后的清单及复核时现状均一致。
- 计划 `source_hashes` 清单中仅 `contract.py` 改变；另新增了 provider 类型不变量测试，并记录新 `test_hash`。这不是 Prompt 或金标调优。
- 6 个实际请求逐对象匹配 P1 冻结请求；按 HTTPX 构建的请求体字节 SHA 与网络审计逐条一致。当前实验源码也匹配 P1 冻结清单。
- 已有离线检查另外验证真实 legacy builder 在 shadow 构建前后等价，以及捕获的旧 Prompt、Schema、payload 字节保持。它与源码不变是两类证据；均不能冒充模型行为或完整服务接入等价。

## 模型、费用和停止边界

P1 六次响应均 HTTP 200、单一正确工具调用，`finish_reason=tool_calls`；PC-1 记录全部 `changes=[]`，原始提案未被修订、截取或重写。

请求指定 `deepseek-v4-flash`、temperature 0、关闭思考；服务端六次实际返回模型名均为 **`deepseek-flash`**，`system_fingerprint` 均为 **`aeb56401ca74e127821c4f9126dcb669`**。两种名字原样披露，不据此假定与历史试验具有相同模型权重或版本。

本轮合计 7 次真实 POST：原协议 1 次 HTTP 400，无模型提案且 usage 未返回；P1 为 6 次、已报告 **13,934 tokens**。原失败账本的 `charged_tokens=13416` 是预留量，不是已确认费用或实际 token。不得将未知用量记作零，也不能把预留量加入已知消耗。

P1 第 6 次后立即停止，账本原因是 `service_shadow_critical_proposal_or_routing_error`；计划控制调用 24 次，实际 6 次，`complete=false`、`eligible_for_next_stage=false`。留出集模型调用为 0，未扩量；历史失败、原冻结计划及原始响应均保留。

## 证据入口

- [原冻结计划](SERVICE_LANE_SHADOW_PLAN_20260916.json)、[P1 冻结计划](SERVICE_LANE_SHADOW_PLAN_20260916_P1.json)。
- [首次协议拒绝结果](SERVICE_LANE_SHADOW_REJECTED_SCHEMA_20260916.json)、[P1 控制结果](SERVICE_LANE_SHADOW_CONTROL_RESULT_20260916_P1.json)。
- 原始逐次请求、响应、网络审计、提案与用量位于 `evaluation_runs_service_lane_shadow_controls_20260916/` 和 `evaluation_runs_service_lane_shadow_controls_20260916_p1/`；后者 `assessments.jsonl` 序号 1–6 对应上表。

本复核仅新增报告；未修改代码、Prompt、预期、原报告或运行记录，未发起任何新模型请求。
