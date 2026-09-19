# I14r9：执行控制协议与真实效果对齐

日期：2026-09-20。父版本 `6c5a1455`（I14r8，不推荐交付）。
安全快照：`safety/pre-lifecycle-i14r9-20260920`。
分支：`codex/v696-lifecycle-i14r9-20260920`。本轮不部署、不改其他 checkout。

## 范围与原则

本轮针对 I14r8 c114/c115 的停止/替换组合未兑现、Prompt 与动态 Schema 冲突、状态查询把工作台账误认为实际执行的问题。不扩展普通协作 Observer；`execution_followup=none` 的生命周期 Prompt 字节不变。后端不补动作、不改模型语义；组合不完整整案拒绝，交回既有 LLM 修订通道。

启用：`GM_AGENT_EXECUTION_CONTROL_VERSION=i14r9`，配合既有 `GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i14`、`GM_AGENT_RECEIPT_CONTRACT=2`。新开关默认关闭，用于隔离评测，不代表当前服务已升级。

## 实现

- `execution_control/validation.py`：停止须绑定唯一活动执行；替换活动任务必须明确包含停止同一工作的动作；权限或任一依赖动作被拒时整案不提交。
- `projection.py`：在原有原子事务内登记停止命令，绑定原始模型方案和消息；旧执行保持实际状态。替代执行登记前驱停止依赖。
- `receipts.py`：回执身份和版本先校验后写入；旧执行回执不覆盖新版工作记录。
- `dispatcher.py`：消费 `gm.agent-task.cancel-requested`，调用执行器既有取消接口；HTTP 受理不等于终止，必须获取终态证据。控制命令和任务派发使用不同幂等记录。
- `prompt.py`：仅生命周期分支补充执行事实口径；台账 active 不代表已运行，停止申请不代表已停止。
- 动态 Schema 和执行权限校验对齐改派的显式停止组合，仍保留权限与目标校验。
- Dispatcher 在旧执行确认终态前阻止替代执行启动；不生成新的业务动作。

状态：`execution_control.status=requested` → 执行器确认 → `confirmed_terminal`。新任务的 `wait_for_stop_agent_task_ids` 指向原执行信封，不依赖回复文本。

## 已知边界

架构门禁显式登记两处 opt-in Schema 钩子的逐字逆变换，仍校验 V6.9.6 原始 blob；没有更换历史哈希。原模块增量为编译器 4 行、执行事实投影 4 行、Schema 3/2 行；单独登记边界审查，新模块限制 15–70 行。初次全量离线回归有 3 个门禁失败（上述钩子未登记和行数上限），不是隐藏的模型能力通过；登记后重新执行。

没有 external execution ID 时停止命令保持等待，不猜测远端是否已接收派发；尚未提交的排队任务需要后续补充可靠的取消/派发互斥协议。本轮不宣称解决全部取消竞态。多活动实例不猜目标，原子拒绝。离线 fake HTTP 测试不是实际 IM/执行器验收。

本轮未修改：目录身份歧义拒绝、准备审批转执行的 Observer 召回、已完成任务新增子交付的完整性。不能因为本轮控制链修复就声称这些历史问题已经解决。

## 冻结评测

使用 DeepSeek 官方 deepseek-v4-flash，沿用既有关闭思考的配置。完整执行 119 黄金例 / 809 消息，加 9 个批处理、通知和边界诊断 / 26 消息，共 128 个首轮尝试。旧金标不改。目录歧义是失败，不当静默成功；只将精确且零 POST 的该失败分类为可继续后续独立用例，不重放失败消息。

预算上限 28M token / 3600 POST；串行运行。保留全部失败和未处理消息。环境、运行代码、评测器、金标均冻结并校验哈希。对比 I14r8、历史最佳及同口径校准；非同日数据不能得出严格因果时延结论。取消从申请到确认的正确性与旧金标即时 cancelled 差异必须单独披露，不回写金标。

命令：`python -B -X utf8 -m scripts.i14r9_eval prepare --plan eval_i14_r9_20260920/plan.json`，冻结后 `run-all --plan ... --paid-authorized`。结果写入独立评测目录；没有实际 Agent 外部执行。
