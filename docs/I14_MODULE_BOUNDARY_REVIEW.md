# I1.4 模块边界与契约变更

本轮以 `cbeb976c` 为回退点，分支 `codex/v696-lifecycle-i14-20260917`。
仅显式 `GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i14` 启用行为变更；默认与 i13 控制臂不变。
不新增 LLM 阶段，不修改独立入口或 Observer 主提示词，不操作在线服务。

## 已审查职责

| 模块 | 职责 | 上限 |
|---|---|---:|
| lifecycle_contract/facts_v14.py | 同一执行实例、阶段与修改接收证据的中性投影；revision 不被当作接收能力变化 | 40 |
| lifecycle_contract/prompt_v14.py | 替换运行中交互指引，区分持续限制、内容补充、明确追问和新风险 | 40 |
| intent_v65/collaboration_contract_i14.py | 替换三段强迫阻塞介入的旧指引，投影 typed block index，不判定无人处理 | 75 |
| lifecycle_contract/prompt.py | 在既有首次/修订共同入口选择版本；原 75 行限制审查为 82 行 | 82 |

事实投影不会宣布消息已送达、此前已回答或本轮应静默；不读自然语言关键词，不删/补模型回复。
历史回复仍从既有 recent_interventions/task_interaction_history 取原文，由 Arbiter 判断其关联与新增价值。
新增 update_boundary 不是“已告知”状态，不用后端猜测通知身份。

## 冻结契约差异

I1.4 明确取消 `event_type=block` 且无特定 commitment 就必须 `actionable` 的旧语义强制。
这不是将所有阻塞设为静默：模型仍可选择协调、提醒、等待；既有权限、引用、幂等和动作内部一致性继续校验。
I13/legacy 仍保留旧行为作为对照，旧测试及冻结 blob 不改写。
`tests/i14_contract_isolation_hooks.py` 登记可逆挂钩；剥离后继续校验同一历史 SHA，而非接受新基线。

## 验证边界

离线测试只证明表示、版本隔离和协议行为；真实语义与稳定性须通过独立付费测评。
本轮不将未完成动作算作正确静默，不用“最终模型有效”替代首次结构合法或业务完成。
