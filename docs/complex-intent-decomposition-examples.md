# 复杂多意图与意图变更拆解示例

项目内提供三个可加载的群聊预设，共包含 31 条群聊消息、9 条意图轨迹和 5 张预期执行图。

| 预设 ID | 多意图与变化 | 最终执行图 |
| --- | --- | --- |
| `complex_multi_intent_release_pivot` | 发布评审、客户通知和竞品定价交错；外部灰度改内部试点；客户通知取消；定价范围替换 | `user_defined` 发布串行图；`user_guided` 定价串行图 |
| `complex_multi_intent_incident_pivot` | P0 恢复、客户说明和事故复盘交错；整版回滚改最小热修；客户口径增加风险审查；复盘延期 | `user_defined` 四节点恢复图；`user_defined` 两节点客户说明图 |
| `complex_multi_intent_migration_reframe` | 数据迁移、质量看板和培训文档交错；一次性切换改 canary；实时表改冻结快照；看板并入迁移；培训取消 | `llm_planned` 五节点迁移 DAG |

每个预设包含：

- `messages`：按时间顺序输入意图识别模块的群聊消息。
- `intent_timeline`：每条消息对应的逻辑任务轨迹、意图类型和字段变化。
- `expected_tracks`：经过创建、更新、替换、合并、取消或延期后的最终任务状态。
- `expected_decompositions`：预期规划策略、节点、依赖边、Agent 分配和自动补全节点。

## 查看预设

服务启动后可以读取完整预设：

```http
GET /api/preset-messages?presetId=complex_multi_intent_release_pivot&source=regular
```

也可以在主 WebUI 或 `/chat-simulator` 的普通预设列表中选择场景。独立群聊模拟器会同时展示群消息、
GM Agent 主动回复和当前群状态，更适合核对任务形成前后的消息顺序。使用真实 Provider 检验自然语言
识别时，应设置 `forceMock=false`：

```http
POST /api/demo
Content-Type: application/json

{
  "presetId": "complex_multi_intent_release_pivot",
  "presetSource": "regular",
  "forceMock": false
}
```

识别完成后，从状态中的目标 AgentTask 调用：

```http
POST /api/v1/groups/{group_key}/task-decompositions
Content-Type: application/json

{
  "agentTaskId": "agent_task_...",
  "persist": true,
  "validateRemote": true
}
```

检查 `validation.user_plan_fidelity`、`graph.metadata.assignments`、`nodes[].deps` 和 `edges` 是否与预设中的 `expected_decompositions` 一致。

## 运行确定性回归测试

```powershell
.\.venv\Scripts\python.exe -m pytest `
  tests\test_complex_intent_decomposition_examples.py -q
```

测试会校验所有消息和轨迹引用，并把 5 个最终任务实际编译成 MAOS 图，比较节点、边和 Agent 分配。对于 `user_defined` 和 `user_guided` 场景，测试还会验证用户计划保真状态为 `passed`；自动规划场景使用预设中的期望 PlanDraft 固定模型输出，从而只测试规划后的确定性编译和分配。

需要注意：这些回归测试验证样本契约和拆解链路，不等同于真实 LLM 的识别准确率评测。真实模型评测应运行完整群聊，再把实际 IntentResult、最终任务和执行图与预设期望逐项比较。
