# I1.3 模块边界审查

本轮只改变版本化的生命周期交互合同、事实表示和同任务历史检索；不增加 LLM 阶段。
旧模块原有代码量上限保留在 `test_v6_module_boundaries.py`，增长在 `reviewed_limits` 单独登记。
不通过压缩空行、合并语句或复制职责来规避门禁。

| 模块 | 本轮行数 | 审查后上限 | 单一职责与变化 |
|---|---:|---:|---|
| `intent_v65/answer_grounding.py` | 44 | 46（原 35） | 直接答复的证据/对象许可；I1.3 精确关联已有工作时不误判为新 Agent 请求 |
| `intent_v65/explicit_agent_service.py` | 91 | 94（原 90） | 显式一次性 Agent 服务的 Schema/校验合同；增加共享身份判据挂钩，避免追问被强迫再次 invoke |
| `lifecycle_contract/answer_scope.py` | 37 | 60 | 用类型化关联、可信执行信封与目录身份判断既有工作回答范围；不检查或修改回复文本 |
| `lifecycle_contract/facts_v13.py` | 46 | 60 | 投影可信执行状态及更新能力；不把协作覆盖、排队或未知状态当作运行 |
| `lifecycle_contract/prompt_v13.py` | 68 | 100 | 编译 I1.3 作用域内的提示词；说明授权、回执、公开回复价值与事实边界 |
| `lifecycle_contract/history_refs.py` | 33 | 40 | 精确同工作引用的历史检索键；不做自然语言相关性猜测 |
| `intent_v65/action_history_retrieval.py` | 29 | 40 | 补充被全局近期窗口挤出的同工作决策；不选择回复、不宣布 IM 已送达 |

已有 `facts.py` 92 行、`prompt.py` 72 行，仍在 I1.2 审查上限内。
`action_payload_builder.py` 81 行、`runtime/decision_projection.py` 246 行，保持原有门禁；
本轮仅透传检索结果，不把回复选择迁入存储或运行时。

## 契约边界

- 仅 `GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i13` 启用新行为；legacy/I1.2 保留旧合同。
- 回答豁免只支持 `compatible_update/status_query/result_query/failure_query`。
- 引用须全部被同一可信执行信封覆盖；已晋升工作的 task/candidate 双引用可视为同一工作。
- 点名 Agent 时还须匹配该信封原执行 Agent；新工作、跨工作、不同 Agent 不放行。
- 查询没有结果记录仍允许模型如实回答缺失；不通过规则审核回答内容的语义真假。
- 前置 Schema 允许模型选择直接回答或静默，不强迫回答、派发或二次确认。
- 校验失败拒绝原案，不删除不合法动作后执行其余动作，不补造回复。
- queued/running/unknown/completed 是可信事实表示，不替代模型的语义判断。
- 无执行器热更新、外部投递或 IM 收到的证据，不把本地记录包装为上述成功事实。

## 检验与未覆盖项

离线命令：

```powershell
python -B -X utf8 -m pytest tests/test_i13_lifecycle_contract.py tests/test_i12_lifecycle_action_contract.py tests/test_i12_lifecycle_atomicity.py tests/test_v695_collaboration_lifecycle.py tests/test_v6_module_boundaries.py -q
```

测试覆盖版本隔离、状态事实、提示词冲突消除、模型原案不变、reply/silent 均合法、
精确 Agent/工作绑定及旧版本保留拒绝行为。冻结 blob 门禁另验证逐字登记挂钩之外的旧源码。
这些测试不证明 LLM 已学会何时回复，也不证明生成内容真实，更不是外部执行验收。
调用数量仍可能因既有 Arbiter 被合法触发或结构化重试而改变，须以本轮真实对照评测记录为准。
