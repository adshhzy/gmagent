# N1 窄入口：真实评测中止报告

本轮没有形成可比较的模型结果。计划每臂 12 个完整案例、46 条消息、一次回放；实际只发出 OFF 第一案例“帮我写一首诗”的第 1 个物理请求，5 分钟内没有收到完整响应，按约定中止。N1 完全未调用。不能据此宣称模型提升、退化或验收通过。

## 实际完成量

| 项目 | 本轮实际 |
|---|---|
| OFF / N1 完整案例 | 0 / 0 |
| 物理 POST / 收到完整响应 | 1 / 0 |
| N1 物理请求 | 0 |
| 实际 input/output/total tokens | 未知 |
| 供应商端费用 | 未知，取消本地进程不保证供应商未计费 |
| 39,242 tokens | 仅预算预留，不是实耗 |
| 严格分、公开动作、任务效果、P50/P90、cache 命中 | 不可测，不填 0，不用历史补齐 |

官方 balance 预检在 03:17:07 成功；worker PID20264 在 03:17:05 启动。03:22:08 确认已过约定的 5 分钟且仍仅一个待返回请求，先保存 `pending_cancel.json`，再核验该 PID 的完整命令确属本次 OFF 测评，随后仅停止该专属进程。已确认 PID20264 消失、原会话 exit 1、无其他 Python narrow run-one worker。没有重启或停止服务，没有自动重跑、追加 N1 或扩大调用。

## 冻结和证据边界

- Runtime commit：`65c78553ec7af72e93663c18ef738cf4ba0eda0a`，基于 `fb1451c1ecf4270c7d9c849205a56a458d9febad`。
- Runtime 前后 SHA256 均为 `180c7d41be09ef57d5e394397619e7f785b5d86c8b24c28946017b5f13e541be`，生产源代码未变。
- 冻结 bundle SHA256：`eb7387ec88499dd3a69b884800782e6fb8e822765a381ba665fba9079469a313`。独立评分版本仍为 2.19/contracts 2.9，但本轮没有可评分的完整案例。
- 原始输入、完整配置、runtime source manifest、pending 状态和 ledger 均保留于 `evaluation_runs_narrow_20260915`。共享 ledger 保留 1 次请求及 39,242 预留，`stop_reason=manual_first_post_5minute_deadline`，不会误把未知用量当 0。
- 原评测器在 `await` 结束后的 `finally` 才保存原始 request body；强制终止时未落下该原始 body，也没有 response。冻结输入不是“已捕获的原始请求”。这是已披露的观测缺口，后续脚本修复不补造该证据。
- 历史 V696 同 12 例离线重评分另存 `NARROW_20260915_historical_same12.json`；绝不将它充当本轮 OFF 或拼入本轮分母。

## 仅评测脚本的离线修复

原 HTTP read timeout 为 90 秒的空闲超时，不是端到端总时限；长连接/分块 keepalive 可能让请求持续更久，但没有证据确认本次具体供应商原因。观察到连接经原有本机代理 127.0.0.1:7897，未更改代理。

评测脚本现为 OFF/N1 统一设置每 POST 180 秒绝对 deadline（包括读取完整 response），在等待前写 `pending_request.jsonl` 保存真实请求 body/sequence/hash，不记录 headers。超时、取消、传输错误后保留预算预留并熔断后续网络请求；后续异常案例也不得自动扩量。

`py_compile` 和 8 项离线预算/超时测试通过，0 网络请求、0 LLM 调用。修复后的脚本尚未付费重跑。修改前 git 源 SHA256 为 `d0d96b08d63d583307cec9094ae1218870835694a02182ed028dfd97638f4dc7`，修复后工作区文件 SHA256 为 `21c0c98e7c4e449763b91525bb2044c5787ad12e30389d2736a089deeb417630`。

主任务最终离线门禁为 **593 passed / 95 skipped**，其中 Core SQLite/Outbox/追问边界检查使用 stub；不是 LLM 准确率、外部 Agent 完成率或真实 IM 验收。
