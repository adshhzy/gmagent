# GM Agent 任务拆解模块

任务拆解模块消费已经形成且允许交给 Agent 的详细任务，输出与
`temporal_execution_core/schemas/task_graph.schema.json` 对齐的 MAOS Task Graph JSON。

## 1. 调用接口

```http
POST /api/v1/groups/{group_key}/task-decompositions
Content-Type: application/json
```

从群状态中的 AgentTask 生成：

```json
{
  "agentTaskId": "agent_task_123",
  "model": "deepseek:deepseek-v4-pro",
  "persist": true,
  "validateRemote": true,
  "forceMock": false
}
```

也可以直接传入详细任务：

```json
{
  "task": {
    "title": "生成发布评审包",
    "objective": "形成可直接评审的发布材料",
    "deliverable": "发布评审包",
    "execution_steps": ["整理发布清单", "审查风险", "整合交付"],
    "acceptance_criteria": ["覆盖关键发布项", "风险有缓解措施"]
  },
  "sourceTaskId": "task_123",
  "persist": true
}
```

如果用户已经拆解任务并指定 Agent，意图识别会把计划写入 AgentTask 的
`user_execution_plan`。也可以直接通过 API 传入相同结构：

```json
{
  "task": {
    "title": "生成发布评审包",
    "deliverable": "发布评审包",
    "user_execution_plan": {
      "origin": "user",
      "mode": "user_defined",
      "preserve_topology": true,
      "subtasks": [
        {
          "id": "research",
          "label": "收集发布证据",
          "objective": "收集并核验发布证据",
          "deliverable": "证据集",
          "assigned_agent": "agent-research",
          "deps": [],
          "acceptance_criteria": ["来源可追溯"],
          "required_capabilities": ["research"]
        },
        {
          "id": "risk_review",
          "label": "审查发布风险",
          "objective": "识别并评估发布风险",
          "deliverable": "风险清单",
          "assigned_agent": "agent-risk",
          "deps": ["research"],
          "acceptance_criteria": ["包含风险等级和缓解措施"],
          "required_capabilities": ["risk_review"]
        }
      ]
    }
  },
  "persist": true,
  "validateRemote": true
}
```

响应中的 `graph` 是可以直接放入 execution core 请求
`{"graphs": [graph]}` 的裸任务图。`graph_path` 是原子持久化后的绝对路径，
`graph_sha256` 用于内容幂等和审计。

`forceMock=true` 仅供开发/测试。`GM_AGENT_ENVIRONMENT=production` 时接口返回
HTTP 403，不允许在真实任务链路中伪装成 Provider 结果。

## 2. Agent 执行画像

只有 `actorType=agent`、未被禁用且配置了执行 backend 的群成员可以参与分配：

```json
{
  "id": "agent-research",
  "displayName": "ResearchAgent",
  "actorType": "agent",
  "roles": ["research_specialist"],
  "metadata": {
    "capabilities": [
      {
        "id": "research",
        "name": "调研与证据收集",
        "description": "检索、核验和汇总可追溯证据",
        "tags": ["research", "evidence"],
        "level": 0.95
      }
    ],
    "execution": {
      "backend": "hermes",
      "agent_key": "research",
      "agent_name": "ResearchAgent",
      "context_policy": "provided_context_only",
      "runtime_profile": "hermes_oneshot",
      "execution_mode": "hermes_oneshot",
      "artifact_transfer_mode": "inline",
      "timeout_seconds": 1800,
      "max_concurrency": 1
    }
  }
}
```

旧的字符串 `capabilities` 仍然兼容。生产配置建议使用稳定能力 ID，规划模型只能从群能力目录中选择，不能创造新 Agent 或 backend。

## 3. 规划与分配规则

系统有三种规划策略：

- `llm_planned`：用户没有提供执行图，由 LLM 生成最小子任务拓扑，再确定性分配 Agent。
- `user_defined`：用户已经提供完整节点、依赖和每个节点的 Agent。经消息证据和权限验证后的绑定为硬约束，系统不调用规划 LLM，只校验并编译。
- `user_guided`：用户提供固定拓扑，但允许系统分配部分或全部 Agent。系统保留所有节点和边；能力缺失或组合无法由单个 Agent 覆盖时，调用受约束规划补全，再确定性分配 Agent。

每个子任务的 Agent 绑定带有来源和策略：

- `assignment_source=explicit_user`、`assignment_policy=hard`：用户在证据消息中明确指定，不允许静默换人；能力不匹配返回 HTTP 409。
- `assignment_source=inferred_model`、`assignment_policy=preferred`：模型建议，仅作为软偏好；能力不匹配时自动重新分配。
- `assignment_source=unassigned`、`assignment_policy=auto`：由任务规划器和确定性分配器选择。

意图模型不能自行声明硬绑定；后端会根据当前消息中的 Agent 名称、分配语义和作者权限重新判定。`preserve_topology` 必须为 `true`，否则拒绝生成图。

- `single_agent` 计划必须恰好包含一个节点。
- LLM 生成的 `multi_agent_dag` 至少包含两个节点、至少使用两个不同 Agent，并且只有一个最终交付节点。
- 用户定义的多节点 DAG 原样保留，可以包含多个终端节点，也不会为了满足分配策略而强制换 Agent。
- 图节点不超过八个，节点 ID 必须稳定、唯一且只含 ASCII 字母、数字、下划线或连字符。
- 外部任务依赖保留在图级 `input.dependencies`；节点 `deps` 只能引用图内节点。
- 用户明确且授权指定的 Agent 是简单任务的硬约束，也是复杂任务最终交付节点的协调者。
- Agent 必须覆盖节点全部必需能力；能力或 execution 路由缺失时返回 HTTP 409，不生成降级 simulator 图。
- `ready_to_plan` 表示任务规格和授权足够、尚待生成执行图；只有执行图生成并完成全部合法分配后，任务才具备派发条件。
- LLM 只输出内部 PlanDraft。Agent 路由、图字段、并发、prompt、边和 ID 全部由确定性代码生成。

## 4. 保真校验与观察执行图

响应中的下列字段用于判断用户计划是否被准确保留：

```json
{
  "planning_strategy": "user_defined",
  "plan_origin": "user",
  "planner_meta": {
    "provider": "deterministic",
    "llm_called": false
  },
  "validation": {
    "local_contract": "passed",
    "remote_preview": "passed",
    "user_plan_fidelity": {
      "status": "passed",
      "checks": {
        "nodes_preserved": true,
        "edges_preserved": true,
        "specified_agents_preserved": true
      },
      "auto_filled_agent_nodes": []
    }
  }
}
```

`user_plan_fidelity.status=passed` 同时证明：节点顺序和 ID 未改变、依赖边未改变、所有用户指定的 Agent 未改变。`user_guided` 模式下，`auto_filled_agent_nodes` 会列出系统补全 Agent 的节点。

生成的图内也保存了同一组审计字段：

- `graph.metadata.planning_strategy`
- `graph.metadata.plan_origin`
- `graph.metadata.assignments`
- `graph.metadata.user_plan_fidelity`
- `graph.nodes[].metadata.gmagent_member_id`
- `graph.nodes[].deps` 和顶层 `graph.edges`

只做安全校验和预览时，配置 `GM_EXECUTION_CORE_URL` 并传入 `validateRemote=true`。此时调用 execution core `/api/preview`，不会启动任务。不要为了观察图而调用 `/api/tasks`，因为该接口会进入实际执行流程。

## 5. 校验与持久化

生成结果依次执行：

1. Pydantic 计划结构和 DAG 无环校验。
2. 群 Agent、能力、授权和 execution 路由校验。
3. vendored MAOS JSON Schema 校验。
4. `deps/edges/start/default_join` 语义一致性校验。
5. 配置 `GM_EXECUTION_CORE_URL` 时调用 `{baseUrl}/api/preview`。
6. 使用临时文件、`fsync` 和 `os.replace` 原子发布。

默认文件位置：

```text
data/task_graphs/{group_key}/{agent_task_id}/plan-v{version}-{sha256-prefix}.json
```

同一图内容会得到相同路径和 SHA-256，不会覆盖不同版本的计划。

## 6. 与 outbox 和 Dispatcher 的集成

`gm.agent-task.planning-requested` payload 已包含：

- `group.groupKey`
- `group.members`
- `agentTask`

Dispatcher 使用 payload 中的 `agentTask.id` 调用本模块 API。只有图文件成功写入，并且需要时通过远程
preview 后，才回写：

```http
POST /api/v1/groups/{group_key}/agent-tasks/{agent_task_id}/plan-events
```

planned 回执携带 plan/graph ID、SHA、URI、验证报告和 `dispatchReady`；blocked 回执携带稳定错误原因。
Core 把 AgentTask 推进为 `ready_to_dispatch`、`awaiting_dispatch_authorization` 或
`planning_blocked`。只有随后产生的 `gm.agent-task.dispatch-requested` 才授权 Dispatcher 调用 Execution
Core `/api/tasks`。

本模块本身只负责规划和 JSON 输出，不直接调用 execution core
`/api/tasks`。仓库内置的独立
[Task Execution Dispatcher](task-execution-dispatcher.md) 负责消费上述
outbox、调用本模块、保存 `plan_ready` 检查点并幂等提交 Temporal，从而分别
保证“计划生成幂等”和“workflow 提交幂等”。

## 7. 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `GM_TASK_GRAPH_DIR` | `data/task_graphs` | 执行图输出根目录 |
| `GM_TASK_GRAPH_MAX_CONCURRENCY` | `4` | 单图最大并发节点数 |
| `GM_TASK_GRAPH_S3_BUCKET` | 空 | 配置后将图发布到 S3/MinIO/COS/OBS 兼容对象存储 |
| `GM_TASK_GRAPH_S3_PREFIX` | `task-graphs` | 对象键前缀 |
| `GM_STRUCTURED_SKILL_RETRIES` | `1` | 通用结构化技能解析重试次数 |
| `GM_EXECUTION_CORE_URL` | 空 | execution core 地址；配置后可远程 preview |
| `GM_EXECUTION_CORE_PREVIEW_TIMEOUT_SECONDS` | `10` | preview 超时 |

复杂多意图、意图变更和任务合并/取消场景见
[`complex-intent-decomposition-examples.md`](complex-intent-decomposition-examples.md)。
