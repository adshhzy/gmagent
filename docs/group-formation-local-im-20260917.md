# 新版建群本地 IM 联调与真实模型结果（2026-09-17）

本轮完成本地接入实验环境，未达到新版 Agent 推荐验收标准。用户明确选择本地构建，使用本地已有凭据调用官方 `deepseek-v4-flash`。没有修改自然语言解析、推荐决策、通用意图或冻结金标。

## 可运行交付

链路：浏览器/合成 IM 请求 → 本地宿主 HTTP → 新版 events → 持久 inbox/worker → 小操作解析 → 真实 Agent 推荐 → 草稿 SQLite → outbox claim → 独立 HTTP 投递 → 宿主 SQLite → ack → 浏览器渲染确认。

- `gmagent/group_formation/im_client.py`：宿主可复用的 HTTP 客户端；异步 receipt 恢复、明确终态分类、成员查询/编辑。不自动重发业务 POST，不把超时、失败、缺失结果当作 unhandled。通用意图调度由宿主持久化去重后执行一次，不返回同事的旧建群分支。
- `scripts/group_formation_local_lab.py`：本地宿主、两个真实 worker、官方模型逐次计时、独立下行投递和持久消息/回执/平台消息引用。仅使用合成名录和 loopback。
- `web/participant-im-card.mjs`、`web/participant-im-lab.html`：统一 participant 卡片，保留人/Agent、群名/用途、目标/上限、待办区别；旧 revision 不回滚，同 revision 的新查询可以更新；支持回复卡片、真人/Agent 手动编辑、恢复本群历史卡片。
- `scripts/run_group_formation_im_benchmark.py`：创建隔离数据库和端口、运行连续用例、直接读取实际持久草稿、可启动同事旧分支对照；退出清理自己启动的子进程。
- `scripts/summarize_group_formation_im_benchmark.py`：分开统计已受理、所有响应、卡片、成功推荐和浏览器渲染；没有有效推荐样本时成功首卡 P95 为 null。

不是 Kafka、线上 semantic-schedule 或线上 IM 平台验收。旧版对照计时边界为旧 v2 HTTP 返回，新版计时包含本地宿主和投递；旧版没有浏览器渲染数据。两者使用同一官方模型、相同输入与合成身份/能力目录，不能据此宣称完整线上 A/B。

宿主实验为单个合成用户，网络只监听 127.0.0.1；不应直接上线。生产接入仍需 BFF 对象级权限、宿主版本选择和通用回落的持久幂等；真实 IM 创建执行器未实现，production 策略禁止 Mock 创建冒充成功。

## 运行

在交付 worktree 根目录运行，`--out` 必须是不存在的新目录，历史证据不覆盖。

```powershell
& 'D:\dev\MAOS\gmagent\.venv\Scripts\python.exe' -X utf8 scripts/run_group_formation_im_benchmark.py `
  --out 'D:\dev\MAOS\group-formation-local-new-run' `
  --env-file 'D:\dev\MAOS\gmagent\.env' `
  --legacy-checkout 'D:\dev\MAOS\gmagent-rollingfruit'
```

浏览器手动联调用 `--serve`，不传 `--legacy-checkout`。终端打印本次随机端口。停止方式：Ctrl+C，或在本次输出根目录创建名为 `stop` 的文件；只关闭本轮启动的服务。`--supplemental` 运行额外的四轮诊断，独立留档。

密钥只从指定本地 env 文件读取 `DEEPSEEK_API_KEY`，或读取已有进程环境；只在子进程内存使用。日志不记录请求头、密钥或 reasoning 内容。官方出站目的地限定 `https://api.deepseek.com`，同步外部业务调用阻断。Agent 推荐目录由相同合成名录建立，限定测试租户与平台。

默认：小解析 256 tokens；不改模型/提示词/重试策略；两个 worker，debounce=0，单业务 worker attempt。推荐仍使用模块原有总预算和协议。此配置用于分解服务时延，不能直接推断线上排队时间。

## 正式实测结果

产品源码固定 `b8218c8f`，同事旧分支 `2a39db40`。主证据：[真实 HTTP 汇总 v2](../reports/20260917_local_im_live_v2.json)，补充：[诊断汇总](../reports/20260917_local_im_diagnostic.json)。均为开发诊断小样本，不是盲测准确率。汇总 v2 将缺少请求时间窗的历史重复请求模型次数改为未知，原汇总保留；新采集器记录时间窗，不再从 duplicate 标志推断零调用。

| 指标 | 正式样本结果 |
| --- | --- |
| 新版业务输入 | 15 轮连续/首次请求 + 1 次原消息重放 |
| handled / unhandled | 10 / 5；这不是正确率 |
| 有草稿卡片的轮次 | 3（另有 1 次相同消息重放） |
| 含成功 Agent 推荐的轮次 | 0；成功 Agent 首卡时延无样本 |
| 已受理 P50 / 样本 P95 | 15.5 / 46.4 ms |
| 所有响应 P50 / 最大值 | 1.227 / 5.090 s，含错误/澄清，不能当成功首卡 |
| 新版 provider 请求 | 11 次，均 HTTP 200；其中 2 次输出 length 截断 |
| 正式新版 tokens | input 17,087 / output 3,607，usage 缺失 0 次 |
| 相同五条首次输入的旧版 v2 返回 | 3.565–8.463 s；HTTP 200 不代表语义正确 |

真人首卡、增加/移除成员和改名能够通过本地链路完成；业务状态在后端数据库校验。Agent 推荐不能验收，不能声称比旧版更快或更准确。

最终浏览器验收：[持久状态与实际渲染证据](../reports/20260917_local_im_browser.json)。真人首卡提交至渲染 174 ms；卡片移除何嘉后 revision=2，再自然语言“拉上何嘉”恢复为 revision=3，用途保持“分析销售数据”，刷新后恢复到第 3 版。此三轮走确定性路径，不是模型时延成绩。

### 定位到的问题

1. **首次小解析遗漏 start。** 原句“帮我建个Agent群，用来调研数据库迁移方案，推荐两个Agent”在部分重复运行中只输出 purpose/count/recommend，没有 `control/start`。无前轮草稿时编译不能自行补动作，返回“请引用对应建群卡片”类澄清，没有建立草稿。随后“拉上韩舟”“改群名”出现 unhandled。这是实测连续状态导致的失败，不能逐轮按金标补草稿掩盖。
2. **复杂首次请求触及 256 token 上限。** 正式两条复杂请求记录 `finish_reason=length`。1 秒多结束的是澄清，不是成功推荐。后续应独立验证小解析协议/提示和输出预算，不从截断提案补业务动作。
3. **第二阶段推荐仍有独立决策失败。** 补充运行确认 `unknown_model_reference`（例如输出目录不存在的 `general_execution`）和 `llm_constraint_conflicts_with_explicit_source`。前级确定的目标/上限被传入推荐服务，第二模型仍可能给出冲突约束。应检查真实传入的有效约束，而不是只看卡片默认上限；不允许后处理改写模型来提高通过率。
4. **接入要求：IM members 不会自动变成新版 Agent 目录。** 初次试跑沿用了旧版“空目录 + 事件 members”配置，导致新版推荐目录为空；已修正实验配置，旧结果保留。正式结果已经使用非空合成目录，仍存在以上失败，不能全部归咎于目录。
5. **本轮修复的 UI 问题。** 同步 actions 返回的是直接 result，异步 events 返回 receipt；来源群字段层级不同。最初手动移除已落库但 UI 报 scope mismatch，现统一读取两个协议的来源群，并补测试。没有更改语义提案。

主运行没有生产消息、真实通讯录、外部建群/邀请；未重现线上十几秒，不能据此排除生产排队或模型拥塞。

## 离线验证与已知失败

- 新增 HTTP 客户端测试：15 passed，包含真实持久前轮 Agent→加真人、重复 receipt、手动编辑幂等、旧 revision 409、失败不回落。
- 前端相关测试：28 passed，包含旧卡片、同 revision 查询、来源群隔离、同步编辑响应和转义。
- 相关 pytest：103 passed / 5 failed。单独重跑原有两份测试文件：23 passed / 同样 5 failed。原有业务代码未改。
- 冻结门禁：`noRegressions=false`、`allSuitesPassed=false`。三个旧集 201/220 轮严格通过；16 个相对冻结基线的问题、3 个已知失败，另有 2 个不支持场景。`suites` 与此前 `20260916_gf32_gate_v2final.json` 完全相同，既有失败没有标成通过或更新基线。

五个 pytest 失败：`test_strict_target_requires_explicit_alignment_and_preserves_hard_caps`、`test_legacy_recovery_requires_scoped_source_evidence[True-False]`、`test_manual_edit_does_not_relax_hard_agent_limit`、`test_llm_cannot_convert_semantic_choice_into_creation_authority`、`test_parser_timeout_is_uncertain_not_a_proof_of_unrelated_chat`。详见本轮 XML 证据；同步交付不代表验收通过。

本轮依次保留启动失败 v1、空目录试跑 v2、目录修正后的正式 v3、额外诊断 v4 和浏览器演示目录，位于 `D:\dev\MAOS\gmagent-rollingfruit-audit-20260916`。数据库、密钥、完整运行日志不进入 Git。v2+v3+v4 合计 45 次模型请求，已知 input 82,629 / output 27,734 tokens；浏览器演示独立记录，不混入主样本。

下一步应先解决首轮 start/输出截断、推荐阶段的协议和约束一致性，并在相同持久会话测试上取得成功推荐，再扩大样本与并发测试。当前没有可用于承诺成功首卡 SLA 的 Agent 样本。
