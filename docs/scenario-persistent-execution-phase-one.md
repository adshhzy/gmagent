# 特殊场景持久化执行：第一阶段

本阶段把特殊场景的固定 SOP 接到现有 MAOS Task Dispatcher 和持久化 Execution Core，
不修改意图识别模块，也不引入第二套持久化执行引擎。

面向主干 IM 集成请优先阅读
[特殊场景模块独立接入主干 IM 指南](special-scenario-standalone-im-integration.md) 和
[特殊场景 API 与事件契约](special-scenario-api-reference.md)。本文保留第一阶段执行适配的设计原理与边界。

## 已实现链路

```mermaid
flowchart LR
    Human["人类发起晨会"] --> Scenario["ScenarioService 绑定参与者并冻结 SOP"]
    Scenario --> Adapter["确定性 SOP → MAOS DAG 适配器"]
    Adapter --> Outbox["主集成 Outbox: gm.scenario.execution.requested"]
    Outbox --> Dispatcher["Task Dispatcher 校验预编译图"]
    Dispatcher --> Core["Execution Core / 持久化工作流"]
    Core --> Status["queued / running / terminal 状态"]
    Status --> Memory["gm.scenario.execution.observed"]
    Status --> IM["每个参与 Agent 的合成状态提示"]
```

ScenarioService 仍负责业务策略、SOP 版本、参与者快照和审计；Dispatcher/Execution
Core 负责真正的执行持久化、幂等提交、恢复和状态轮询。

## 执行图形态

对于 `N` 个合资格 Agent，适配器产生：

- `N` 个并行 `agent_task` 汇报节点，每个节点固定绑定一个 Agent；
- `1` 个协调 Agent 的 `synthesize` 节点，依赖全部汇报节点；
- `plan_origin=sop`、`planning_strategy=sop_compiled`、`topology_policy=locked`；
- Scenario Run、SOP 版本/SHA、参与者到节点的固定映射；
- 执行图 SHA，用于 Dispatcher 和 Execution Core 的幂等提交。

Dispatcher 不会为该事件调用 `/task-decompositions`，而是验证图契约、图 SHA、SOP
快照和拓扑后直接提交。提交幂等键继续使用现有格式：

```text
gm:<scenario-subject>:<scenario-revision>:<graph-sha256>
```

## IM 状态投影

Execution Core 接受任务并返回 `queued` 后，Dispatcher 为每个参与 Agent 生成一条
`gm.collaboration.requested`：

```text
CoordinatorAgent：收到，正在汇总 A 项目在指定时间段内的工作进展。
```

这类消息带有以下机器可识别字段，不伪装为 Agent 自主发言：

```json
{
  "synthetic": true,
  "source": "execution_status",
  "executionStatus": "queued",
  "sourceExecutionId": "...",
  "sourceScenarioRunId": "...",
  "sourceNodeId": "..."
}
```

状态事件和 IM 提示都通过稳定语义键幂等写入主 Outbox；Dispatcher 在网络响应前后
崩溃并重试时，不会重复生成提示。

### Agent 完成后的自然语言汇报

汇报节点不再要求 Agent 填写完整的机械化 `StandupReport`。执行图使用轻量内部信封：

```json
{
  "status": "reported",
  "content": "昨天完成登录异常修复并提交回归环境，目前正在补充并发测试……",
  "evidenceRefs": ["task://login-fix-123"],
  "signals": {
    "blockers": [],
    "risks": [],
    "decisionsNeeded": []
  }
}
```

群内只展示 `content`，不展示 JSON 外壳。`reportMinChars` 和 `reportMaxChars` 控制正常
汇报正文长度，默认分别为 60 和 300；`no_activity` 和 `failed` 可使用更短说明，正文
仍受硬上限约束。若旧版执行仍返回完整 `StandupReport`，投影器会兼容转换为自然语言。

Dispatcher 每次轮询 Execution Core 详情时读取 `state.results` / `result.results`：

- `individual_then_summary`：每个完成的参与 Agent 立即发布自己的 `content`，全部完成后再发布协调 Agent 汇总；
- `summary_only`：只发布协调 Agent 的最终汇总；
- `approvalMode=before_publish`：不提前发布任何真实结果，等待后续审批链路；
- 每个节点输出以 `scenarioRunId + executionId + nodeId` 幂等投影，不会因轮询重复刷屏。

真实 Agent 内容标记为 `synthetic=false`、`agentGenerated=true`、
`source=execution_result`；只有“收到，正在执行”和失败状态说明属于系统合成消息。

## 运行方式

Scenario 服务和 Task Dispatcher 必须连接同一个主集成数据库；Scenario 自身业务状态
仍保存在 `GM_SCENARIO_DB_PATH`：

```powershell
.\.venv\Scripts\python.exe scripts\run_scenario_service.py --port 3050
.\.venv\Scripts\python.exe scripts\run_task_dispatcher.py --port 3040
```

SQLite 开发环境通过 `GM_AGENT_DB_PATH` 共享主 Outbox；生产环境通过
`GM_AGENT_DATABASE_URL` 使用同一个 PostgreSQL。创建 Scenario Run 后，响应新增：

- `executionDispatchOutboxId`：进入普通 Dispatcher 的主 Outbox ID；
- `executionPlan`：实际提交的 MAOS DAG 和 SHA。

现有 Run 可通过 `POST /api/v1/scenario-runs/{run_id}/dispatch` 幂等补发。

## 本阶段边界

- 意图识别代码和通用任务拆解代码没有改动；特殊标识到 ScenarioService 的自动入口留给合并阶段。
- `scenario_outbox` 的原有逐人命令继续保留，保障前两阶段 API 兼容，但不再承担持久化图执行职责。
- 当前用轻量自然语言信封承载 `reported/no_activity/failed`。Agent 自身能返回的业务失败可以继续汇总；执行后端进程级失败是否能 `all-settled`，仍取决于 Execution Core 现有节点失败语义，本阶段没有改写引擎解释器。
- 节点结果和最终汇总已经可以投影到群聊；后续阶段再把结果自动归并回 `ScenarioRun.participants`，并把 `before_publish` 审批结果接到同一投影器。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_scenario_execution_integration.py tests/test_task_dispatcher.py
```
