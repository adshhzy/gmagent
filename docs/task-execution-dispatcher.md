# Task Execution Dispatcher

Task Execution Dispatcher 是 GM Agent 与 Temporal Execution Core 之间的
独立、持久化控制面服务。它使“任务识别 → AgentTask/Goal command → 任务图 →
Temporal 执行 → 状态回写”不再依赖人工调用 `/api/tasks`。

## 工作流

```mermaid
stateDiagram-v2
    [*] --> received: planning-requested
    received --> plan_ready: 拆解和远程 preview 成功
    received --> blocked: 规划被阻止（回写原因）
    plan_ready --> plan_ready: 规划事件已回写，等待授权
    plan_ready --> ready_to_submit: 自动授权且 dispatch-requested 已领取
    plan_ready --> ready_to_submit: 后续 dispatch-requested
    ready_to_submit --> queued: 幂等提交 Execution Core
    queued --> running: workflow 开始
    running --> completed
    running --> failed
    running --> cancelled
    received --> failed: 重试耗尽
```

`plan_ready` 是 LLM 调用后的持久检查点。进程在规划完成后崩溃时会从该
检查点继续发布规划事件，不会再次调用 LLM。Execution Core 提交使用稳定
的 `Idempotency-Key`：
`gm:<agentTaskId>:<sourceRevision>:<graphSha256>`。即使 Dispatcher 在网络
响应前崩溃，重试也只会得到同一个 Temporal workflow；AgentTask 来源版本
变化时会形成新派发记录，旧版本不会覆盖新状态。

Dispatcher 同时消费 `gm.goal-execution.requested`、
`gm.goal-execution.revision-requested`、`gm.goal-execution.cancel-requested` 和
`gm.goal-execution.suspend-requested`。Goal 命令按 command ID、Goal revision 和 execution
generation 去重；新建/修订会编译和提交执行图，取消/暂停优先操作既有 execution。状态通过
`/api/v1/goal-events` 回写，迟到 revision 的回执只保留审计，不覆盖当前 Goal binding。

Dispatcher 也消费 `gm.scenario.execution.requested`。该事件携带由特殊场景模块确定性
编译的 MAOS DAG；Dispatcher 只校验图契约、SHA、锁定拓扑和 SOP 快照，不调用通用
任务拆解接口。执行状态以 `gm.scenario.execution.observed` 写回主 Outbox，`queued`
状态还会为参与 Agent 生成带 `synthetic=true`、`source=execution_status` 的 IM 状态投影。
后续轮询从 Execution Core 节点结果中提取轻量 `status/content/evidenceRefs` 信封；真实
汇报以 `source=execution_result` 幂等投影到 IM，`individual_then_summary` 发布逐人结果
和最终汇总，`summary_only` 仅发布最终汇总。
原理见 [特殊场景持久化执行](scenario-persistent-execution-phase-one.md)；主干 IM 独立接入、部署和
事件契约见 [特殊场景独立接入指南](special-scenario-standalone-im-integration.md) 与
[特殊场景 API 参考](special-scenario-api-reference.md)。

## 启动

先启动 GM Agent API（默认 `3030`）和 Execution Core API（默认 `8766`），
再在 GM Agent 仓库运行：

```powershell
.\.venv\Scripts\python.exe scripts\run_task_dispatcher.py --port 3040
```

生产环境至少配置：

```dotenv
GM_AGENT_ENVIRONMENT=production
GM_AGENT_DATABASE_URL=postgresql://gmagent:<password>@postgres:5432/gmagent
GM_AGENT_API_BASE=http://gm-agent-api:3030
GM_EXECUTION_CORE_URL=http://execution-api:8766
GM_TASK_DISPATCHER_WORKERS=2
GM_TASK_DISPATCH_AUTO_SUBMIT=true
GM_TASK_DISPATCH_VALIDATE_REMOTE=true
GM_TASK_DISPATCH_WAIT_FOR_GROUP_IDLE=true
GM_TASK_DISPATCH_GROUP_IDLE_RETRY_SECONDS=3
```

Docker Compose：

```powershell
docker compose -f docker-compose.cloud.yml `
  --profile task-dispatcher up -d
```

## 运维接口

- `GET /health`：循环存活、配置和累计指标；
- `GET /api/v1/dispatches`：最近的派发记录，可用 `groupKey` 和 `status` 查询参数在数据库层筛选；
- `GET /api/v1/dispatches/{dispatch_id}`：规划、图 SHA、提交键、execution
  ID、租约、重试和错误详情；
- `GET /docs`：OpenAPI。

默认运维地址为 <http://127.0.0.1:3040/docs>。不要直接暴露到公网。
本机同时运行外部 Context Engine 时请使用其他端口（部署示例为 `3050`），不要与 Dispatcher
共用 `3040`。

GM Agent WebUI 的 `/agent-tasks` 页面通过同源 BFF `/api/task-dispatches`
读取此接口，默认由 `GM_TASK_DISPATCHER_API_BASE=http://127.0.0.1:3040`
指定地址。容器或 Kubernetes 部署应改为 Dispatcher 的服务内网地址。

## 多副本和故障语义

- PostgreSQL 使用行锁与 `SKIP LOCKED`，一个记录同一时刻只由一个 worker
  处理；
- SQLite 仅用于单机开发，通过 `BEGIN IMMEDIATE` 保证领取原子性；
- outbox 先写入 Dispatcher 状态表，再确认投递，保证 at-least-once；
- outbox ID 唯一，AgentTask 或合成 Goal-command identity 与来源 revision 构成稳定 dispatch key，重复领取不会新建记录；
- 规划、普通任务和 Goal 事件均使用稳定 event ID，GM Agent 幂等处理；
- Execution Core 保存顶层提交记录，并以确定性 workflow ID 防止重复执行；
- 临时 HTTP/Provider 错误指数退避；确定性校验错误直接进入终态并回写原因。

## 容量建议

Dispatcher worker 大部分时间等待任务拆解 LLM 或 HTTP，因此数量主要受
Provider 并发额度约束，而不是 CPU。初始可设 2–4 个，每个进程 2–4 个
worker。监控 `received/plan_ready/ready_to_submit` 最老记录的等待时间、
HTTP P95、LLM 429、重试率和 Execution Core 提交延迟后再扩容。

API、Intent Worker 和 Dispatcher 的 PostgreSQL 连接池总和不能超过数据库
连接上限。多个 Dispatcher 共享同一个 `GM_AGENT_DATABASE_URL`，不要让不同
环境共用数据库。
