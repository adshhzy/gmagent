# 特殊场景 SOP 模块：第一阶段独立实现

> 本文是第一阶段历史设计记录。当前主干 IM 独立接入以
> [特殊场景模块独立接入指南](special-scenario-standalone-im-integration.md) 和
> [特殊场景 API 与事件契约](special-scenario-api-reference.md) 为准。

## 1. 实现边界

第一阶段只实现 `meeting.daily_standup`（项目晨会），并保持与现有意图识别链路完全隔离。

独立模块位于 `gmagent/scenarios/`，不导入也不修改：

- `gmagent/schema.py`
- `gmagent/intent_skill.py`
- `gmagent/engine.py`
- `gmagent/state_merger.py`
- `gmagent/core_service.py`

当前入口是明确的结构化 `StartScenarioRunRequest`。后续与意图模块合并时，适配层只需把已确认的
场景意图投影成该请求，不需要让场景模块理解意图模型的内部输出。

## 2. 第一阶段能力

- 只允许有权人类启动晨会；
- 目标项目和汇报时间段必须已经规范化；
- 冻结本次群内可执行 Agent 快照；
- 记录未入选 Agent 及具体原因；
- 为每个 Agent 原子产生幂等汇报命令；
- 固定 `all_settled` 汇合、最低成功比例和部分完成策略；
- 结构化区分正常汇报、明确无活动、失败、超时和跳过；
- 全部结果收敛后产生汇总命令；
- 汇总完成后产生群发布命令；
- 后续任务只作为建议，第一阶段禁止自动创建正式任务；
- 支持延长截止时间、取消、命令确认和进程重启恢复；
- 固定 SOP 版本、SOP SHA、参与者快照和控制计划 SHA。

第一阶段支持 `individual_then_summary` 和 `summary_only` 两种展示模式。需要逐个点名、等待群聊
回执的 `sequential_live` 留到 IM 回执适配完成后实现，避免当前接口宣称不具备的执行语义。

## 3. 运行服务

```powershell
.\.venv\Scripts\python.exe scripts\run_scenario_service.py --port 3050
```

默认数据库为 `data/gmagent-scenarios.db`，可通过 `--db-path` 或
`GM_SCENARIO_DB_PATH` 覆盖。

主要接口：

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/health` | 独立服务健康状态和合并标识 |
| GET | `/api/v1/scenario-definitions` | 查看已安装 SOP 和版本 SHA |
| POST | `/api/v1/scenario-runs` | 人工启动一次晨会 |
| GET | `/api/v1/scenario-runs/{run_id}` | 查询运行、参与者和计划 |
| POST | `/api/v1/scenario-runs/{run_id}/participant-results` | 回写 Agent 汇报 |
| POST | `/api/v1/scenario-runs/{run_id}/sweep` | 到期收敛并标记超时 |
| POST | `/api/v1/scenario-runs/{run_id}/synthesis-result` | 回写汇总结果 |
| POST | `/api/v1/scenario-runs/{run_id}/publish-result` | 回写群消息发布结果 |
| POST | `/api/v1/scenario-runs/{run_id}/extend-deadline` | 延长汇报截止时间 |
| POST | `/api/v1/scenario-runs/{run_id}/cancel` | 取消运行 |
| GET | `/api/v1/scenario-outbox` | 读取待适配执行命令 |
| POST | `/api/v1/scenario-outbox/{command_id}/ack` | 幂等确认命令 |

## 4. Outbox 合并契约

独立 Outbox 当前产生四类核心命令：

```text
gm.scenario.agent-report.requested
gm.scenario.synthesis.requested
gm.scenario.publish.requested
gm.scenario.run.cancel-requested
```

以及截止时间修订通知：

```text
gm.scenario.deadline-extended
```

后续合并时建议增加适配器，而不是让意图模块直接理解这些命令：

```text
Scenario Outbox
  -> Agent report command adapter
  -> 现有 Task Dispatcher / Execution Core
  -> participant-results callback

Scenario publish command
  -> 现有 IM Outbox Relay
  -> publish-result callback
```

每个命令都有稳定 `commandId` 和 `dedupeKey`。回调可重复投递；相同结果返回当前状态，不会重复推进。

## 5. 状态机

```text
collecting
  -> synthesizing
  -> publishing
  -> completed | partial_completed

collecting -> blocked
任意非终态 -> cancelled
publishing -> failed
```

参与者终态为：

```text
reported | no_activity | failed | timed_out | skipped
```

所有参与者进入终态后，系统计算：

```text
success_ratio = (reported + no_activity) / frozen_participant_count
```

达到阈值进入汇总；有失败或超时则标记 `completionMode=partial`。低于阈值进入 `blocked`，不得生成
看似完整的晨会总结。

## 6. 原合并前置条件的当前状态

第一阶段列出的主链路条件现已大部分完成：

- `SpecialScenarioGateway` 在通用意图前做规则优先路由，未命中才进入旧意图链路；
- Context/Project Adapter 仍必须从可信目录解析稳定 `project.id`，该责任没有下放给 LLM；
- 生产执行改走共享 `gm.scenario.execution.requested`，Dispatcher 直接提交预编译固定 DAG；
- 节点结果通过 `execution-events` 自动回写，IM 内容通过共享 Outbox/Relay 发布；
- Outbox 已复用主集成库的租约、重试、死信与幂等；
- Scenario API 支持可选 Bearer，租户身份与管理审计仍由部署 Gateway/平台负责；
- `scenario_outbox` 保留为兼容接口，但不能再与主 `task` Outbox 同时作为执行消费者。

当前生产边界、环境变量和上线顺序见
[特殊场景模块独立接入主干 IM 指南](special-scenario-standalone-im-integration.md)；从旧适配升级见
[特殊场景执行闭环 v2 升级指南](special-scenario-execution-v2-upgrade.md)。
