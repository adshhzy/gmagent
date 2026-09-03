# GM Agent 全系统部署手册

本文说明如何在一台新的机器或一组服务器上部署以下完整链路：

```text
真实 IM
  -> GM Agent API
  -> 异步意图识别 Worker
  -> AgentTask / 任务拆解
  -> MAOS 执行图
  -> Temporal Execution Core
  -> 真实 Agent Provider（例如 Codex）
  -> 执行结果回写 GM Agent
  -> Outbox Relay
  -> IM 主动回复
```

本文以当前两个仓库的实际实现为准：

- GM Agent：<https://github.com/adshhzy/gmagent.git>
- Temporal Execution Core：<https://github.com/adshhzy/maos.git>

建议使用 Python 3.12。GM Agent 声明支持 Python 3.11 及以上，当前开发和回归环境使用 Python 3.12。

> 重要：不要把开发模式的 SQLite、Mock LLM、内嵌 Worker、内嵌 Temporal 当作生产高可用方案。文档分别给出“单机验证部署”和“生产式部署”。

## 1. 当前系统边界

### 1.1 已包含的服务

| 服务 | 所属项目 | 作用 |
| --- | --- | --- |
| GM Agent API / WebUI | `gmagent` | 接收 IM 事件、查询群状态、任务确认、任务拆解、Web 演示 |
| GM Intent Worker | `gmagent` | 从 durable inbox 领取群消息，调用 V6 Planner，校验 ActionPlan 并投影群状态 |
| Task Execution Dispatcher | `gmagent` | 领取 AgentTask 规划/派发与 Goal 执行命令，持久化任务图，幂等提交 Execution Core 并回传状态 |
| GM Outbox Relay | `gmagent` | 将主动回复等 outbox 事件可靠投递到 IM Adapter |
| PostgreSQL | 基础设施 | 生产环境的群状态、消息收件箱、租约、幂等记录和 outbox |
| S3/MinIO | 基础设施 | 持久化 GM Agent 生成的任务图 JSON |
| Sandbox API | `temporal_execution_core` | 预览、提交、查询和持久化执行图 |
| Execution Worker | `temporal_execution_core` | 运行 Temporal workflow/activity，调用真实 Agent Provider |
| Execution WebUI | `temporal_execution_core` | 展示任务图、节点状态、Agent 调用和产物 |
| Temporal Server | 基础设施或内嵌开发服务 | 持久化 workflow 历史、计时器、重试和 signal |
| Agent Service | `temporal_execution_core` | Multica/Hermes 等外部 Agent 的统一服务门面；Codex 不依赖它 |
| Codex CLI | 执行主机 | `backend=codex` 节点的真实 Agent Runtime |

### 1.2 已内置独立 Task Execution Dispatcher

`scripts/run_task_dispatcher.py` 提供独立可执行服务，默认监听 `3040`。它负责：

1. 只领取 AgentTask planning/dispatch 和 Goal execution request/revision/cancel/suspend 事件；
2. 调用任务拆解 API，并把 LLM 结果保存为 `plan_ready` 持久检查点；
3. 通过幂等规划事件把图引用和 SHA-256 回写 AgentTask；
4. 在授权后使用稳定 `Idempotency-Key` 自动调用 Execution Core `/api/tasks`；
5. 轮询 `queued/running/completed/failed/cancelled`，AgentTask 回写 `/api/v1/task-events`，Goal 命令回写 `/api/v1/goal-events`；
6. 使用数据库租约、指数退避和终态记录支持多副本与崩溃恢复。

```mermaid
flowchart LR
    O["task outbox"] --> A["Task Execution Dispatcher"]
    O --> G["Goal command"]
    A --> D["GM task-decompositions API"]
    D --> C[("plan_ready checkpoint")]
    C --> P["GM plan-events"]
    P --> A
    A --> E["Execution Core /api/tasks + Idempotency-Key"]
    E --> T["Temporal Workflow"]
    A --> Q["轮询 Execution Core 状态"]
    Q --> R["GM /api/v1/task-events"]
    G --> A
    Q --> GR["GM /api/v1/goal-events"]
```

Dispatcher 进程与 API/Intent Worker 共享 PostgreSQL，但不嵌入 Intent
Worker。多个 Dispatcher 副本依靠 `FOR UPDATE SKIP LOCKED` 和唯一键安全
争抢；同一执行图的提交键为
`gm:<agentTaskId>:<sourceRevision>:<graphSha256>`。手工 HTTP
步骤仍可用于诊断，但完整链路已能从任务确认自动推进到 Temporal。

## 2. 推荐部署拓扑

```mermaid
flowchart LR
    IM["IM Platform"] --> GW["API Gateway / IM Adapter"]
    GW --> API["GM Agent API :3030"]
    API --> PG[("PostgreSQL")]
    W1["Intent Worker 1"] --> PG
    W2["Intent Worker 2"] --> PG
    W1 --> LLM["LLM Providers"]
    W2 --> LLM
    API --> S3[("S3 / MinIO")]
    TR["IM Outbox Relay"] --> PG
    TR --> GW

    TA["Task Execution Dispatcher :3040"] --> PG
    TA --> API
    TA --> EXAPI["Execution API :8766"]
    EXAPI --> TEMP["Temporal :7233"]
    EXW["Execution Worker + Codex CLI"] --> TEMP
    EXW --> CODEX["OpenAI / Codex"]
    EXW --> DISK[("Execution Persistent Disk")]
    EXUI["Execution WebUI :8765"] --> EXAPI
    TA -->|"task-events"| API
```

推荐的首个生产版本：

- GM Agent API、Intent Worker、IM Relay 可以独立扩容；
- GM Agent 使用 PostgreSQL 和 S3 兼容对象存储；
- Temporal 使用独立服务或托管集群；
- Execution API、Execution Worker、Codex CLI 和执行数据目录先部署在同一台执行主机；
- Task Execution Dispatcher 独立部署，可按积压和 LLM 并发额度扩容；
- 所有内部接口只开放在私网。

### 2.1 为什么执行核心暂不建议多主机横向扩容

Temporal workflow 历史可以放到外部 Temporal 集群，但当前执行核心还使用本地文件保存：

- `execution_store.sqlite3`；
- Provider task store；
- invocation registry；
- Codex/Claude 调用日志；
- Agent 产物文件。

这些文件默认位于 `MAOS_DATA_DIR`。SQLite 不应通过普通网络共享文件系统被多个主机并发写入。因此当前生产首版应：

- 使用单台带持久盘的执行主机；
- 或在完成 Execution Store/Artifact Store 外部化改造后再扩展多个执行主机。

同一主机可以将 API、WebUI 和 Worker 拆成多个进程，但必须使用相同的 `MAOS_DATA_DIR`。

## 3. 端口与网络

| 端口 | 服务 | 是否建议公网开放 |
| ---: | --- | --- |
| `3030` | GM Agent API / WebUI | 仅经 API Gateway 或反向代理开放 |
| `3040` | Task Execution Dispatcher 运维 API | 否；仅运维私网访问 |
| `3050` | 可选 Context Engine 本地示例端口 | 否；实际可使用任意未占用私网端口 |
| `5432` | PostgreSQL | 否 |
| `9000` | MinIO S3 API | 否 |
| `9001` | MinIO 控制台 | 否；仅运维网络 |
| `8765` | Execution WebUI | 否；仅运维网络 |
| `8766` | Execution Sandbox API | 否；仅 GM/Dispatcher 私网访问 |
| `8767` | Simulator | 生产不启动 |
| `7233` | Temporal Server | 否 |
| `8233` | Temporal UI | 否；仅运维网络 |
| `8091` | Agent Service | Codex 不需要；Multica/Hermes 使用时仅私网开放 |

出站网络至少需要允许：

- 所选 LLM Provider 的 HTTPS endpoint；
- Codex CLI 访问 OpenAI 服务；
- 对象存储 endpoint；
- IM Adapter Webhook；
- 代码仓库和依赖源（仅部署/升级阶段）。

所有机器应开启时间同步。消息顺序、租约、重试、幂等和审计时间都依赖正确时钟。

## 4. 机器与软件要求

### 4.1 通用要求

- 64 位 Windows 11/Windows Server，或主流 64 位 Linux；
- Git；
- Python 3.12；
- Python venv；
- Docker Engine + Docker Compose Plugin（部署 PostgreSQL/MinIO/GM 容器时）；
- Node.js/npm（通过 npm 安装 Codex CLI 时）；
- 至少 4 核 CPU、8 GB 内存用于开发验证；
- 生产建议从 8 核 CPU、16 GB 内存开始，执行主机根据同时运行的 Agent 数量扩容；
- 可持久化磁盘。

### 4.2 建议目录

Windows：

```text
C:\maos\gmagent
C:\maos\temporal_execution_core
C:\maos-data\gmagent
C:\maos-data\execution
```

Linux：

```text
/opt/maos/gmagent
/opt/maos/temporal_execution_core
/var/lib/maos/gmagent
/var/lib/maos/execution
```

下面的 Windows 示例使用：

```powershell
$GmRoot = "C:\maos\gmagent"
$ExecutionRoot = "C:\maos\temporal_execution_core"
$ExecutionData = "C:\maos-data\execution"
```

## 5. 获取代码并安装 Python 依赖

### 5.1 Windows PowerShell

```powershell
New-Item -ItemType Directory -Force C:\maos | Out-Null
Set-Location C:\maos

git clone https://github.com/adshhzy/gmagent.git
git clone https://github.com/adshhzy/maos.git temporal_execution_core

Set-Location C:\maos\gmagent
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

Set-Location C:\maos\temporal_execution_core
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 5.2 Linux

```bash
sudo mkdir -p /opt/maos /var/lib/maos/execution
sudo chown -R "$USER":"$USER" /opt/maos /var/lib/maos
cd /opt/maos

git clone https://github.com/adshhzy/gmagent.git
git clone https://github.com/adshhzy/maos.git temporal_execution_core

cd /opt/maos/gmagent
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt

cd /opt/maos/temporal_execution_core
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

部署完成后应固定到经过测试的 Git commit 或 release tag，不要让不同服务使用不一致的代码版本。

## 6. 配置 GM Agent

复制模板：

```powershell
Set-Location C:\maos\gmagent
Copy-Item .env.example .env
```

不要提交 `.env`。生产密钥应来自 Secret Manager、Kubernetes Secret、云厂商密钥服务或操作系统安全凭证存储。

### 6.1 最小生产配置示例

```dotenv
# 必须是 production；生产禁止 Mock 和 Provider 失败后的 Mock 降级
GM_AGENT_ENVIRONMENT=production
GM_AGENT_MOCK_LLM=0
GM_AGENT_FALLBACK_TO_MOCK=0

# 选择一个真实 Provider
GM_AGENT_MODEL=deepseek:deepseek-v4-flash
GM_AGENT_INTENT_PIPELINE_VERSION=7
GM_AGENT_V6_TRANSPORT_RETRY_LIMIT=2
GM_AGENT_TIMEZONE=Asia/Shanghai
DEEPSEEK_API_KEY=<secret>
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_TIMEOUT_SECONDS=90
DEEPSEEK_STRUCTURED_OUTPUT_RETRIES=1
DEEPSEEK_TEMPERATURE=0

# 也可配置 OpenAI、百炼或 ModelArts
OPENAI_API_KEY=
DASHSCOPE_API_KEY=
MODELARTS_API_KEY=
VOLCENGINE_ARK_API_KEY=
VOLCENGINE_ARK_BASE_URL=https://ark.cn-beijing.volces.com/api/v3
VOLCENGINE_ARK_MODELS=deepseek-v4-flash-ga-260731
VOLCENGINE_ARK_SEND_THINKING_DISABLED=true
VOLCENGINE_ARK_TEMPERATURE=0

# PostgreSQL 是生产真相源
GM_AGENT_DATABASE_URL=postgresql://gmagent:<password>@postgres-host:5432/gmagent
GM_AGENT_AUTO_CREATE_SCHEMA=true
GM_AGENT_DB_POOL_MIN_SIZE=1
GM_AGENT_DB_POOL_MAX_SIZE=10
GM_AGENT_DB_CONNECT_TIMEOUT_SECONDS=10

# API 不内嵌 Worker
GM_AGENT_ASYNC_PROCESSING_ENABLED=true
GM_AGENT_EMBEDDED_WORKERS=0

# 独立 Worker 参数
GM_AGENT_WORKER_COUNT=4
GM_AGENT_WORKER_POLL_MS=100
GM_AGENT_DEBOUNCE_MS=1000
GM_AGENT_INTENT_BATCHING_ENABLED=true
GM_AGENT_INTENT_BATCH_MAX_MESSAGES=8
GM_AGENT_INTENT_BATCH_QUIET_WINDOW_MS=1000
GM_AGENT_INTENT_BATCH_MAX_WAIT_MS=3000
GM_BATCH_INTENT_RETRY_LIMIT=1
GM_AGENT_JOB_LEASE_SECONDS=45
GM_AGENT_JOB_MAX_ATTEMPTS=3

# 可选外部上下文引擎；本机示例使用 3050，避免与 Dispatcher 的 3040 冲突
GM_CONTEXT_ENGINE_URL=http://context-engine.internal:3050

# 任务形成策略
# manual=仅记录；assisted=建议后确认；auto_authorized=有权成员的低风险可运行任务可主动执行
# privileged/destructive、冲突、信息不足和低置信度任务仍会回退到确认/澄清
GM_AGENT_TASK_FORMATION_POLICY=assisted

# 任务图
GM_TASK_GRAPH_DIR=data/task_graphs
GM_TASK_GRAPH_S3_BUCKET=gmagent-artifacts
GM_TASK_GRAPH_S3_PREFIX=task-graphs
GM_TASK_GRAPH_S3_ENDPOINT=https://<s3-compatible-endpoint>
GM_TASK_GRAPH_S3_REGION=<region>
AWS_ACCESS_KEY_ID=<secret>
AWS_SECRET_ACCESS_KEY=<secret>

# Execution Core 同时用于 preview 和 Dispatcher 的幂等提交/状态轮询；
# Docker Desktop 可使用 host.docker.internal
GM_EXECUTION_CORE_URL=http://execution-api.internal:8766
GM_EXECUTION_CORE_PREVIEW_TIMEOUT_SECONDS=15

# 独立 Task Execution Dispatcher
GM_AGENT_API_BASE=http://gm-agent-api.internal:3030
# API/WebUI 读取派发表的服务内网地址
GM_TASK_DISPATCHER_API_BASE=http://task-dispatcher.internal:3040
GM_TASK_DISPATCHER_WORKERS=2
GM_TASK_DISPATCH_AUTO_SUBMIT=true
GM_TASK_DISPATCH_VALIDATE_REMOTE=true
GM_TASK_EXECUTION_POLL_SECONDS=3

# IM 出站 Relay
GM_OUTBOX_RELAY_CHANNEL=im
GM_IM_RELAY_WEBHOOK_URL=https://im-adapter.internal/v1/gm/outbound
GM_IM_RELAY_BEARER_TOKEN=<secret>
GM_IM_RELAY_TIMEOUT_SECONDS=15
GM_OUTBOX_LEASE_SECONDS=30
GM_OUTBOX_BATCH_SIZE=10
GM_OUTBOX_RELAY_CONCURRENCY=8
GM_OUTBOX_MAX_ATTEMPTS=5
```

`GM_AGENT_INTENT_PIPELINE_VERSION=7` 使用 V7.3 Native Semantic Observer → native reducer preview →
Action Arbiter → typed affordance scope/finite validation → immutable ActionPlan → ActionOutcome 主线。Native Observer
已同时输出工作身份、生命周期和命名事实通道，不再调用独立 Contract Compiler。V6.14 可用 `6.5`
就地回退，V4/V5 位于 `gmagent/legacy/intent_v5/`。只有事故回滚时才临时切换，修改后必须同时重启 API
与所有 Intent Worker，不能让同一集群副本使用不同版本。完整边界见
[意图理解 V7 架构](intent-understanding-v7-architecture.md)。

V7.3 统一观察对批内失败消息只允许严格串行 JSON/Schema 有界重试，且不执行语义修复或回退旧字段；动作被有限协议拒绝时，同一 Action Arbiter 最多进行一次
受 scoped schema 限制的重试；重试不能修改 TaskDelta，也不能重新暴露上游已禁止的动作。批量评测和生产观测必须同时查看逻辑 `llm_calls` 与物理
`provider_requests`；后者才是供应商计费、限流和真实调用放大的依据。

### 6.2 Provider 配置原则

- 至少为 `GM_AGENT_MODEL` 对应的 Provider 配置有效密钥；
- 生产环境不会在密钥缺失或 Provider 失败时自动使用 Mock；
- API 和 Intent Worker 必须使用一致的 Provider 配置；
- 为 Intent Worker 和任务拆解调用分别设置供应商并发、token 和费用预算；
- 不要将密钥写入镜像、Git 或日志。

### 6.3 PostgreSQL Schema

当前实现可以在首次启动时自动创建表：

```dotenv
GM_AGENT_AUTO_CREATE_SCHEMA=true
```

当前项目没有独立的版本化数据库迁移工具。生产升级前必须：

1. 备份数据库；
2. 在预发布数据库验证新版本；
3. 确认 schema 兼容；
4. 再滚动升级 API 和 Worker。

## 7. 配置 Temporal Execution Core

复制模板，然后补充当前部署需要的变量：

```powershell
Set-Location C:\maos\temporal_execution_core
Copy-Item .env.example .env
```

建议的 Codex 执行主机配置：

```dotenv
# 所有执行核心进程必须指向同一持久化目录
MAOS_DATA_DIR=C:\maos-data\execution
MAOS_EXECUTION_DB_FILE=C:\maos-data\execution\execution_store.sqlite3
A2A_PROVIDER_TASK_DB_FILE=C:\maos-data\execution\a2a_provider_tasks.sqlite3
A2A_INVOCATION_REGISTRY_FILE=C:\maos-data\execution\a2a_invocations.json

# 内部服务地址
SANDBOX_API_BASE=http://127.0.0.1:8766
SIMULATOR_API_BASE=http://127.0.0.1:8767
AGENT_SERVICE_API_BASE=http://127.0.0.1:8091

# Codex Provider
CODEX_CLI_BIN=codex
CODEX_CLI_WORKDIR=C:\maos\temporal_execution_core
CODEX_CLI_TIMEOUT_SECONDS=1800
CODEX_CLI_SANDBOX=read-only
CODEX_CLI_APPROVAL_POLICY=never
CODEX_PROVIDER_WARMUP_ENABLED=true
CODEX_PROVIDER_WARMUP_WAIT=false
CODEX_PROVIDER_WARMUP_TIMEOUT_SECONDS=240
CODEX_PROVIDER_POOL_MODE=exec-warmup

# 禁止 Windows 注册表环境变量意外覆盖服务配置
MAOS_DISABLE_WINDOWS_ENV_FALLBACK=true
```

Linux 路径示例：

```dotenv
MAOS_DATA_DIR=/var/lib/maos/execution
MAOS_EXECUTION_DB_FILE=/var/lib/maos/execution/execution_store.sqlite3
A2A_PROVIDER_TASK_DB_FILE=/var/lib/maos/execution/a2a_provider_tasks.sqlite3
A2A_INVOCATION_REGISTRY_FILE=/var/lib/maos/execution/a2a_invocations.json
CODEX_CLI_WORKDIR=/opt/maos/temporal_execution_core
```

### 7.1 Codex 安全默认值

生产建议保留：

```dotenv
CODEX_CLI_APPROVAL_POLICY=never
CODEX_CLI_SANDBOX=read-only
```

如果某类 Agent 确实需要写工作区，应通过独立 Agent 画像和隔离工作目录授予最小权限，不要把所有 Codex 节点全局改成 `danger-full-access`。

### 7.2 数据目录权限

运行 Execution Worker 的服务账号至少需要：

- 读取 `temporal_execution_core` 仓库；
- 读写 `MAOS_DATA_DIR`；
- 读取 Codex CLI 认证存储，或读取注入的 Codex access token；
- 访问 Temporal Server；
- 访问 OpenAI endpoint。

Execution API 和 WebUI 如果与 Worker 分进程运行，也应使用相同的 `MAOS_DATA_DIR`。

## 8. 安装并认证 Codex CLI

Codex Provider 通过非交互命令 `codex exec --json` 执行真实 Agent。

安装方式之一：

```powershell
npm install -g @openai/codex
codex --version
```

认证：

```powershell
codex login
codex login status
```

`codex login` 默认打开浏览器完成 ChatGPT OAuth；`codex login status` 在存在有效凭证时返回退出码 0。无人值守环境可在组织支持的情况下使用 `CODEX_ACCESS_TOKEN`，避免把个人浏览器会话复制到服务器。

验证非交互调用：

```powershell
Set-Location C:\maos\temporal_execution_core
codex exec --json --sandbox read-only "Reply with exactly: codex-deploy-ok"
```

当前 Execution Core 会额外显式传入：

```text
-a never
--sandbox read-only
--json
--output-last-message <file>
```

官方参考：

- [Codex CLI developer commands](https://learn.chatgpt.com/docs/developer-commands)
- [Codex access token](https://learn.chatgpt.com/docs/enterprise/access-tokens#use-an-access-token-with-codex-cli)

## 9. 单机验证部署

该模式适合开发、演示和端到端验收，不适合多副本生产。

### 9.1 启动 Execution Core all-in-one

```powershell
Set-Location C:\maos\temporal_execution_core
New-Item -ItemType Directory -Force C:\maos-data\execution | Out-Null

.\.venv\Scripts\python.exe sandbox_service.py `
  --temporal-db-file C:\maos-data\execution\temporal.db
```

all-in-one 模式启动：

- 合并 Web/API：`http://127.0.0.1:8765`
- Simulator：`http://127.0.0.1:8767`
- Temporal：`127.0.0.1:7233`
- Temporal UI：`http://127.0.0.1:8233`
- Temporal Worker。

单机 all-in-one 时，GM Agent 应配置：

```dotenv
GM_EXECUTION_CORE_URL=http://127.0.0.1:8765
```

不要在同一个 all-in-one 实例旁边再启动第二个 Worker。需要独立的 `8766` API 时应使用第 10 节的 split-process 模式。

### 9.2 启动 GM Agent 单进程开发模式

`.env` 中设置：

```dotenv
GM_AGENT_ENVIRONMENT=development
GM_AGENT_DATABASE_URL=
GM_AGENT_DB_PATH=data/gmagent.db
GM_AGENT_ASYNC_PROCESSING_ENABLED=true
GM_AGENT_EMBEDDED_WORKERS=4
GM_AGENT_MOCK_LLM=0
GM_EXECUTION_CORE_URL=http://127.0.0.1:8765
```

启动：

```powershell
Set-Location C:\maos\gmagent
.\.venv\Scripts\python.exe -m uvicorn server:app --host 127.0.0.1 --port 3030
```

访问：

- GM WebUI：<http://127.0.0.1:3030/>
- 独立群聊模拟器：<http://127.0.0.1:3030/chat-simulator>
- Agent 任务中心：<http://127.0.0.1:3030/agent-tasks>
- 多群模拟器：<http://127.0.0.1:3030/multi-group>
- Execution WebUI：<http://127.0.0.1:8765/>
- Temporal UI：<http://127.0.0.1:8233/>

## 10. 生产式 split-process 部署

### 10.1 启动 Temporal 与 Execution Worker

#### 连接已有 Temporal 集群

```powershell
Set-Location C:\maos\temporal_execution_core
.\.venv\Scripts\python.exe worker_service.py `
  --temporal-address temporal.internal:7233 `
  --temporal-namespace default
```

#### 单执行主机使用内嵌持久化 Temporal

```powershell
.\.venv\Scripts\python.exe worker_service.py `
  --temporal-db-file C:\maos-data\execution\temporal.db
```

内嵌 Temporal 适合单机持久化部署，不提供生产级高可用。需要 HA 时必须使用外部 Temporal 集群。

### 10.2 启动独立 Sandbox API

```powershell
Set-Location C:\maos\temporal_execution_core
.\.venv\Scripts\python.exe sandbox_api_service.py `
  --host 0.0.0.0 `
  --port 8766 `
  --temporal-address 127.0.0.1:7233 `
  --temporal-namespace default
```

如果 Temporal 在远端，替换 `--temporal-address`。

OpenAPI：

```text
http://execution-host:8766/docs
```

### 10.3 启动 Execution WebUI

```powershell
.\.venv\Scripts\python.exe web_ui_service.py `
  --host 0.0.0.0 `
  --port 8765 `
  --sandbox-api-base http://127.0.0.1:8766 `
  --auth-username <ops-user> `
  --auth-password <strong-password>
```

也可以通过环境变量设置：

```dotenv
MAOS_WEB_AUTH_USERNAME=<ops-user>
MAOS_WEB_AUTH_PASSWORD=<strong-password>
```

WebUI 的 Basic Auth 不会保护独立 Sandbox API。`8766` 仍必须由防火墙、私网、API Gateway 或 mTLS 保护。

### 10.4 Agent Service（可选）

只有图中使用 `backend=multica` 或 `backend=hermes` 时才需要：

```powershell
.\.venv\Scripts\python.exe -m uvicorn services.agent_service.main:app `
  --host 0.0.0.0 `
  --port 8091
```

Codex、Claude 等本地 Provider 由 Execution Worker 直接调用，不依赖 `8091`。

### 10.5 启动 GM Agent 基础设施

仓库自带的 `docker-compose.cloud.yml` 可启动 PostgreSQL、MinIO、GM API
和 Intent Worker。Execution Core 可访问后，再启用 Dispatcher profile：

```powershell
Set-Location C:\maos\gmagent
docker compose -f docker-compose.cloud.yml up -d --build
docker compose -f docker-compose.cloud.yml `
  --profile task-dispatcher up -d --build
docker compose -f docker-compose.cloud.yml ps
```

启用 IM Relay：

```powershell
docker compose -f docker-compose.cloud.yml --profile im-relay up -d --build
```

Compose 文件里的 PostgreSQL 和 MinIO 默认密码仅供本地验证。正式部署前必须修改，或改用托管 PostgreSQL/S3。

如果 GM Agent 容器需要访问宿主机的 Execution API：

```dotenv
GM_EXECUTION_CORE_URL=http://host.docker.internal:8766
```

该名称通常适用于 Docker Desktop。Linux Docker 应使用内网 DNS、宿主机实际私网地址，或在 Compose 中显式配置 host gateway。

### 10.6 不使用 Docker 启动 GM Agent

API：

```powershell
Set-Location C:\maos\gmagent
.\.venv\Scripts\python.exe -m uvicorn server:app `
  --host 0.0.0.0 `
  --port 3030
```

独立 Task Execution Dispatcher：

```powershell
.\.venv\Scripts\python.exe scripts\run_task_dispatcher.py --port 3040
```

检查 `http://127.0.0.1:3040/health`，并在
`http://127.0.0.1:3040/api/v1/dispatches` 观察规划、提交和状态轮询记录。

Intent Worker：

```powershell
.\.venv\Scripts\python.exe scripts\run_async_worker.py --workers 4
```

IM Relay：

```powershell
.\.venv\Scripts\python.exe scripts\run_outbox_relay.py
```

生产 API 进程必须设置：

```dotenv
GM_AGENT_EMBEDDED_WORKERS=0
```

否则 API 副本会额外启动内嵌 Worker，导致实际 Worker 数量超出预期。

## 11. 启动顺序和停止顺序

推荐启动顺序：

1. PostgreSQL；
2. S3/MinIO；
3. Temporal Server；
4. Execution Worker；
5. Execution Sandbox API；
6. Execution WebUI；
7. Agent Service（需要时）；
8. GM Agent API；
9. GM Intent Worker；
10. Task Execution Dispatcher；
11. GM IM Outbox Relay；
12. API Gateway / IM Adapter。

推荐停止顺序：

1. 停止接收新的 IM 请求或让入口进入维护模式；
2. 停止 Task Execution Dispatcher 和 IM Relay 领取新任务；
3. 等待正在处理的 Intent job 和 Agent workflow 收敛；
4. 停止 Intent Worker；
5. 停止 GM API；
6. 停止 Execution Worker/API/UI；
7. 最后停止 Temporal、PostgreSQL 和对象存储。

所有进程都应由 systemd、Windows Service、容器编排平台或进程管理器监管，不建议依赖交互式终端长期运行。

## 12. 部署后健康检查

### 12.1 GM Agent

```powershell
Invoke-RestMethod http://127.0.0.1:3030/healthz
Invoke-RestMethod http://127.0.0.1:3030/api/v1/service/info
Invoke-RestMethod http://127.0.0.1:3030/api/v1/integration/overview
```

检查：

- `status=ok`；
- `storage` 是 PostgreSQL，而不是生产中的 SQLite；
- `runtimePolicy.environment=production`；
- `localWorkerCount=0`；
- 独立 Worker 已运行；
- pending/failed job 和 outbox 没有异常积压。

### 12.2 Execution Core

```powershell
Invoke-RestMethod http://127.0.0.1:8766/api/health
Invoke-RestMethod http://127.0.0.1:8766/api/provider-status
Invoke-RestMethod http://127.0.0.1:8766/api/tasks
```

检查：

- API 能连接 Temporal；
- Codex Provider 状态不是缺少 CLI 或未认证；
- Execution Store 文件位于预期持久盘；
- 重启 API 后历史 workflow 仍可查询。

### 12.3 Codex

```powershell
codex --version
codex login status
codex exec --json --sandbox read-only "Reply with exactly: codex-health-ok"
```

第一次真实调用可能包含 Provider warm-up。应把 warm-up、WebSocket 回退、首次模型加载等时延与正常调用时延分开监控。

### 12.4 基础设施

```powershell
docker compose -f docker-compose.cloud.yml ps
docker compose -f docker-compose.cloud.yml logs --tail 100 api worker
```

同时检查：

- PostgreSQL 连接数；
- 最老 queued 消息等待时间；
- Worker job lease 过期次数；
- outbox backlog；
- Temporal workflow failed/timeout；
- LLM P50/P95/P99；
- token 数量、cache 命中率和费用。

## 13. 执行图 Preview 验证

在 Execution API 上先做不执行的 Preview：

```powershell
$graph = @{
  id = "deploy-preview-001"
  name = "Deployment Preview"
  graph_type = "dag"
  input = @{}
  nodes = @(
    @{
      id = "inspect"
      type = "agent"
      operation = "agent_task"
      deps = @()
      agent = @{
        backend = "codex"
        agent_key = "codex-inspector"
        agent_name = "CodexInspector"
      }
      prompt = "Read-only deployment smoke check."
    }
  )
}

$body = @{ graphs = @($graph) } | ConvertTo-Json -Depth 10
Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8766/api/preview `
  -ContentType "application/json; charset=utf-8" `
  -Body ([Text.Encoding]::UTF8.GetBytes($body))
```

`/api/preview` 只校验，不启动 workflow。只有明确准备执行时才调用 `/api/tasks`。

## 14. 端到端验收流程

本节的 HTTP 步骤用于逐段诊断接口链。正常部署时由 Task Execution
Dispatcher 自动完成任务拆解、提交和状态回传；验收时还应同时观察
`http://127.0.0.1:3040/api/v1/dispatches`。

### 14.1 创建带 Codex Agent 的测试群

```powershell
$groupBody = @{
  tenantId = "deploy-test"
  platform = "generic-im"
  groupId = "deploy-e2e-group"
  displayName = "部署端到端验收群"
  members = @(
    @{
      id = "owner-1"
      displayName = "验收负责人"
      actorType = "human"
      roles = @("owner")
    },
    @{
      id = "codex-inspector"
      displayName = "CodexInspector"
      actorType = "agent"
      roles = @("inspector")
      metadata = @{
        capabilities = @(
          @{
            id = "runtime_diagnostics"
            name = "运行诊断"
            level = 0.95
          }
        )
        execution = @{
          backend = "codex"
          agent_key = "codex-inspector"
          agent_name = "CodexInspector"
          runtime_profile = "codex_exec"
          execution_mode = "codex_exec"
          context_policy = "provided_context_only"
          artifact_transfer_mode = "inline"
          timeout_seconds = 900
          result_text_limit = 10000
          max_concurrency = 1
        }
      }
    }
  )
}

$group = Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:3030/api/v1/groups `
  -ContentType "application/json; charset=utf-8" `
  -Body ([Text.Encoding]::UTF8.GetBytes(
    ($groupBody | ConvertTo-Json -Depth 12)
  ))

$groupKey = $group.group.groupKey
$groupKey
```

### 14.2 发送真实意图识别消息

```powershell
$eventBody = @{
  eventId = "evt-deploy-e2e-001"
  eventType = "message.created"
  tenantId = "deploy-test"
  platform = "generic-im"
  conversation = @{
    id = "deploy-e2e-group"
    name = "部署端到端验收群"
  }
  messageId = "msg-deploy-e2e-001"
  messageVersion = 1
  sequence = 1
  sender = @{
    id = "owner-1"
    displayName = "验收负责人"
    actorType = "human"
    roles = @("owner")
  }
  content = @{
    text = "请创建一个正式任务，让群里的 Agent 只读检查执行核心健康状态，并形成验收结论。"
  }
  members = $groupBody.members
}

$receipt = Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:3030/api/v1/im/events `
  -ContentType "application/json; charset=utf-8" `
  -Body ([Text.Encoding]::UTF8.GetBytes(
    ($eventBody | ConvertTo-Json -Depth 12)
  ))

$receiptId = $receipt.receiptId
```

轮询：

```powershell
do {
  Start-Sleep -Seconds 2
  $receiptState = Invoke-RestMethod `
    "http://127.0.0.1:3030/api/v1/im/events/$receiptId"
  $receiptState.status
} while ($receiptState.status -in @("queued", "processing"))
```

预期：

- `status=completed`；
- LLM 调用次数增加；
- 群状态出现 candidate、task 或 AgentTask；
- 生产环境不出现 Mock Provider。

### 14.3 确认 AgentTask

```powershell
$state = Invoke-RestMethod `
  "http://127.0.0.1:3030/api/v1/groups/$groupKey/state"

$agentTask = @($state.agentTasks) | Select-Object -Last 1
$agentTaskId = $agentTask.id
$agentTask.status
```

如果状态要求人工确认：

```powershell
$confirmBody = @{
  actor = "owner-1"
  reason = "部署端到端验收"
} | ConvertTo-Json

Invoke-RestMethod `
  -Method Post `
  -Uri "http://127.0.0.1:3030/api/v1/groups/$groupKey/agent-tasks/$agentTaskId/confirm" `
  -ContentType "application/json; charset=utf-8" `
  -Body ([Text.Encoding]::UTF8.GetBytes($confirmBody))
```

### 14.4 生成并远程校验执行图

```powershell
$decomposeBody = @{
  agentTaskId = $agentTaskId
  persist = $true
  validateRemote = $true
  forceMock = $false
} | ConvertTo-Json

$plan = Invoke-RestMethod `
  -Method Post `
  -Uri "http://127.0.0.1:3030/api/v1/groups/$groupKey/task-decompositions" `
  -ContentType "application/json; charset=utf-8" `
  -Body ([Text.Encoding]::UTF8.GetBytes($decomposeBody))

$plan.validation
$plan.graph_path
$plan.graph_sha256
```

必须检查：

- `validation.local_contract=passed`；
- `validation.remote_preview=passed`；
- 所有节点都有合法的 `agent.backend`；
- Agent 分配来自群成员；
- DAG 无环；
- `graph_sha256` 已保存。

### 14.5 提交真实 Temporal 执行

```powershell
$submitBody = @{
  graphs = @($plan.graph)
} | ConvertTo-Json -Depth 30

$submission = Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8766/api/tasks `
  -ContentType "application/json; charset=utf-8" `
  -Body ([Text.Encoding]::UTF8.GetBytes($submitBody))

$executionId = @($submission.task_ids)[0]
$executionId
```

轮询：

```powershell
do {
  Start-Sleep -Seconds 5
  $execution = Invoke-RestMethod `
    "http://127.0.0.1:8766/api/tasks/$executionId"

  $nodeSummary = @($execution.state.nodes) |
    ForEach-Object { "$($_.id):$($_.status)" }

  "$($execution.status) | $($nodeSummary -join ', ')"
} while ($execution.status -in @("queued", "pending", "running", "active"))
```

只有 workflow 和所有必需节点都进入一致终态，才能判定执行完成。

### 14.6 将执行结果回写 GM Agent

```powershell
$taskEvent = @{
  schemaVersion = "1.0"
  eventId = "task-event-$executionId-completed"
  tenantId = "deploy-test"
  platform = "temporal-execution-core"
  groupKey = $groupKey
  agentTaskId = $agentTaskId
  executionId = $executionId
  status = $execution.status
  progress = if ($execution.status -eq "completed") { 1.0 } else { $null }
  result = @{
    graphId = $plan.graph.id
    graphSha256 = $plan.graph_sha256
    nodes = @($execution.state.nodes | ForEach-Object {
      @{
        id = $_.id
        status = $_.status
        agent = $_.agent_name
        artifactCount = $_.artifact_count
        durationSeconds = $_.duration_seconds
      }
    })
  }
  error = $execution.error
  actor = "temporal-execution-core"
  metadata = @{
    source = "deployment-e2e"
  }
} | ConvertTo-Json -Depth 12

Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:3030/api/v1/task-events `
  -ContentType "application/json; charset=utf-8" `
  -Body ([Text.Encoding]::UTF8.GetBytes($taskEvent))
```

再次查询群状态，AgentTask 应显示相同的 `executionId` 和最终状态。

同一 `eventId` 重复发送时，GM Agent 应返回 `duplicate=true`，且不能重复推进状态或产生新的 outbox。

## 15. IM Adapter 对接

真实 IM 入站使用：

```http
POST /api/v1/im/events
```

关键要求：

- `eventId` 在 IM 平台重试期间保持不变；
- `messageId` 使用平台稳定消息 ID；
- 编辑消息递增 `messageVersion` 并提供 `previousMessageVersion`；
- 撤回使用 `eventType=message.recalled`；
- 每次事件带完整、最新的群成员快照，或通过群成员 API提前同步；
- JSON 使用 UTF-8；
- 网关将真实 tenant/platform/group 身份映射到请求，不信任客户端自行声明。

出站 Relay 向 `GM_IM_RELAY_WEBHOOK_URL` 投递稳定信封，并设置：

```text
Idempotency-Key: <outbox-id>
X-GM-Outbox-ID: <outbox-id>
X-GM-Event-Type: <event-type>
```

IM Adapter 必须持久化 outbox ID 去重。该链路是 at-least-once，不能假设网络层 exactly-once。

详细协议见 [outbox-relay.md](outbox-relay.md)。

## 16. 安全加固

生产部署至少完成：

- `GM_AGENT_ENVIRONMENT=production`；
- 禁止 `GM_AGENT_MOCK_LLM=1`；
- 所有 Provider 密钥进入 Secret Manager；
- 3030 只经认证网关开放；
- 7233、8766、5432、9000、8091 仅私网开放；
- Execution WebUI 使用 Basic Auth，并放在运维网络；
- Sandbox API 和 Agent callback 当前没有完整的公网鉴权/签名边界，不得直接暴露公网；
- IM Relay 使用 bearer token 或 mTLS；
- Task Execution Dispatcher 校验 group、AgentTask、graph SHA、workflow 和 provider task 的关联；
- 回调包含稳定 event ID、时间戳并做防重放；
- Codex 默认 `read-only + never approval`；
- Agent 写权限使用独立工作目录和最小授权；
- 限制请求体大小、消息长度、附件类型和下载地址；
- 日志中脱敏 API key、Authorization、Cookie 和用户隐私数据；
- 数据库和对象存储启用加密、备份和访问审计。

## 17. 容量规划

### 17.1 GM Intent Worker

初始 Worker 数可按以下方式估算：

```text
需要的 LLM 并发 ≈ 峰值每秒待分析批次 × LLM P95 秒数
```

例如峰值为每秒 2 个群批次，LLM P95 为 8 秒，理论并发约 16。实际 Worker 数还必须小于 Provider 并发额度，并预留任务拆解调用额度。

不应只按 CPU 扩容。重点指标：

- queued job 数；
- 最老 queued 延迟；
- 每群等待时间；
- LLM P95；
- Provider 429/5xx；
- token 和费用。

### 17.2 PostgreSQL 连接

连接上限至少覆盖：

```text
(API 副本 + Worker 进程 + Relay + Dispatcher) × GM_AGENT_DB_POOL_MAX_SIZE
```

还要为运维、迁移和监控保留余量。

### 17.3 Execution Worker

真实 Codex 调用主要受以下因素限制：

- Codex/OpenAI 账号并发和速率额度；
- 单节点平均执行时间；
- 每个图的 `max_concurrent_nodes`；
- 主机 CPU/内存；
- 工作区、外部工具和网络吞吐；
- `CODEX_CLI_TIMEOUT_SECONDS`。

生产初期先限制每图和每 Agent 的并发，记录一周的真实时延分布后再扩容。

## 18. 备份、恢复与升级

### 18.1 GM Agent

必须备份：

- PostgreSQL；
- S3/MinIO bucket；
- 生产环境配置和 Secret 引用；
- 部署版本/镜像 digest。

恢复验证至少包括：

- 群状态；
- durable inbox；
- receipt 幂等；
- outbox pending/delivering/failed；
- 任务图对象；
- 历史任务执行回执。

### 18.2 Execution Core

单执行主机必须备份：

- 外部 Temporal 集群，或内嵌 `temporal.db`；
- 整个 `MAOS_DATA_DIR`；
- Execution Store；
- Provider task store；
- invocation registry；
- Agent 产物和日志；
- 执行核心代码版本。

备份 SQLite 前应使用数据库一致性备份方式，或在维护窗口停止写入。不要在数据库仍被写入时简单复制文件并假设可恢复。

### 18.3 升级步骤

1. 在预发布环境部署新版本；
2. 跑完整测试；
3. 跑 Preview 契约校验；
4. 跑一个只读真实 Codex E2E；
5. 备份 PostgreSQL、对象存储和 Execution 数据目录；
6. 停止领取新的 task/IM outbox；
7. 等待在途任务收敛；
8. 升级 Worker，再升级 API/UI；
9. 检查历史 workflow 和群状态可恢复；
10. 恢复 Relay/Dispatcher 消费。

回滚时必须同时考虑代码和 schema 兼容，不能只回滚容器镜像。

## 19. 常见故障

### 19.1 GM Agent 意外使用 Mock

检查：

```dotenv
GM_AGENT_ENVIRONMENT=production
GM_AGENT_MOCK_LLM=0
GM_AGENT_FALLBACK_TO_MOCK=0
```

再检查所选 Provider 的密钥和 endpoint。生产环境应该直接失败并告警，而不是静默使用 Mock。

### 19.2 消息一直 queued

检查：

- 独立 Intent Worker 是否运行；
- API 和 Worker 是否连接同一个 PostgreSQL；
- Worker 的 `GM_AGENT_DATABASE_URL` 是否一致；
- job lease 是否反复过期；
- Provider 是否 429/超时；
- 同群是否有长任务占用 group lock。

### 19.3 任务图 Preview 失败

检查：

- `GM_EXECUTION_CORE_URL` 是否从 GM 容器可访问；
- Execution API 是 `8766` split API，还是 `8765` all-in-one；
- 群成员是否包含 Agent execution backend；
- required capability 是否被某个 Agent 完整覆盖；
- graph schema、deps 和 edges 是否一致。

### 19.4 Codex Provider 未就绪

执行：

```powershell
codex --version
codex login status
Invoke-RestMethod http://127.0.0.1:8766/api/provider-status
```

检查 `CODEX_CLI_BIN`、服务账号 PATH、认证存储权限、工作目录和出站网络。

### 19.5 Codex 调用很慢

区分：

- Provider warm-up；
- WebSocket 连接失败后自动回退 HTTPS；
- 模型推理时间；
- Agent 工具调用时间；
- 工作区扫描时间；
- Temporal durable poll 间隔。

不要把“workflow running”误判为卡死。应同时查看 provider task、心跳、Codex stdout/stderr 和节点 elapsed time。

### 19.6 workflow 显示完成但节点仍 pending

这属于非法状态组合。处理方式：

1. 查询独立 API `/api/tasks/{id}`；
2. 查询 Execution Store；
3. 查看 Temporal UI；
4. 确认 API/Worker 是否已加载同一代码版本；
5. 只有所有必需节点进入终态后才向 GM 回写 completed。

### 19.7 GM 已完成但 IM 没有主动回复

检查：

- 是否生成 `channel=im` 的 outbox；
- Relay 是否运行；
- outbox 状态是否 pending/delivering/failed；
- IM Adapter 是否按 outbox ID 去重；
- `GM_IM_RELAY_WEBHOOK_URL` 和 bearer token；
- 429/5xx 的 `Retry-After` 和死信记录。

如果真实 IM 能查到 outbox，而独立群聊模拟器没有显示，再检查浏览器请求是否为：

```text
/api/v1/outbox?channel=im&status=&limit=500&groupKey=<当前群>
```

不能使用不带 `groupKey` 的全局前 500 条结果再在页面过滤，否则全局积压较多时会漏掉最新回复。
升级 WebUI 静态文件后若页面仍发出旧请求，刷新页面以加载带版本号的 `chat-simulator.js`。

## 20. 上线验收清单

### 基础设施

- [ ] PostgreSQL 使用持久盘、高可用和备份
- [ ] S3/MinIO bucket 已创建并验证读写
- [ ] Temporal 使用持久化存储
- [ ] Execution 数据目录位于持久盘
- [ ] 所有机器时间同步

### GM Agent

- [ ] `GM_AGENT_ENVIRONMENT=production`
- [ ] Mock 被禁止
- [ ] API 内嵌 Worker 为 0
- [ ] 独立 Worker 正常领取 job
- [ ] 多群并发和同群串行/微批符合预期
- [ ] 编辑、撤回和重复 event ID 验证通过
- [ ] Provider cache/token/latency 可观测

### Execution Core

- [ ] `/api/health` 正常
- [ ] `/api/provider-status` 显示 Codex ready
- [ ] Codex CLI 已认证
- [ ] Codex 默认只读且 `approval=never`
- [ ] Preview 通过
- [ ] 真实两节点 DAG 执行通过
- [ ] 服务重启后 workflow 和产物仍可查询

### 集成

- [ ] Task Execution Dispatcher 已部署且 `/health` 正常
- [ ] `agentTask.id` 和 graph SHA 幂等
- [ ] Execution 状态能回写 `/api/v1/task-events`
- [ ] Goal command 状态能回写 `/api/v1/goal-events`，旧 revision 回执不会覆盖新执行
- [ ] 重复 task event 不重复推进
- [ ] IM Relay 正常
- [ ] IM Adapter 按 outbox ID 去重
- [ ] IM Adapter 能保存 202 receipt 并轮询到终态

### 安全与运维

- [ ] 内部端口未暴露公网
- [ ] Gateway 身份校验、限流和请求大小限制已启用
- [ ] Secret 不在 Git、镜像和日志
- [ ] PostgreSQL、对象存储和执行数据已做恢复演练
- [ ] queued、failed、lease expiry、LLM P95、token 成本和 outbox backlog 有告警

## 21. 相关文档

- [云化存储与异步处理](cloud-async-deployment.md)
- [可靠出站 Relay](outbox-relay.md)
- [任务拆解与执行图](task-decomposition.md)
- [微服务 API](microservice-api.md)
- [完整 API 参考](api-reference.md)
- [特殊场景独立接入主干 IM](special-scenario-standalone-im-integration.md)
- [特殊场景 API 与事件契约](special-scenario-api-reference.md)
- [项目结构](project-structure.md)
- [Execution Core README](https://github.com/adshhzy/maos)
