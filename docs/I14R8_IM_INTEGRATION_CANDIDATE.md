# I14r8 隔离 IM 集成候选接入说明

本说明记录测试配置，**不是生产上线批准**。全量结论为 **I14r8 不晋级**，仅用于隔离复现。推荐 V6.9.6 做保守集成测试，能力缺口及理由见 [完整报告](../reports/I14R8_DELIVERY_RECOMMENDATION_20260918.md)。
运行时冻结提交 `0a92ae68a62e0f4b0f10f8c80fbffda46ae44243`，分支 `codex/v696-lifecycle-i14r8-20260918`。
回退快照 `safety/pre-lifecycle-i14r8-20260918` 对应 I14r7；历史 V6.9.6 行为基线是 `fb1451c1`。
标签或本地提交不表示已推送 GitHub。本轮不操作其他 checkout、服务或生产 IM。

## 1. 哪些能力被测试

- 独立窄入口处理新的一次性文本交付，创建正规 Task/AgentTask；其他消息转交原 Observer/Arbiter。
- 任务续聊通过已有任务和执行记录关联；对 queued/running/completed/failed 的回复必须以执行回执为依据。
- I14r8 只缩小派发回执提示的适用范围，并消除“单次交付修改可以静默”的冲突指令；不修改模型动作。
- API、Worker、出站 Relay、Dispatcher 分离。测试中的队列受理**不等于**实际 Agent 开始执行。
- 119 例黄金集的单消息连续重放不是多群压力测试；9 个诊断会话也不能代替真实 IM/Agent 端到端验收。

## 2. 与测评一致的显式配置

Python >=3.11，依赖见仓库 `requirements.txt`。在本仓库内创建自己的虚拟环境，不依赖评测机器的历史工作树。
API 和独立 Worker 使用相同版本与配置，密钥从部署平台的 Secret 注入，不提交到仓库。

```dotenv
GM_AGENT_MODEL=deepseek:deepseek-v4-flash
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_TEMPERATURE=0
GM_AGENT_ENVIRONMENT=production
GM_AGENT_MOCK_LLM=0
GM_AGENT_FALLBACK_TO_MOCK=0
GM_AGENT_MODEL_FAILOVER_ENABLED=false
GM_AGENT_INTENT_FALLBACK_MODELS=
GM_AGENT_INTENT_PIPELINE_VERSION=6.5
GM_AGENT_SEMANTIC_WIRE_VERSION=6.9
GM_AGENT_ACTION_WIRE_VERSION=6.9
GM_AGENT_OBSERVER_ACTION_VERSION=legacy
GM_AGENT_ACTION_PROTOCOL_VERSION=legacy
GM_AGENT_INDEPENDENT_ENTRY_VERSION=i11
GM_AGENT_ONESHOT_ENTRY_VERSION=legacy
GM_AGENT_LIFECYCLE_CONTRACT_VERSION=i14
GM_AGENT_PROTOCOL_COMPAT_ENABLED=1
GM_AGENT_RECEIPT_CONTRACT=2
GM_AGENT_CHAT_CONNECTION_REUSE=1
GM_AGENT_CHAT_CONNECTION_POOL_SCOPE=worker
GM_AGENT_TASK_FORMATION_POLICY=auto_authorized
GM_AGENT_ASYNC_PROCESSING_ENABLED=true
GM_AGENT_EMBEDDED_WORKERS=0
```

版本号是现有代码的开关名，不应把上面的 6.5/6.9 擅自改成 I14r8。
官方 DeepSeek 结构化适配器使用 `/beta/chat/completions`，意图阶段 `thinking=disabled`；Base URL 不要重复添加 `/chat/completions`。
`auto_authorized` 不授予用户权限，仍需要可信成员目录的正面执行许可；未授权提案应拒绝或请求确认。
本轮未验证开启多供应商自动切换后的效果，建议集成验证先固定模型。

数据库使用独立测试 PostgreSQL，API/Worker/Relay 共享该库。SQLite 仅适合隔离开发验证，不能作为多机共享数据库。
启动步骤和连接配置见 [云化部署](cloud-async-deployment.md)；不要复用开发者真实群数据库。

## 3. IM 接口与身份合同

1. `POST /api/v1/groups` 注册群，`PUT /api/v1/groups/{group_key}/members` 同步可信成员与能力、权限。
2. `POST /api/v1/im/events` 上报消息，立即取得 202/receiptId；IM 自己先展示用户消息，不等意图识别。
3. `GET /api/v1/im/events/{receiptId}` 观察 queued/processing/completed/failed/superseded。
4. GM 回复由 IM outbox 经 Relay 投递；创建 AgentTask 不等于群回复已送达。不要同时让两个非幂等消费者重复发送。
5. Dispatcher 消费任务 outbox，连接执行引擎；`POST /api/v1/task-events` 回写任务结果。用户追问才能看到真实执行证据。

成员必须提供唯一稳定 ID，显示名/别名不能代替授权身份；同一个人的多个角色属于同一成员的角色集合。
不要发送两个相同 ID、不同权限的成员并期望后端自动合并。也不要仅因姓名相同而合并真人。
本轮发现部分旧黄金输入重复登记同名成员，独立入口会拒绝；这些失败保留在全量分母中。
集成方应在可信名录源消除重复记录，并拒绝冲突目录；当前运行时并未为所有此类输入提供友好的早期 HTTP 422。

消息需稳定 `eventId/messageId`、单调版本、准确 sender ID。编辑/撤回用对应事件，不伪装为普通新增消息。
合批是有边界的语义批处理，不是“一个批次必然一次模型调用”：入口、Observer、Arbiter、修订或串行回退都可能增加调用。

## 4. 交付前必须完成的接入验收

| 场景 | 检查实际效果 |
|---|---|
| 写诗/翻译及追加“十字以内” | 同一 Task 正确修订；有受理/修改回复；不重复启动 |
| 点名真人、闲聊、人类已解决问题 | 不抢任务、不反复提醒 |
| 无权限请求、重名与目录冲突 | 不越权、不猜身份，错误可观察 |
| queued/running/failed/completed 追问 | 回答真实状态；没有执行回执不说完成/已经应用修改 |
| 同群突发消息及跨群并发 | 顺序、批内身份、租户隔离、回退均可审计 |
| 消息重投、编辑、撤回、Worker 崩溃 | 幂等、旧结果失效、租约恢复；外部副作用不重复 |
| Relay 重试/失败、Dispatcher 重投 | 真实 IM 只收到一次；任务引擎按幂等键只启动一次 |
| 多进程 PostgreSQL 和网络故障 | 实际共享锁/事务/恢复正确；离线 SQLite 测试不能代替 |

对外鉴权、租户隔离和限流仍需 API Gateway 等部署控制，详见 [API 参考](api-reference.md)。
本轮未启动真实 Relay/Dispatcher，未测实际作品质量、IM 送达时延、生产负载或安全渗透。

## 5. 回退

先保留测试数据库快照，再在独立部署目录检出已保存的版本；不要强制重置共享工作目录。
`GM_AGENT_RECEIPT_CONTRACT=1` 仅切回 r7 回执提示，`0` 关闭回执合同；不等价于源码回退。
`GM_AGENT_INDEPENDENT_ENTRY_VERSION=off` 与 lifecycle=legacy 也不等价于历史 V6.9.6 全部源码。
历史行为对照必须检出对应不可变提交，配合该版本文档；跨版本真实数据库迁移需单独验证。
