# 特殊场景 SOP 模块：第二阶段独立实现

> 本文是第二阶段历史设计记录。当前主干 IM 独立接入以
> [特殊场景模块独立接入指南](special-scenario-standalone-im-integration.md) 和
> [特殊场景 API 与事件契约](special-scenario-api-reference.md) 为准。

## 1. 隔离原则

第二阶段继续只修改 `gmagent/scenarios/`、独立运行脚本和独立测试，不把路由注册到 GM Agent 主服务，
也不导入意图识别引擎、Intent Schema、状态合并器或 Core Service。

合并前的数据边界仍然是：

```text
已确认的人类场景请求 -> StartScenarioRunRequest -> ScenarioService
```

## 2. 第二阶段新增能力

### 2.1 受控运行修订

运行处于 `collecting` 时，可修改：

- `minimumSuccessRatio`
- `presentationMode`
- `publishSummary`
- `approvalMode`

修订必须携带 `expectedRevision`。项目、时间窗和参与者快照不可修改；这些变化应取消旧运行后新建，避免
已执行 Agent 使用不同范围。每次修订重新计算控制计划 SHA，并产生：

```text
gm.scenario.run.amended
```

延长截止时间同样会生成新计划 SHA，并产生 `gm.scenario.deadline-extended`。

当前闭环版本还会同步发布 `gm.scenario.execution.revision-requested`，由 Dispatcher 取消旧 Execution
并提交新图；上述事件继续保留为业务审计和旧消费者兼容事件。

### 2.2 人工发布审批

当 `approvalMode=before_publish` 时：

```text
synthesizing
  -> awaiting_approval
  -> publishing | rejected
```

汇总完成后只产生 `gm.scenario.approval.requested`，不会提前产生发布命令。原始发起人或具有
`decisionAuthority` 的人可以批准或拒绝。批准后才产生 `gm.scenario.publish.requested`。

当前持久化执行主路径在批准后由执行桥直接向主 IM Outbox 幂等释放已经保存的自然语言结果，并记录
`publicationOutboxIds`；`gm.scenario.publish.requested` 仍用于未装配执行桥的兼容链路。

### 2.3 每日和每周计划任务

新增场景：

- `meeting.daily_standup`
- `report.daily_project_status`
- `report.weekly_project_status`

调度支持：

- 指定 IANA 时区和本地触发时间；
- 每日或指定星期的每周计划；
- `previous_calendar_day` 和 `previous_calendar_week` 时间窗；
- 暂停、恢复、取消；
- `schedule_id + scheduled_for` 幂等运行身份；
- latest-only misfire：服务停机跨过多个周期时只补一次，不制造历史任务风暴；
- 未来运行继承原始人类授权，并标记 `triggerSource=schedule`。

第二阶段最初只使用计划创建时的群成员快照。当前闭环版本在可以访问主 IntegrationStore 时，会在每次
触发前按 `tenantId + groupKey` 读取最新群成员；读取失败才回退到计划快照。SOP Run 仍会冻结当次实际
参与者，保证执行期间不会漂移。

服务启动命令：

```powershell
.\.venv\Scripts\python.exe scripts\run_scenario_service.py --port 3050
```

嵌入式调度器默认启用；调试时可使用：

```powershell
.\.venv\Scripts\python.exe scripts\run_scenario_service.py --disable-scheduler
```

### 2.4 SOP 管理、灰度和回滚

SOP 定义不可覆盖相同 `scenarioType + version` 的不同 SHA。管理流程为：

```text
validate -> install(draft) -> deploy(canary|active) -> rollback
```

校验包括：

- Pydantic 严格契约；
- 当前编译器是否支持该场景 family；
- 默认参数范围；
- `all_settled`、冻结参与者和后续任务人工确认等安全策略；
- 使用虚拟 Agent 实际编译控制计划并验证拓扑。

作用域优先级：

```text
群绑定 > 租户默认绑定 > 内置默认版本
```

灰度使用稳定 `selectionKey` 哈希，不调用随机数。同一个请求在重试时总是命中相同版本。运行创建后固定
`sopVersion + sopSha256`，后续部署或回滚不会影响已有运行。

## 3. 新增 API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/scenario-runs/{id}/amend` | revision-aware 安全修订 |
| POST | `/api/v1/scenario-runs/{id}/approval-decision` | 批准或拒绝发布 |
| POST | `/api/v1/scenario-schedules` | 创建每日/每周计划 |
| GET | `/api/v1/scenario-schedules` | 查询计划 |
| POST | `/api/v1/scenario-schedules/{id}/control` | 暂停、恢复或取消 |
| POST | `/api/v1/scenario-scheduler/tick` | 手工触发一次调度扫描 |
| POST | `/api/v1/scenario-definitions/validate` | 只读验证定义 |
| POST | `/api/v1/scenario-definitions/install` | 安装不可变草稿版本 |
| POST | `/api/v1/scenario-deployments` | 按租户/群激活或灰度 |
| POST | `/api/v1/scenario-deployments/rollback` | 指定版本回滚 |
| GET | `/api/v1/scenario-bindings` | 查看作用域部署状态 |

闭环 v2 另增加 `GET/POST /api/v1/scenario-runs/{id}/execution-events`；`amend`、改期和取消的 HTTP 路径
保持不变，但在装配执行桥时会联动真实 Execution。

## 4. 独立持久化

第二阶段新增：

```text
scenario_schedules
scenario_definition_deployments
scenario_scope_bindings
```

与第一阶段的 `scenario_runs` 和 `scenario_outbox` 使用同一个独立 SQLite 数据库。定义、绑定、计划、
运行和 Outbox 在服务重启后均可恢复。

## 5. 原合并清单的当前状态

| 第二阶段待办 | 当前状态 |
| --- | --- |
| 独立请求入口 | 已完成；按钮/结构化入口和 `SpecialScenarioGateway` 都只生成 Scenario 请求，SOP 版本仍由服务选择 |
| 计划触发刷新成员 | 已完成；每次触发优先读取主 IntegrationStore 最新群成员 |
| 接入 Dispatcher/IM Outbox | 已完成；固定 DAG 走主 `task` Outbox，结果走主 `im` Outbox |
| 调度重复触发保护 | 已完成 SQLite occurrence lease；多主机各自本地 SQLite 仍要求单写实例 |
| 服务令牌 | 已完成可选 Bearer；租户身份映射和管理审计仍由主干 Gateway/平台负责 |
| 执行与审批控制 | 已完成执行结果回写、审批后发布、revision 替换和运行取消；进程级 all-settled 仍依赖 Execution Core |

当前实现没有覆盖意图模型内部 Schema，也没有让通用任务拆解器重新规划固定 SOP 图。最新升级与迁移步骤
见[特殊场景执行闭环 v2 升级指南](special-scenario-execution-v2-upgrade.md)。
