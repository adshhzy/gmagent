# GM Agent 云化存储与异步处理

这次服务化改造把“HTTP 请求、LLM 处理、状态写入”从一个同步调用拆成两个可独立扩缩容的服务：

```mermaid
flowchart LR
    IM["IM Connector"] -->|"POST /api/v1/im/events"| API["GM Agent API"]
    API -->|"持久化事件 + 消息版本"| PG[("PostgreSQL")]
    API -->|"202 + receiptId"| IM
    W1["Worker 副本 A"] -->|"租约领取"| PG
    W2["Worker 副本 B"] -->|"租约领取"| PG
    W1 --> LLM["LLM Provider"]
    W2 --> LLM
    W1 -->|"状态 + 幂等记录 + outbox 原子提交"| PG
    W2 -->|"状态 + 幂等记录 + outbox 原子提交"| PG
    API -->|"执行图 JSON"| S3[("S3 兼容对象存储")]
    Relay["IM Outbox Relay"] -->|"租约领取 im outbox"| PG
    Relay --> IM
    Dispatcher["Task Execution Dispatcher"] -->|"租约领取 task outbox"| PG
    Dispatcher --> API
    Dispatcher --> Execution["Temporal Execution Core"]
```

## 1. 服务职责

- API 服务只做契约校验、群初始化和消息事件持久化，正常返回 `202 Accepted`，不等待 LLM。
- Worker 从 PostgreSQL 的 durable inbox 领取任务。不同群可以并行；同一群在任意时刻只允许一个 job 处于 `processing`。
- PostgreSQL 是群状态、事件收件箱、处理租约、幂等记录和 transactional outbox 的共享真相源。
- 任务拆解得到的执行图可写入 S3、MinIO、COS、OBS 等 S3 兼容对象存储；未配置时继续写本地目录。
- Relay 与 Dispatcher 都是独立消费者，不嵌入 Intent Worker。Relay 负责 IM 主动消息；Dispatcher 负责
  AgentTask 规划/派发及 Goal request/revision/cancel/suspend，并分别通过 task/goal event API 回写。

SQLite 仍保留为开发机单实例模式，但不能用于多个 API/Worker 副本共享。

## 2. 消息事件和异步回执

创建消息：

```json
{
  "eventId": "evt-1001",
  "eventType": "message.created",
  "tenantId": "company-a",
  "platform": "teams",
  "conversation": {"id": "group-42", "name": "交付群"},
  "messageId": "msg-9001",
  "messageVersion": 1,
  "sender": {"id": "u-1", "displayName": "Alice"},
  "content": {"text": "请整理本周风险并形成处置方案"},
  "sequence": 101,
  "members": []
}
```

`POST /api/v1/im/events` 返回：

```json
{
  "schemaVersion": "1.0",
  "receiptId": "rcpt_...",
  "eventId": "evt-1001",
  "groupKey": "grp_...",
  "messageId": "msg-9001",
  "messageVersion": 1,
  "eventType": "message.created",
  "status": "queued",
  "duplicate": false,
  "result": null,
  "error": null,
  "attempts": 0,
  "acceptedAt": "2026-07-25T...",
  "updatedAt": "2026-07-25T..."
}
```

使用 `GET /api/v1/im/events/{receiptId}` 查询 `queued / processing / completed / failed / superseded`。IM Connector 使用同一 `eventId` 重投时会获得原 `receiptId`，不会重复调用 LLM。

如需旧式同步调试，可临时调用 `POST /api/v1/im/events?wait=true`。编辑事件不允许走同步模式，因为它必须经过消息版本保护。

## 3. 连续消息、编辑和撤回

### 同群连续消息

新消息先进入 durable inbox。启用 `GM_AGENT_INTENT_BATCHING_ENABLED` 时，同群连续的
`message.created` 会在 quiet window 内合并为一个语义微批；每个原始消息仍保留独立 job、
receipt、证据、IntentResult 和顺序投影，只共享一次 Provider 调用。批次最多等待
`GM_AGENT_INTENT_BATCH_MAX_WAIT_MS`，因此持续活跃的群不会被无限 debounce。

批量结果必须逐条覆盖输入，不能合并、漏掉或重排消息。每个 task event 都有批内
`event_intent_keys`，用于把多条消息中的同一任务轨迹投影到同一个 candidate/task；一条消息中的
多个不同意图也可以拥有不同 key。投影仍按 `sequence` 严格执行，所以后一句能引用前一句，
后一句的授权、否定或变更不能倒灌到前一句。

编辑、撤回、序号缺口、成员视图变化和显式禁用批处理的消息走严格串行。若 LLM 输出出现 JSON
Schema 错误、消息覆盖不完整、证据越界、未来证据倒灌或任务归属冲突，整个内存批次先回滚，
再按原顺序调用单消息 Intent Skill。网络和 Provider 服务错误不立即放大为 N 次串行调用，而是让
整批 job 退避重试。最终群状态、所有幂等响应、outbox 和 job 完成状态在同一数据库事务中提交。

### 编辑

编辑事件使用同一个 `messageId` 和递增的 `messageVersion`：

```json
{
  "eventType": "message.edited",
  "messageId": "msg-9001",
  "messageVersion": 2,
  "previousMessageVersion": 1
}
```

Worker 先将旧版本标为失效，再分析新文本。后续 Prompt 只读取 `lifecycleStatus=active` 的最新版本。

### 撤回

撤回也是不可丢失的事件，而不是直接删除：

```json
{
  "eventId": "evt-recall-1001",
  "eventType": "message.recalled",
  "messageId": "msg-9001",
  "messageVersion": 2,
  "content": {"text": ""}
}
```

它会立即把同消息的 queued/processing 旧 job 标记为 `superseded`。若撤回发生在 LLM 调用中，最终写事务会再次比较消息版本和生命周期；旧结果不能提交。已由该消息形成但尚未执行的候选任务/AgentTask 会失效或取消，运行中和已完成任务不会被静默回滚，而是产生重新校验 outbox。

## 4. Worker 租约和故障恢复

- Worker 使用数据库租约领取 job，并定期 heartbeat。
- Worker 崩溃后，超过 `GM_AGENT_JOB_LEASE_SECONDS` 的任务会自动回到 queued。
- 普通失败按指数退避重试，超过 `GM_AGENT_JOB_MAX_ATTEMPTS` 后进入 failed。
- PostgreSQL 使用 `FOR UPDATE SKIP LOCKED` 和 group advisory lock，使多个 worker 可以安全竞争。
- 每次处理前重新加载群快照；最终状态、幂等响应和 outbox 在同一个事务中提交。

## 5. 启动方式

安装新增依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

单进程开发模式（SQLite + 内嵌 worker）：

```powershell
$env:GM_AGENT_ASYNC_PROCESSING_ENABLED="true"
$env:GM_AGENT_EMBEDDED_WORKERS="4"
.\.venv\Scripts\python.exe -m uvicorn server:app --host 127.0.0.1 --port 3030
```

生产式双进程模式：

```powershell
$env:SQL_SERVER="db-host:5432"
$env:SQL_PASSWD="password"
$env:SQL_SSLMODE="require"
$env:GM_AGENT_EMBEDDED_WORKERS="0"
.\.venv\Scripts\python.exe -m uvicorn server:app --host 0.0.0.0 --port 3030
```

另一个进程：

```powershell
$env:SQL_SERVER="db-host:5432"
$env:SQL_PASSWD="password"
$env:SQL_SSLMODE="require"
.\.venv\Scripts\python.exe scripts\run_async_worker.py --workers 4
```

本地验证完整的 PostgreSQL + MinIO + API + Worker 拓扑：

```powershell
docker compose -f docker-compose.cloud.yml up --build
```

再按需启动可靠出站与任务执行控制面：

```powershell
docker compose -f docker-compose.cloud.yml --profile im-relay up -d --build
docker compose -f docker-compose.cloud.yml --profile task-dispatcher up -d --build
```

可访问：

- 主 WebUI：`http://127.0.0.1:3030/`
- 独立群聊模拟器：`http://127.0.0.1:3030/chat-simulator`
- 多群并发模拟器：`http://127.0.0.1:3030/multi-group`
- MinIO 控制台：`http://127.0.0.1:9001/`

群聊模拟器是 Outbox 的只读观察者。它按当前 `groupKey` 查询 IM Outbox，不会 ack 或抢占 Relay
的投递租约，因此可与生产式 Relay 同时运行。

## 6. 关键配置

| 环境变量 | 默认值 | 说明 |
| --- | ---: | --- |
| `GM_AGENT_ENVIRONMENT` | `development` | 生产必须设为 `production`；禁止任何 Mock 执行或 Mock 降级 |
| `SQL_SERVER` / `SQL_PASSWD` | — | 必配；用户固定 `cellmem`，库固定 `gmagent` |
| `GM_AGENT_DB_POOL_MIN_SIZE` | `1` | 每进程最小连接数 |
| `GM_AGENT_DB_POOL_MAX_SIZE` | `10` | 每进程最大连接数 |
| `GM_AGENT_ASYNC_PROCESSING_ENABLED` | `true` | 是否启用异步事件入口 |
| `GM_AGENT_EMBEDDED_WORKERS` | `4` | API 进程内 worker 数；生产建议 `0` |
| `GM_AGENT_WORKER_COUNT` | `4` | 独立 worker 进程的并发消费者数 |
| `GM_AGENT_DEBOUNCE_MS` | `1000` | 非撤回事件的短暂缓冲时间 |
| `GM_AGENT_INTENT_BATCHING_ENABLED` | `true` | 同群新消息是否启用语义微批 |
| `GM_AGENT_INTENT_BATCH_MAX_MESSAGES` | `8` | 单次 LLM 调用最多包含的消息数 |
| `GM_AGENT_INTENT_BATCH_QUIET_WINDOW_MS` | `1000` | 最后一条新消息后继续等待的安静窗口 |
| `GM_AGENT_INTENT_BATCH_MAX_WAIT_MS` | `3000` | 从首条排队消息起允许等待的硬上限 |
| `GM_BATCH_INTENT_RETRY_LIMIT` | `1` | 批量结构修复次数，耗尽后按校验结果回退严格串行 |
| `GM_AGENT_TIMEZONE` | `Asia/Shanghai` | 相对日期、星期和截止时间解释使用的业务时区 |
| `GM_AGENT_JOB_LEASE_SECONDS` | `45` | job 租约时长 |
| `GM_AGENT_JOB_MAX_ATTEMPTS` | `3` | 最大处理次数 |
| `GM_AGENT_MOCK_LLM` | `0` | 仅开发/测试可用；生产设为 `1` 时进程拒绝启动 |
| `GM_AGENT_FALLBACK_TO_MOCK` | `1` | 仅开发/测试生效；生产环境固定关闭 |
| `GM_TASK_GRAPH_S3_BUCKET` | 空 | 执行图对象存储 bucket |
| `GM_TASK_GRAPH_S3_ENDPOINT` | 空 | S3 兼容 endpoint；AWS S3 留空 |

`GET /healthz` 会返回当前存储后端和 job 数量；`GET /api/v1/service/info` 返回微批开关、
最大条数、quiet window 和串行回退模式。每条异步 receipt 还会返回 `batchId`、
`analysisMode`、`batchSize`、`batchIndex`、`fallbackReason`，Web 多群模拟器会直接展示。
`GET /api/v1/groups/{group_key}/processing-overview` 返回一个群的 queued/processing/completed/failed/
superseded 数量；`GET /api/v1/integration/overview` 同时返回 outbox 与异步处理积压。

当 `GM_AGENT_ENVIRONMENT=production` 时：

- `forceMock=true` 请求返回 `403 production_mock_disabled`；
- `GM_AGENT_MOCK_LLM=1` 会使 API/Worker 拒绝启动；
- Provider 凭证缺失不会静默进入 Mock；
- Provider 调用失败不会执行启发式 Mock，即使
  `GM_AGENT_FALLBACK_TO_MOCK=1`。

## 7. 上云建议

- API 按 HTTP QPS/HPA 扩容，Worker 按 `queued` 数量和最老消息等待时间扩容，不建议只按 CPU。
- PostgreSQL 使用托管高可用实例；总连接上限至少覆盖 `副本数 × GM_AGENT_DB_POOL_MAX_SIZE` 并保留运维余量。
- LLM 并发仍受各 provider 配额控制。Worker 数量应小于供应商并发额度，并为任务图拆解和在线意图识别分别设置预算/限流。
- API Gateway 必须校验 tenant 身份和请求大小；数据库、S3 和 LLM 密钥只放 Secret Manager。
- 对 `failed`、租约反复过期、最老 queued 延迟、LLM P95、token 成本和 outbox backlog 建立告警。
