# 最新建群接入预检与 Mattermost 待接入项

2026-09-18。已更新本地联调工具并运行 GF-34 的真实模型 HTTP 链路；**尚未连接真实 Mattermost，不能把本报告当作 Mattermost 集成完成或用户端验收。**

## 当前范围

用户要求集成最新版并测真实 Mattermost。启动时最新提交为 `5b733041d944bbbd69ffcb21f8d173ac5efb878b`（GF-34），此前联调工具却固定 256 输出 token，未采用 GF-33 的默认 1024。本轮取消隐式覆盖，允许 `--max-output-tokens` 明确做预算对照；不修改业务模型、prompt、schema、编译或推荐。

本机此前 `60956` 页面是 `synthetic-im` 合成宿主。检查没有发现可用的真实 Mattermost 服务地址、专用测试频道、接入服务配置或已安装的 Docker/WSL Linux 环境；未更改系统环境或部署生产服务。已向用户请求真实服务地址、接入代码目录及专用测试频道，访问凭据应通过本机配置提供，不能发到报告或对话中。

可完成的本地链路：合成宿主 HTTP → 新版 events → 持久 inbox/worker → 小解析 → 真实推荐 → SQLite 草稿/outbox → 独立 HTTP 投递 → 宿主保存。没有生产 Kafka/semantic-schedule、Mattermost post/WebSocket 或实际客户端渲染样本；没有真实建群/邀请。正式测试两个进程已停止。

## 版本隔离与可观测性

首批预检期间发现共享交付目录正在增加未提交的生命周期提示。该批运行源文件 hash 与纯 GF-34 不一致，保留 [首次记录](../reports/20260918_latest_im_preflight_live.json)，但不用于 GF-34 结论，也不提交其他工作的提示词修改。

工具现在在启动时解析 HEAD，使用 `git archive` 固定业务模块源码，后台进程从独立的只读用途快照导入，避免运行中 prompt 修改混入。只读取原 checkout，不修改或重启其他工作。manifest 记录固定提交、工具 hash；后台 health 记录实际产品源文件 hash、预算、时限和协议。此次正式值为 **1024 / 3 秒 / legacy**。

增加观察：小解析和推荐输出校验、草稿事务、worker 处理；汇总保存 receipt 排队/处理时长与每次模型调用阶段、实际 token 和 finish reason。所有计时包装原样返回结果和异常，不改变模型决策。provider、parser、recommendation、worker 是嵌套 span，不可累加为总耗时。重复消息按独立时间窗归属，不能借用第一次的模型计数。

## 固定 GF-34 的实测

15 轮业务输入 + 1 次原消息重放；真实官方 `deepseek-v4-flash`，合成名录、隔离 SQLite，连续请求消费真实前轮状态。正式 [逐请求与阶段证据 v2](../reports/20260918_latest_im_frozen_live_v2.json) 由原始记录只读汇总，v1 保留。无独立盲测金标，语义准确率未知。

| 指标 | 本轮结果 |
| --- | --- |
| 接口受理 P50 / 样本最大 | 15.8 / 26.6 ms |
| worker 排队 | 6–12 ms |
| 小解析 provider 调用 | 9 次；P50 0.988 s，最大 1.162 s |
| 推荐 provider 调用 | 6 次；P50 2.799 s，最大 4.211 s |
| 输出校验 | 小解析 0/9 抛结构错误；推荐 1/6 抛结构错误，之后重试成功通过结构校验 |
| 截断 | 本轮 15 次 provider 返回均非 length；不代表语义正确 |
| 小解析 / 推荐校验最大 | 0.095 / 0.196 ms |
| 草稿事务 | 1.297–49.939 ms，包含事务内执行及保存 |
| 真人首卡下行至本地宿主 | 64.5 ms；未测真实客户端显示 |
| 简单添加成员、改名、查询 | 客户端观测约 0.10–0.20 s；部分保留此前推荐失败状态 |
| 推荐状态为 recommended 的卡片 | 1 条，本地宿主收到时 4.301 s；单样本无法估计稳定 P95 |
| 全部响应 P50 / 最大 | 1.084 / 7.449 s，包含澄清及不完整推荐，不能当成功首卡成绩 |

模型用量：15 次 HTTP 200，已知输入 27448、输出 7363 tokens，usage 缺失 0。首次混入未提交提示的预检另有 17 次调用、输入 32618、输出 9500；两批合计 32 次，不能混合计算版本质量。

`first-1` 推荐卡片：排队 6 ms，小解析模型 HTTP 988 ms、解释阶段共 1055 ms；推荐模型 HTTP 3121 ms、推荐桥接阶段共 3160 ms；草稿事务 4.8 ms；服务受理至完成 4264 ms；本地宿主收到卡片距提交 4301 ms，客户端轮询看到结果 4352 ms。服务完成到宿主收到的差值还包括计时边界、轮询和独立投递，不等于纯网络 RTT。

`mixed-3` 修改用途：先走确定性编辑，再进入推荐。首次推荐模型 4211 ms 后结构校验失败，第二次模型 2785 ms 后结构校验通过，推荐桥接共 7248 ms，草稿事务 49.9 ms，响应共 7449 ms；最终 `insufficient_coverage`，不能算完整推荐成功。新版后级仍存在结构重试，不能只看小解析的零重试配置。

首次相同请求三次中两次没有建立草稿；两条复杂首次请求也停留在澄清。连续流程中的推荐拒绝继续显示在后续卡片中，不将其当成本轮新增失败或恢复成功。15 轮虽都 handled，也只有一轮返回 recommended 状态；另三轮携带 insufficient_coverage 的推荐（包括已有结果的继承）。所有 11 条有草稿的非重复结果均核对持久状态一致，但持久化一致不等于模型语义正确。

## 交互体验判断

暂不能验收完整 Agent 建群体验：一方面成功样本太少、首次语义失败仍频繁；另一方面后级重试能把等待推到 7 秒以上。提高预算解决了本批截断，未解决遗漏 start、协议/引用错误及推荐能力覆盖不足。

作为下一轮工程验收的暂定目标（不是行业标准或用户已确认的 SLA）：受理/可见处理中反馈 P95 ≤300 ms；简单名单编辑 P95 ≤1 s；完整推荐首卡 P95 ≤5 s，同时单列成功率、澄清和错误率。当前本地受理与简单动作有较大余量，但受理快并不保证 Mattermost 用户能立即看到反馈；一条 4.30 秒推荐不足以证明推荐门槛达标。

真实 Mattermost 必须补齐以下同一 post/trace 的时间戳：用户发送、平台确认入库、接入服务收到事件、gmagent 受理、worker 开始、每次模型开始/结束、输出校验、草稿/outbox 提交、投递到 Mattermost、客户端收到消息、卡片实际展示。跨主机差值需确认时钟偏差；只有发送 API 回执而没有展示观测时，应报告“平台收妥”，不能称“用户看到”。

确定环境后仍需在专用频道重复首次 Agent/真人/混合请求、真实续聊、重复事件、冷启动和并发场景。接入必须统一新版草稿入口，不按用户用词切回旧版；失败、澄清、unhandled 和通用意图耗时分别统计。当前没有真实 Mattermost 耗时数值可填。

## 检查与复现

- 首次相关测试 41 passed；新增源码快照测试后 41 passed / 1 failed。失败是原有 30ms 调度敏感的 `test_wait_retains_receipt_without_reposting_on_timeout`，孤立复跑 1 passed；未改该测试。最终本轮新增测试 6 passed。
- 冻结门禁 201/220，`noRegressions=false`、`allSuitesPassed=false`；suites 与既有 `20260917_local_im_gate.json` 完全相同，没有把历史失败标成通过。
- 本轮新增/修改仅限本地联调工具、相关测试、此文档及脱敏证据。既有未提交 `participant_operations.py` 修改不在提交范围。没有更新冻结数据、私有 env 或数据库。

```powershell
python scripts/run_group_formation_im_benchmark.py --out D:\dev\MAOS\gmagent-rollingfruit-audit-20260916\CHOOSE_NEW_DIRECTORY --env-file D:\dev\MAOS\gmagent\.env
python scripts/summarize_group_formation_im_benchmark.py D:\dev\MAOS\gmagent-rollingfruit-audit-20260916\CHOOSE_NEW_DIRECTORY --output reports\CHOOSE_NEW_REPORT.json
```

以上仍是本地合成宿主预检。真实 Mattermost 接入与测试因目标环境信息缺失尚未完成。
