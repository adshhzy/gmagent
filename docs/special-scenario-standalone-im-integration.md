# 特殊场景模块独立接入主干 IM 指南

本文档描述如何把 `gmagent/scenarios/` 单独接入主干 IM 系统。接入不依赖当前主干的
意图识别版本，也不要求修改旧版意图模型、意图 Schema 或通用任务拆解逻辑。

接口逐字段说明见 [特殊场景 API 与事件契约](special-scenario-api-reference.md)，执行适配原理见
[特殊场景持久化执行](scenario-persistent-execution-phase-one.md)。已有第一阶段部署升级时，另见
[特殊场景执行闭环 v2 升级指南](special-scenario-execution-v2-upgrade.md)。

## 1. 接入结论

主干 IM 应在旧版意图识别之前增加一个很薄的 `SpecialScenarioGateway`。自然语言消息先经过本地规则；
明确命中时直接进入对应独立模块，只有窄弱候选才允许一次紧凑 LLM 精判。未命中才把原消息交给旧版
意图识别。明确产品入口仍可直接构造经过授权的 Scenario HTTP 请求：

- 群工具栏中的“发起晨会/生成日报/生成周报”按钮；
- `/晨会` 等具有专用命名空间的命令；
- 已确认的表单提交；
- IM 平台定义的结构化事件 `scenario.start`；
- Scenario 服务自己的每日/每周调度器。

Gateway/Adapter 负责身份校验、读取实时群成员、解析稳定项目 ID 与时间窗，然后由胜出的场景模块调用
`POST /api/v1/scenario-runs`。Scenario Service 负责选择并冻结 SOP、筛选 Agent、生成固定任务图；
现有 Dispatcher 和 Execution Core 负责持久化执行；主 Outbox Relay 把状态与结果投影回原群。

```mermaid
flowchart LR
    Human["群内人类"] --> Entry["自然语言 / 按钮 / 命令 / 表单"]
    Entry --> Gateway["SpecialScenarioGateway :3030"]
    Gateway -->|"唯一模块命中"| Adapter["独立场景模块"]
    Gateway -->|"未命中"| OldIntent["主干旧版意图识别"]
    Adapter -->|"POST /api/v1/scenario-runs"| Scenario["Scenario Service :3050"]
    Scenario --> SDB[("Scenario DB")]
    Scenario -->|"gm.scenario.execution.requested"| MainDB[("主集成 DB / task Outbox")]
    MainDB --> Dispatcher["Task Dispatcher :3040"]
    Dispatcher --> Core["Execution Core :8766"]
    Dispatcher -->|"POST execution-events"| Scenario
    Dispatcher -->|"gm.collaboration.requested"| IMOutbox["主集成 DB / im Outbox"]
    IMOutbox --> Relay["IM Outbox Relay"]
    Relay --> AdapterWebhook["主干 IM Webhook"]
    AdapterWebhook --> Human
```

## 2. 模块能力和职责边界

当前内置三种固定 SOP：

| `scenarioType` | 功能 | 常用触发方式 |
| --- | --- | --- |
| `meeting.daily_standup` | 项目晨会，逐 Agent 汇报并汇总 | 人工或每日 |
| `report.daily_project_status` | 项目日报 | 每日计划 |
| `report.weekly_project_status` | 项目周报 | 每周计划 |

一次运行会完成以下工作：

1. 校验发起者是有权的人类；
2. 根据项目访问权限、启用状态和执行后端筛选 Agent；
3. 冻结参与者、项目、时间窗、SOP 版本与 SHA；
4. 对 `N` 个合资格 Agent 生成 `N` 个并行汇报节点；
5. 生成一个依赖全部汇报节点的协调 Agent 汇总节点；
6. 将锁定拓扑的 MAOS DAG 幂等写入主 `task` Outbox；
7. 由普通 Dispatcher 提交给持久化 Execution Core；
8. 将执行状态、节点结果、质量提示、汇总和终态幂等回写 Scenario Run；
9. 向群里投影每个 Agent 的接收提示、真实汇报和最终汇总。

Gateway/Scenario 模块不执行以下工作：

- 不用通用 Intent Prompt 判断晨会，也不让 LLM 直接执行场景；
- 不调用通用 LLM 任务拆解；
- 不替主干认证系统判断用户真实身份；
- 人工启动由调用方传入实时成员快照；计划触发在可访问主 IntegrationStore 时会重新读取群成员；
- 不自动读取任务列表、聊天历史、Git 提交或项目事实；
- 不把汇总中的建议自动创建成正式任务。

## 3. 与旧版意图识别的隔离

持久化 SOP 服务入口位于 `scripts/run_scenario_service.py`，FastAPI 装配位于
`gmagent/scenarios/api.py`。前置路由入口位于 `gmagent/scenarios/module_runtime.py`，当前宿主装配在
`gmagent/core_service.py`。Gateway 不导入 Intent Skill/Schema；它返回 `None` 后才由宿主调用现有意图链路。

建议在主干按以下方式路由：

```text
IM 消息 -> SpecialScenarioGateway -- 未命中 --> 旧版意图识别链路
                               \-- 命中 ----> 独立模块 -> Scenario Service/建群服务
```

不要用“当前存在一个活跃会话”作为吸收后续普通消息的条件。所有模块先提交无副作用 claim，再由 Gateway
选出唯一胜者；建群后续消息只有明确 reply/session 关联或窄反馈规则命中时才接收。晨会等缺参澄清不会
创建可吸收任意后续消息的活动草稿。

自然语言规则必须同时要求场景词和执行动作，并排除否定、询问、假设与引述。模糊候选只能进入一次小
Prompt 精判，不能直接启动。具体算法、成本开关和观测接口见
[统一前置路由设计](special-scenario-gateway-routing.md)。

### 3.1 合入代码边界

从当前开发分支向旧主干移植时，按下表合入，不要整体覆盖主干里正在演进的共享文件：

| 范围 | 用途 | 合入方式 |
| --- | --- | --- |
| `gmagent/scenarios/` | 完整 Scenario 领域、API、SOP、调度、执行图和结果信封 | 整目录合入 |
| `scripts/run_scenario_service.py` | 独立 Scenario 进程 | 整文件合入 |
| `gmagent/task_dispatcher.py` | 消费 Scenario 执行事件、跳过通用拆解、投影 IM 结果 | 只合入 Scenario 专用分支和辅助函数 |
| `gmagent/task_dispatcher_api.py`、`scripts/run_task_dispatcher.py` | Dispatcher 独立运行 | 主干缺失时合入；已有时保持现有装配 |
| `gmagent/outbox_relay.py`、`scripts/run_outbox_relay.py` | 将主 `im` Outbox 可靠发送给 IM Webhook | 主干缺失时合入 |
| `gmagent/storage.py`、`integration_store.py`、`postgres_store.py` | `enqueue_once`、租约、ack/retry/dead-letter | 复用主干现有契约，不创建 Scenario 专用副本 |
| `gmagent/task_dispatch_store.py`、`maos_task_graph.py` | 持久派发状态和执行图校验/SHA | 复用或合入当前兼容版本 |
| `tests/test_scenario_*.py` | Scenario 领域、API、调度和持久执行回归 | 整文件合入 |
| `tests/test_task_dispatcher.py`、`tests/test_outbox_relay.py` | 共享链路回归 | 只合入 Scenario/Relay 相关用例，保留主干已有用例 |

不要为此合入或替换 `intent_skill.py`、`intent_v5/`、`intent_v6/`、`schema.py`、`engine.py`、
`state_merger.py`、`core_service.py` 的意图识别改造。主干只需要新增自己的 Scenario IM Adapter，
通过 HTTP 调用独立服务。

## 4. 主干需要实现的最小 Adapter

### 4.1 输入来源

Adapter 需要从主干可信数据源取得：

| Scenario 字段 | 主干来源 | 要求 |
| --- | --- | --- |
### 4.2 推荐的 Adapter 伪代码

```python
async def start_daily_standup(im_event, form, services):
    identity = services.auth.require_human(im_event.actor_id)
    group = await services.groups.require(im_event.group_id)
    project = await services.projects.require(form.project_id)
    services.authorization.require_scenario_start(identity, group, project)

    members = await services.groups.list_members_with_agent_execution(group.id)
    payload = {
        "schemaVersion": "1.0",
        "eventId": im_event.interaction_id,
        "tenantId": identity.tenant_id,
        "groupKey": group.stable_key,
        "sourceMessageId": im_event.message_id,
        "requester": {
            "id": identity.id,
            "displayName": identity.display_name,
            "actorType": "human",
            "roles": identity.trusted_roles,
            "decisionAuthority": identity.decision_authority,
        },
        "scenarioType": "meeting.daily_standup",
        "action": "start",
        "parameters": {
            "project": {"id": project.id, "name": project.name},
            "timeWindow": form.time_window,
            "participantScope": "all_active_group_agents",
            "presentationMode": "individual_then_summary",
            "reportMinChars": 60,
            "reportMaxChars": 300,
            "publishSummary": True,
            "approvalMode": "none",
        },
        "groupMembers": members,
        "idempotencyKey": (
            f"{identity.tenant_id}:{group.stable_key}:"
            f"{im_event.interaction_id}:meeting.daily_standup"
        ),
        "occurredAt": im_event.occurred_at,
        "triggerSource": "human",
    }
    return await services.scenarios.post("/api/v1/scenario-runs", json=payload)
```

同一用户交互的网络重试必须复用 `eventId`、`sourceMessageId` 和 `idempotencyKey`。不要在每次 HTTP
重试时生成新的随机值。

参与者范围可按产品入口选择：

| `participantScope` | 配套字段 | 语义 |
| --- | --- | --- |
| `all_active_group_agents` | 无 | 群内全部合资格 Agent |
| `project_agents` | 无 | 只选显式具备本项目访问权的 Agent |
| `selected_agents` | `participantIds` | 只选用户点名或自然语言 `@` 的 Agent |
| `role_filtered_agents` | `participantRoles` | 只选命中指定角色的 Agent |

四种范围均可再用 `excludedParticipantIds` 排除请假或无需参会的 Agent。自然语言提及必须先解析成稳定
成员 ID，不要把显示名直接当 ID 传给 Scenario Service。

### 4.3 群成员映射

传入的人类成员可保留用于快照，但只有满足以下条件的 Agent 会成为执行节点：

- `actorType="agent"`；
- `enabled=true`，且 `metadata.enabled` 不是 `false`；
- `metadata.reporting.enabled` 不是 `false`；
- `metadata.execution.backend` 非空；
- `metadata.projectIds`/`project_ids` 若为非空数组，必须包含 `project.id`。

推荐 Agent 形态：

```json
{
  "id": "agent-backend",
  "displayName": "BackendAgent",
  "actorType": "agent",
  "roles": ["developer"],
  "enabled": true,
  "metadata": {
    "projectIds": ["project-screen-v1"],
    "reporting": {"enabled": true},
    "execution": {
      "backend": "hermes",
      "agent_key": "backend",
      "agent_name": "BackendAgent",
      "context_policy": "provided_context_only",
      "runtime_profile": "hermes_oneshot",
      "execution_mode": "hermes_oneshot",
      "artifact_transfer_mode": "inline",
      "timeout_seconds": 900
    }
  }
}
```

`coordinatorAgentId` 指定的 Agent 必须也在合资格参与者中。未指定时，优先选择具有
`meeting_coordinator`、`delivery_coordinator` 或 `coordinator` 角色的 Agent，否则选择按稳定
Agent ID 排序后的第一个成员。

## 5. 实际执行图和 Agent 输入

Scenario 服务不会临时拆解晨会。它先生成可审计的业务控制图，再确定性投影为 Execution Core 已支持的
MAOS DAG：

```mermaid
flowchart TB
    R1["Agent A 汇报节点"] --> S["协调 Agent 汇总节点"]
    R2["Agent B 汇报节点"] --> S
    RN["Agent N 汇报节点"] --> S
```

汇报节点携带以下固定上下文：

- 当前 Agent 的稳定 ID 与显示名；
- `project.id` 与 `project.name`；
- 明确的 `timeWindow.start/end/timezone`；
- 只汇报自己的事实、不推测其他成员、不编造证据的约束；
- 正常汇报正文的 `reportMinChars`～`reportMaxChars`；
- 轻量返回信封 `status/content/evidenceRefs`。

Agent 可以自然表达，群里只展示 `content`。内部推荐返回：

```json
{
  "status": "reported",
  "content": "昨天完成登录异常修复和回归，目前在补充并发测试；下一步合并测试分支，暂无阻塞。",
  "evidenceRefs": ["task://login-fix-123"],
  "signals": {"blockers": [], "risks": [], "decisionsNeeded": []}
}
```

重要数据边界：模块只把上述范围信息传给 Agent，并不会自动注入该 Agent 的任务清单、项目文档、聊天
历史或代码提交。要得到真实而有内容的汇报，Agent 执行后端必须本身有权访问这些资料，或者主干后续在
执行适配层注入经过授权的上下文。没有事实时 Agent 应返回 `no_activity`，不能让模型猜测进展。

## 6. 服务部署和数据连接

### 6.1 进程

最小生产链路包含：

| 进程 | 默认端口 | 职责 |
| --- | ---: | --- |
| Scenario Service | `3050` | SOP、运行、计划、调度、执行事件生产 |
| Task Dispatcher | `3040` | 消费 `task` Outbox，提交并轮询 Execution Core |
| Execution Core API | `8766` | 持久化执行 MAOS DAG |
| IM Outbox Relay | 无监听端口 | 消费 `im` Outbox并调用主干 IM Webhook |

如果主干已有服务占用 `3050`，可用 `GM_SCENARIO_PORT` 或 `--port` 改端口；Adapter 只依赖配置化
Base URL。

### 6.2 存储

Scenario 业务库和主集成库有意分离：

```text
GM_SCENARIO_DB_PATH       -> scenario_runs / schedules / definitions / scenario_outbox
GM_AGENT_DATABASE_URL     -> 主 task/im/memory Outbox + Dispatcher 状态
```

Scenario Service、Task Dispatcher 和 IM Outbox Relay 必须连接同一个主集成数据库，否则
Dispatcher 看不到 `gm.scenario.execution.requested`，Relay 也看不到 IM 结果。

本机开发可以共享同一个 `GM_AGENT_DB_PATH` SQLite；生产必须使用同一个 PostgreSQL
`GM_AGENT_DATABASE_URL`。独立 Scenario 业务状态目前使用 SQLite，因此 Scenario Service 生产部署
先保持单写实例；嵌入式调度器也只启用一个实例。

### 6.3 环境变量

```dotenv
# Scenario Service 自身
GM_SCENARIO_HOST=0.0.0.0
GM_SCENARIO_PORT=3050
GM_SCENARIO_DB_PATH=D:/data/gmagent-scenarios.db
GM_SCENARIO_SCHEDULER_INTERVAL_SECONDS=5
GM_SCENARIO_SCHEDULE_LEASE_SECONDS=60
GM_SCENARIO_API_BASE=http://scenario-service:3050
GM_SCENARIO_API_BEARER_TOKEN=<shared-secret>

# 三个进程共享的主集成库；生产使用 PostgreSQL
GM_AGENT_DATABASE_URL=postgresql://gmagent:<password>@postgres:5432/gmagent
GM_AGENT_AUTO_CREATE_SCHEMA=true

# Dispatcher
GM_TASK_DISPATCHER_HOST=0.0.0.0
GM_TASK_DISPATCHER_PORT=3040
GM_AGENT_API_BASE=http://gm-agent-api:3030
GM_EXECUTION_CORE_URL=http://execution-api:8766
GM_TASK_DISPATCHER_WORKERS=2
GM_TASK_DISPATCH_AUTO_SUBMIT=true
GM_TASK_DISPATCH_VALIDATE_REMOTE=true
GM_SCENARIO_EXECUTION_CALLBACK_ENABLED=true

# IM Relay
GM_IM_RELAY_WEBHOOK_URL=https://im-adapter.internal/gm/outbox
GM_IM_RELAY_BEARER_TOKEN=<secret>
GM_OUTBOX_RELAY_CHANNEL=im
```

`scripts/run_scenario_service.py` 不自动读取仓库 `.env`，容器或进程管理器必须真实注入这些环境变量。
该脚本默认启用调度器，需要关闭时传 `--disable-scheduler`；直接调用 `create_scenario_app()` 的嵌入方式
才使用 `GM_SCENARIO_SCHEDULER_ENABLED`。Dispatcher 和 Relay 脚本会读取仓库 `.env`，生产仍应使用
Secret/进程环境，不要依赖工作目录中的文件。

### 6.4 启动顺序

```powershell
.\.venv\Scripts\python.exe scripts\run_scenario_service.py --port 3050
.\.venv\Scripts\python.exe scripts\run_task_dispatcher.py --port 3040
.\.venv\Scripts\python.exe scripts\run_outbox_relay.py `
  --channel im `
  --webhook-url https://im-adapter.internal/gm/outbox
```

建议先启动 Execution Core 和数据库，再启动 Dispatcher、Relay、Scenario Service，最后开放 IM
入口。健康检查：

```text
GET http://scenario-service:3050/health
GET http://task-dispatcher:3040/health
GET http://execution-api:8766/api/health
```

Scenario `/health` 必须显示 `intentIntegration=false` 和 `executionIntegration=true`。

`GM_SCENARIO_API_BEARER_TOKEN` 配置后保护 Scenario `/api/v1/*`，Adapter 与 Dispatcher 必须使用同一个
Secret；`/health` 保持无鉴权以供内部探针使用。不要把该 Secret 下发到浏览器。

## 7. IM 出站接入

Dispatcher 把 IM 消息写到共享 Outbox 的 `channel=im`，事件类型为
`gm.collaboration.requested`。Relay 向主干 Webhook 发送稳定信封：

```json
{
  "schemaVersion": "1.0",
  "id": "outbox-id",
  "idempotencyKey": "outbox-id",
  "channel": "im",
  "eventType": "gm.collaboration.requested",
  "groupKey": "tenant:im:group-001",
  "payload": {
    "mode": "group_message",
    "content": "BackendAgent：收到，正在汇总屏幕项目在指定时间段内的工作进展。",
    "actor": {
      "id": "agent-backend",
      "displayName": "BackendAgent",
      "actorType": "agent"
    },
    "synthetic": true,
    "source": "execution_status",
    "sourceScenarioRunId": "scenario_run_...",
    "sourceExecutionId": "...",
    "sourceNodeId": "report_agent-backend_..."
  },
  "delivery": {"attempt": 1}
}
```

主干 Webhook 应：

1. 以 HTTP `Idempotency-Key` 或信封 `id` 做唯一去重；
2. 用 `groupKey` 定位原群，不从 `content` 反解析群；
3. 按 `payload.actor` 映射 Agent 展示身份；
4. 保留 `synthetic/source/projected` 元数据用于 UI 标识和审计；
5. 成功落库并可投递后返回任意 `2xx`；
6. 对重复信封仍返回 `2xx`；
7. `4xx` 只用于不可重试请求，临时故障返回 `5xx` 或 `429`。

消息顺序通常是：

1. Execution Core 接受执行后，每个 Agent 一条合成的“收到，正在汇总”；
2. `individual_then_summary` 下，各 Agent 节点完成后投影真实自然语言汇报；
3. 协调节点完成后投影最终汇总。

`approvalMode=before_publish` 是例外：接收提示仍可见，真实汇报和汇总只回写 Scenario Run；批准后再
一次性写入 IM Outbox。运行失败、blocked 或 cancelled 时，系统身份会发送一条终态说明。

真实 Agent 输出带 `synthetic=false`、`agentGenerated=true`、`projected=true`、
`source=execution_result`。执行状态提示带 `synthetic=true`；失败说明由系统身份发送，也带
`synthetic=true`。

## 8. 幂等、失败和重复消费

链路共有六层幂等：

| 层 | 稳定身份 |
| --- | --- |
| Scenario Run | 调用方 `idempotencyKey`，或租户/群/源消息/场景/动作组合 |
| 执行事件 | `runId + revision + graphSha256` |
| Execution Core 提交 | Scenario 来源版本 + `graphSha256` |
| 执行状态回写 | Dispatcher 生成的稳定 `eventId` |
| IM 投影 | `runId + executionId + nodeId/状态` |
| 定时触发 | `scheduleId + scheduledFor` occurrence lease |

相同幂等键和相同请求会返回已有运行并标记 `duplicate=true`；相同幂等键但请求内容变化返回
HTTP 409。Adapter 网络超时后应查询原请求结果或用同一键重试，不能换键创建第二次晨会。

不要同时让主干消费以下两条执行路径：

- 生产主路径：共享主 Outbox 的 `gm.scenario.execution.requested`；
- 兼容路径：Scenario 业务库 `scenario_outbox` 中的逐 Agent 命令。

当前持久化图接入应只使用第一条。第二条为早期阶段回调兼容接口，若再由主干执行会造成重复工作。

## 9. 安全要求

Scenario HTTP 服务支持可选的 `GM_SCENARIO_API_BEARER_TOKEN`，生产仍必须放在内网 Gateway、服务网格
或 mTLS 后：

- Adapter 用服务身份访问 Scenario Service；
- Gateway 从登录态注入租户和调用者，不接受浏览器自报 `decisionAuthority=true`；
- 管理接口 `install/deploy/rollback` 仅允许运维角色访问；
- `3050`、`3040`、`8766` 均不得直接暴露公网；
- Webhook 使用 bearer/mTLS，并校验来源；
- 日志不得记录凭证和未脱敏的项目敏感内容。

Scenario 业务授权还会要求发起者 `actorType=human`，并满足 SOP `allowedRoles` 或
`decisionAuthority=true`。它是业务纵深校验，不替代网关身份认证。

## 10. 当前版本边界

主干接入前必须了解以下限制：

- Execution Core 进程/后端级节点失败能否继续到汇总取决于现有引擎失败语义；领域层返回
  `status=failed` 可以被正常投影和汇总；
- Scenario 业务库当前为 SQLite。持久化 occurrence lease 只在 runner 共享同一 DB 文件时有效；多主机
  本地 SQLite 仍应只启用一个调度实例；
- `business_daily` 只排除周末，未接企业节假日日历；
- `evidenceRefs` 会产生缺失质量警告，但当前不验证引用对象真实性和访问权限；
- 当前仓库没有专用 Scenario WebUI，主干需要实现入口和状态展示，或用 Scenario `/docs` 验证。

## 11. 推荐合入顺序

1. 合入 `gmagent/scenarios/`、独立运行脚本和 Scenario 测试，不注册旧意图路由；
2. 合入 Scenario 执行事件对现有 Dispatcher 的适配，以及 IM 结果投影；
3. 部署共享主集成数据库、Execution Core、Dispatcher 和 Relay；
4. 在测试群增加显式按钮/命令和 Scenario IM Adapter；
5. 先开放人工 `meeting.daily_standup`，验证 `approvalMode=none` 和 `before_publish`；
6. 验证执行回写、改期重建、运行中取消、幂等、Agent 真实数据访问、IM 顺序和失败提示；
7. 再开放日报、周报与定时计划；
8. 最后再开放自然语言 Gateway 规则与紧凑 LLM 精判；未命中继续回到主干通用意图。

即使未来接入新版意图识别，它也只应产生已确认的结构化启动请求；SOP 版本选择、参与者绑定和任务图
生成仍由 Scenario 模块负责。

## 12. 验收清单

- [ ] 普通群消息未被规则/精判命中时仍进入主干旧版意图链路
- [ ] 只有按钮/命令/结构化事件或 Gateway 唯一胜出的自然语言事件调用 Scenario Service
- [ ] `/health` 返回 `intentIntegration=false`、`executionIntegration=true`
- [ ] Scenario Service、Dispatcher、Relay 指向同一个主集成数据库
- [ ] 一次含 `N` 个合资格 Agent 的启动响应含 `N+1` 个执行节点
- [ ] Dispatcher 记录显示 `planning_strategy=sop_compiled`，没有调用通用任务拆解
- [ ] 每个 Agent 只收到自己的项目、时间窗和汇报命令
- [ ] IM 先收到合成接收提示，再收到真实结果和汇总
- [ ] Run 查询同步显示 executionId、进度、参与者结果、汇总和终态
- [ ] `before_publish` 审批前不发真实结果，批准后只发布一次
- [ ] amend/extend 会替换旧 Execution，cancel 会取消当前 Execution
- [ ] 重放同一启动请求不会新增 Scenario Run、Execution 或 IM 消息
- [ ] Webhook 重放同一 Outbox ID 不会重复发群消息
- [ ] 无执行后端/无项目权限的 Agent 被排除并有明确原因
- [ ] Agent 没有事实数据时返回 `no_activity`，没有生成臆造内容
- [ ] 多 runner 扫描同一计划 occurrence 时只产生一个 Run，触发时使用最新群成员
- [ ] `scenario_outbox` 兼容命令未被第二套消费者重复执行
- [ ] 内部端口、管理 API 和 Webhook 已完成认证与网络隔离

推荐自动验证：

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
  tests/test_scenario_service.py `
  tests/test_scenario_api.py `
  tests/test_scenario_phase_two.py `
  tests/test_scenario_phase_two_api.py `
  tests/test_scenario_execution_integration.py `
  tests/test_task_dispatcher.py `
  tests/test_outbox_relay.py
```
