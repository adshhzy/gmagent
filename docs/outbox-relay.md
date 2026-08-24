# GM Agent 可靠出站 Relay

## 1. 作用

Relay 将 GM Agent 事务内生成的 outbox 可靠投递给真实 IM Adapter。它和 API、意图
Worker 独立扩缩容，不会在群状态事务中直接调用外部 IM。

```mermaid
flowchart LR
    W["GM Agent Worker"] -->|"状态 + outbox 原子提交"| DB[("PostgreSQL")]
    R1["Relay A"] -->|"claim / lease"| DB
    R2["Relay B"] -->|"claim / lease"| DB
    R1 -->|"Idempotency-Key = outbox id"| IM["IM Adapter Webhook"]
    R2 -->|"Idempotency-Key = outbox id"| IM
    R1 -->|"ack / fail"| DB
    R2 -->|"ack / fail"| DB
```

提供的保证：

- PostgreSQL 使用 `FOR UPDATE SKIP LOCKED`，SQLite 使用 `BEGIN IMMEDIATE` 原子领取。
- 同一 channel 内同群保持先进先出；不同群可并行投递。
- 领取后状态为 `delivering`，Relay 崩溃时租约到期自动回收。
- 每次领取才增加 attempts，ack 不重复增加。
- 429、408、425、5xx 和网络错误可重试，并尊重 `Retry-After`。
- 达到最大次数或永久 4xx 后进入 `failed` 死信状态。
- failed 记录支持人工重放，并保留重放人、原因、次数和时间。
- Relay 使用 outbox ID 作为 HTTP `Idempotency-Key`，解决“已发送但 ack 前崩溃”的重复风险。

该链路是 at-least-once，不可能仅靠数据库保证外部 IM exactly-once。IM Adapter 必须持久化
outbox ID 去重，并在重复请求时返回第一次的 `deliveryId`。

## 2. 启动

至少配置：

```dotenv
GM_AGENT_ENVIRONMENT=production
GM_AGENT_DATABASE_URL=postgresql://user:password@db-host:5432/gmagent
GM_IM_RELAY_WEBHOOK_URL=https://im-adapter.example.com/v1/gm/outbound
GM_IM_RELAY_BEARER_TOKEN=replace-with-service-token
```

启动独立 Relay：

```powershell
.\.venv\Scripts\python.exe scripts\run_outbox_relay.py
```

只处理当前可领取批次后退出：

```powershell
.\.venv\Scripts\python.exe scripts\run_outbox_relay.py --once
```

Docker Compose 的 Relay 使用可选 profile：

```powershell
docker compose -f docker-compose.cloud.yml --profile im-relay up --build
```

## 3. Webhook 信封

Relay 向 `GM_IM_RELAY_WEBHOOK_URL` 发送：

```json
{
  "schemaVersion": "1.0",
  "id": "out_5fb30c",
  "idempotencyKey": "out_5fb30c",
  "channel": "im",
  "eventType": "gm.collaboration.requested",
  "groupKey": "grp_15a2c",
  "payload": {
    "sourceMessageId": "im-message-91",
    "replyToMessageId": "im-message-91",
    "mode": "group_message",
    "targetScope": "group",
    "targetUser": null,
    "interactionType": "direct_answer",
    "content": "今天是星期二。"
  },
  "delivery": {
    "attempt": 1,
    "createdAt": "2026-07-30T08:00:00+00:00",
    "claimedAt": "2026-07-30T08:00:01+00:00",
    "leaseUntil": "2026-07-30T08:00:31+00:00"
  }
}
```

`direct_answer`、澄清、主动提醒和执行状态反馈都使用同一个
`im / gm.collaboration.requested` 信封；IM Adapter 应根据 `mode`、`targetScope`、`targetUser` 和
`replyToMessageId` 决定发送位置，不应因为 `interactionType=direct_answer` 而绕过 Outbox、幂等或 ack。
WebUI 群聊模拟器只读展示这些记录，不参与 Relay claim。

同时发送：

```text
Idempotency-Key: out_5fb30c
X-GM-Outbox-ID: out_5fb30c
X-GM-Event-Type: gm.collaboration.requested
X-GM-Group-Key: grp_15a2c
X-GM-Delivery-Attempt: 1
Authorization: Bearer ...
```

IM Adapter 成功时返回任意 2xx，并建议返回：

```json
{"deliveryId": "platform-message-991"}
```

Relay 也能读取 `X-Delivery-ID` 或 `X-Message-ID` 响应头。

## 4. 配置

| 环境变量 | 默认 | 说明 |
| --- | ---: | --- |
| `GM_OUTBOX_RELAY_CHANNEL` | `im` | Relay 消费通道 |
| `GM_OUTBOX_RELAY_CONSUMER` | 主机名派生 | 租约拥有者稳定前缀 |
| `GM_OUTBOX_LEASE_SECONDS` | `30` | 单次投递租约 |
| `GM_OUTBOX_BATCH_SIZE` | `10` | 每次最多领取数量 |
| `GM_OUTBOX_RELAY_CONCURRENCY` | `8` | 跨群并发投递数 |
| `GM_OUTBOX_MAX_ATTEMPTS` | `5` | 最大投递尝试 |
| `GM_OUTBOX_RETRY_BASE_SECONDS` | `1` | 指数退避基数 |
| `GM_OUTBOX_RETRY_MAX_SECONDS` | `300` | 最大退避 |
| `GM_OUTBOX_POLL_INTERVAL_SECONDS` | `0.5` | 空队列轮询间隔 |
| `GM_IM_RELAY_WEBHOOK_URL` | 空 | 必填的 IM Adapter 地址 |
| `GM_IM_RELAY_BEARER_TOKEN` | 空 | Adapter 服务令牌 |
| `GM_IM_RELAY_TIMEOUT_SECONDS` | `15` | 单次 HTTP 超时 |
| `GM_IM_RELAY_HEADERS_JSON` | 空 | 额外静态请求头 JSON |

HTTP timeout 应小于 lease；Relay 会在长请求期间按租约的三分之一周期续租。

## 5. 运维 API

原子领取：

```http
POST /api/v1/outbox/claims
```

续租：

```http
POST /api/v1/outbox/{id}/lease/renew
```

成功确认：

```http
POST /api/v1/outbox/{id}/ack
```

失败与延迟重试：

```http
POST /api/v1/outbox/{id}/fail
```

死信人工重放：

```http
POST /api/v1/outbox/{id}/replay
```

生产环境应只允许 Relay 服务身份调用 claim、renew、ack、fail，只允许运维身份调用 replay。
