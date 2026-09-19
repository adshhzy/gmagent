# I14r9 执行控制集成契约（实验候选）

本契约仅针对 `candidate/lifecycle-i14r9-20260920`。尚不代表通过真实 IM / Agent / 执行器验收。
产品运行不依赖评测脚本引用的历史 checkout。默认开关关闭；不要仅复制配置到 V6.9.6 老提交。

## 启用与兼容

意图 worker：`GM_AGENT_EXECUTION_CONTROL_VERSION=i14r9`，同时沿用 `GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i14`、`GM_AGENT_RECEIPT_CONTRACT=2`。
Core 与 Dispatcher 使用同一候选代码和配置；本轮没有修改监听端口、启动服务或部署。
Group state / 原有 AgentTask JSON 增加可选字段；数据库沿用既有 JSON 状态、事务 Outbox 和派发记录，不增加独立语义决策服务。

关闭开关只阻止新的候选行为；已持久化的控制命令仍需处理。回退前必须核对并排空或明确接管 pending 控制/替代任务，不能假定回退代码就能撤销已发出的取消请求。

## 新 Outbox 事件

事件类型：`gm.agent-task.cancel-requested`，channel 为 `task`。现有 Outbox 消费渠道，不新增开放 HTTP 取消入口。
payload 保留 `schemaVersion`、`group`、`sourceMessageId`、完整 `agentTask`。新增字段示意：

```json
{
  "execution_control": {
    "id": "cancel_example",
    "action": "stop_execution",
    "status": "requested",
    "agent_task_id": "agent_task_example",
    "execution_id": "execution_example",
    "source_message_id": "message_example",
    "source_action_plan_id": "action_plan_example"
  }
}
```

这些字段只由已获准的显式 `stop_execution` 绑定生成，不根据中文回复推断。没有唯一目标、没有权限、停止/替换组合不完整时整案拒绝，既有单次 LLM 修订可重新完整提出方案。

控制命令的派发幂等键使用 `group:agentTask:control-controlId`，与原任务派发行不同；外部 execution ID 的唯一索引仍由原派发行持有。重复投递同一控制请求不创建另一个控制命令。

## Dispatcher 与回执

1. 读取 `GET /api/v1/groups/{groupKey}/state`，核对 AgentTask ID 和 control ID。
2. 有明确 execution ID 才查询执行器 `GET /api/tasks/{executionId}`。
3. 非终态时调用既有 `POST /api/tasks/{executionId}/cancel`，再次查询真实状态。
4. HTTP 受理不视为停止成功；仍运行则保留等待，不伪造完成。
5. 获得终态后通过既有任务执行事件通道回传，携带原 AgentTask 的真实 sourceRevision。Core 先校验执行 ID / revision，再更新状态与 `execution_control.status=confirmed_terminal`。

并发回执不得将已终态重新变为 running；旧实例的回执不覆盖已改版的父 Task。执行器失败/已完成也属于原实例终止事实，应保持真实终态，不能强改成 cancelled。

## 替代任务

新 AgentTask 的 `wait_for_stop_agent_task_ids` 保存旧实例 ID。新任务可以登记，但 Dispatcher 只有在前驱控制已确认且旧实例实际为终态后才继续。状态查询须区分“已登记”“等待旧实例停止”“已运行”。

等待原因包括：

- `execution_control_waiting_execution_identity`：无可核实的执行 ID，可能尚未提交或提交后回执未到。
- `execution_control_waiting_terminal_ack`：已申请取消，尚无终态。
- `dispatch_waiting_predecessor_stop`：替代执行等待前驱结束。
- `execution_control_superseded` / `execution_control_identity_changed`：目标身份已变化，不继续取消另一个实例。

前两项是结构等待，不耗模型重试次数，不是取消成功。当前没有执行 ID 的本地排队取消仍缺少跨提交窗口的强互斥协议，不承诺自动完成。

## 集成前验收

在独立测试库与测试执行器中覆盖：重复 Outbox、取消已受理但继续运行、终态确认后替代启动、旧回执晚到、错 execution ID、两个 Dispatcher 竞争、提交与取消交错、重启恢复等待任务。当前离线测试覆盖其中的协议与状态断言，真实 HTTP/IM 送达与多机故障恢复尚未验收。
