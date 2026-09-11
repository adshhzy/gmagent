# 自然语言建群第五阶段：紧凑协议、诊断与验收门禁

本阶段仅升级 `collaboration.group_formation`。专用异步入口、会话和计划 API、外部 JSON 保持兼容；不要求复制或升级主干通用意图识别模块。生产 IM 和 PostgreSQL 验收与模型离线质量验收分开，不可互相替代。

2026-09-06 验收状态：**v2 质量门禁未通过，仅供受控实验，默认保持 v1**。60 组各重复 3 次的真实模型评测中，整组通过率为 40.00%，首轮结构与业务契约验收率为 59.23%；独立服务实际推荐请求 P95 为 5.57 秒，性能通过。已发现 1 次越界选择错误修改会话状态，真实 IM/PostgreSQL 尚未验收。完整指标、已知问题与回归结果见[第五阶段验证报告](../reports/20260906_group_formation_stage5_validation.md)。以下能力描述不代表生产发布通过。

## 1. 模型协议与灰度

`GM_GROUP_FORMATION_LLM_PROTOCOL=v1|v2` 选择本模块的模型输出协议。默认仍为 `v1`；`v2` 用于显式灰度和受控评测，未达到质量及性能门禁前不默认切换。回退到 `v1` 不需迁移现有会话或重建计划。不要通过修改通用意图模型配置来启用本功能。

| 协议 | 首次请求 | 后续反馈 |
| --- | --- | --- |
| v1 | 兼容的完整语义分析 | 兼容的完整语义分析 |
| v2 | 目标、必需/可选能力、少量约束变更、至多 4 个简短 Agent 评估 | 本轮动作、置信度、稀疏变更、可选方案序号及简短回复 |

v2 反馈不重复输出完整 Brief、候选团队和长理由。标量字段使用 `set/keep`；列表使用 `add/remove/keep`；未出现的字段不变。`keep` 永远没有副作用：即使模型附带当前值，也统一忽略并归一为 `null`（标量）或 `[]`（列表），不会将附带值写入会话。反馈中的标量 `set` 只有在与已加载会话的对应字段完全相等时才作为重复信息舍弃；新值不能因为附带“照旧”证据而放行，仍需完整授权、数值与极性校验。字段名、值类型、范围、动作组合及当前消息证据均须经模块校验，内部再适配为既有会话操作。模型不能任意指定 JSON path，不能以自己的 `changedFields` 声明获得更改预算、权限或创建群的授权。

示例为内部模型输出，不是新的宿主 HTTP 请求体：

```json
{
  "action": "update",
  "confidence": 0.95,
  "changes": [{
    "kind": "scalar",
    "field": "constraints.maxAgents",
    "op": "set",
    "value": 4,
    "evidence": "最多四个 Agent"
  }],
  "selectionNumber": null,
  "response": null
}
```

模型证据还必须对应相关字段与操作。确定性权限、Agent 目录白名单、预算、人数、策略校验和已选版本确认仍是最后一道门禁。设计要求解释、等待、预览及不明确指代不自动选择或建群；含修改的确认不能跳过重新推荐。无法确定合法修改时应澄清，不猜测用户授权。当前仍有上述越界选择缺陷，以及部分合法修改被过度澄清的问题，不能将该设计要求视为已全面验收通过。

首次请求中的 Agent 评分仍是辅助信号：权限过滤、能力覆盖、真实可用性及组合排名由代码决定。辅助评分坏项可以丢弃并记录数量，不能由模型直接邀请 Agent。

## 2. 时延与诊断

结构化重试默认最多 1 次，所有模型尝试共享 `GM_GROUP_FORMATION_TOTAL_TIMEOUT_SECONDS`（默认 15 秒）的解释预算。首次受理仍在持久 Inbox 接收后立即返回 202，模型在后台运行。预算不是“用户看到卡片”的总时延承诺；排队、数据库、排名及投递需要另行观测。

`interpretationTrace` 新增兼容字段：

- `protocolVersion`：本次实际协议。
- `firstPassSchemaValid`：首个模型输出的 JSON 语法与核心 parser 是否整体成功，包含业务证据/动作契约检查，不是单独的 Provider JSON Schema 合规率；未观察到解析则为 `null`，不能算成功。
- `diagnosticCoverage`：实际模型尝试中，解析器得到观测的占比。
- `modelAttempts`：每次尝试的 schema 版本、解析是否发生、输出长度与 SHA-256、错误位置、失败类别、白名单校验路径、解析耗时以及可用的 finish reason / response ID。

新增解析诊断不保存完整用户消息、Prompt、模型原文或任意异常中的输入片段。JSON 经本地修复后可恢复业务结果，但不计为原始首轮结构化成功。Provider 没有提供的字段保持未知，不填造数值。

不同计时不能混用：

| 字段/观测 | 口径 |
| --- | --- |
| receipt `formationTimings.queueMs` | 首次受理到首个任务开始；重试任务不冒充单次排队耗时 |
| `latestAttemptMs` / `serverTotalMs` | 最近一次处理 / 首次受理至处理完成 |
| trace `stageLatencyMs` | 解释器、准备及推荐阶段；以实际存在的键为准 |
| outbox `formationTimings.outboxDeliveryMs` | Outbox 创建至 Adapter ACK；仅 delivered 时可得 |
| `cardDeliveryMs` | 服务端没有真实客户端回执，保持 null |
| 模拟器 `clientAcceptanceMs` | 浏览器发请求到拿到受理响应 |
| `clientRecommendationRenderMs` | 发请求至对应会话/推荐版本卡片进入 DOM 后两个动画帧 |
| `clientCardRenderMs` | 包括只读解释在内的卡片回填；只读响应的推荐生成计时为 null，不混入推荐性能样本 |

WebUI 发出 `gmagent:formation-card-rendered` CustomEvent，其 `detail` 包含 receipt ID、客户端三项计时、服务端计时及观测类型；同时写入卡片 `data-formation-timings` 便于测试。它是模拟器 DOM 观测，不证明真实 IM 已显示或用户已读。浏览器刷新后丢失的单调时钟不从 sessionStorage 重建，相应数值为 null。页面切群或推荐已被新版本替代时，不生成虚假的渲染样本。

重复 SSE 与轮询完成回执按 receipt ID 去重。新的只读回复即使不改变会话 revision，也会使旧卡片行缓存失效，保证只有最新消息持有可操作卡片。

## 3. 缓存与实时权限

新增有界静态能力摘要缓存。调用顺序为当前目录 → 实时权限过滤 → 本轮召回 → 摘要缓存 → 拼接动态状态。缓存不保存对话或 LLM 答案，不复用权限结论，不把旧候选加入当前列表。

目录版本及完整内容指纹共同控制失效；没有可信租户时，受限或租户内 Agent 不缓存。默认目录多数是租户可见条目，因此不能预先承诺显著的缓存提速。配置、租户边界和数据库测试详见[缓存与生产接入检查](group-formation-cache-and-production-readiness.md)。

## 4. 真实评测与门禁

自由表达套件按开发集和保留集隔离，分别 30 组多轮用例，默认每组重复 3 次。默认命令只加载开发集；保留集必须显式选择。配置锁记录非敏感配置及实现、Schema/Prompt、目录、数据集指纹，避免不同配置结果被混成同一实验。

验收同时关注整组通过率、三次全部通过率、语义变更准确率、显式约束保留、只读不变性、错误确认、首轮结构有效性与实际推荐请求 P95。质量门槛为 95% / 98% / 100% / 零错误确认 / 99% 首轮结构有效，性能目标为推荐请求 P95 ≤ 8 秒。门槛是待验证的目标，不是当前实测结果。

Mock、单组、单次或只跑开发集的结果不能标记为完整发布证据。8 秒 P95 只对生成/更新推荐的请求采样，不混入快速的解释或确定性确认来降低数字。真实 IM 和 PostgreSQL 还需另外验收。

### 4.1 数据集、执行命令与配置冻结

评测脚本为 `scripts/evaluate_group_formation.py`，完整口径见 [评测目录说明](../group_formation_eval/README.md)。数据集分别为：

- `group_formation_eval/live_replay_cases.json`：30 组自由表达开发集，`split=dev`。
- `group_formation_eval/blind_replay_cases.json`：30 组独立表达盲测集，`split=blind`。
- `group_formation_eval/replay_cases.json`：60 组确定性多轮回归，用于 Mock 本地验证，不是语义验收。

以下命令从仓库根目录执行。`.env` 仅在显式指定 `--env-file` 时加载，已有环境变量优先；报告和配置锁不记录 API Key。`--case-id` 可重复指定，`--limit` 按所选 split 截取用例。

```powershell
# 本地回归：只验证状态机、黄金前提和评测代码，不调用真实模型。
.venv\Scripts\python.exe scripts/evaluate_group_formation.py --multi-turn --force-mock --repeat 3 --concurrency 4 --output reports/group_formation_regression_mock.json

# 开发集 canary：单次小样本，不生成完整发布证据。
$env:GM_GROUP_FORMATION_LLM_PROTOCOL = "v2"
.venv\Scripts\python.exe scripts/evaluate_group_formation.py --env-file .env --semantic-suite --split dev --limit 3 --repeat 1 --progress --output reports/group_formation_semantic_canary.json

# 代码和配置稳定后，冻结配置并执行 60 组 × 3 次正式离线模型验收。
.venv\Scripts\python.exe scripts/evaluate_group_formation.py --env-file .env --semantic-suite --split all --repeat 3 --concurrency 4 --config-lock reports/group_formation_llm_acceptance.lock.json --gate release --progress --output reports/group_formation_semantic_60x3.json
```

`--semantic-suite` 默认只跑开发集、每组 3 次；盲测须显式选择 `--split blind` 或 `--split all`。开发完成后冻结实验，不将盲测失败用于同一版本的 Prompt 调参或修改黄金答案；下一轮修改需新实验版本和新的保留集。锁同时包含两份语义数据文件哈希，开发命令不会加载盲测题目内容。

`--concurrency` 默认为 1，设为 4 表示最多 4 个独立 case/repeat 同时运行；每个独立拥有 service、interpreter、provider circuit 和临时 SQLite。并发值属于冻结配置，不能把不同并发负载下的 P95 当作同一实验。所有数据存入临时目录，不写应用 `data/`；该命令不调用外部建群 Adapter。

`--config-lock` 在文件不存在时创建，存在时严格验证；模型、实际协议、Schema、模块实现、目录、数据集、deadline/retry/reasoning 等变更都会导致锁不匹配。输出 Token 上限未配置时记录 `null` 和 provider-default 状态，不虚构数值。运行结束还校验配置未漂移，运行期间修改模块实现会使门禁失败；文档修改不影响该指纹。

`--progress` 仅向 stderr 输出逐组 JSON 进度；stdout 和 `--output` 始终为完整报告 JSON。门禁失败仍会写报告，退出码为 1。`--gate quality`（默认）只根据当前范围的 `coreQualityPassed` 返回退出状态；`--gate performance` 同时要求质量与 8 秒性能达标；`--gate release` 才要求两份完整 30 组套件、至少三次重复、配置锁、实际模型调用、质量与性能全部通过。

报告中的 `repeatStability` 列出每组失败的 repeat、三次全过比例及结果一致性；`splitSummary` 独立约束开发/盲测的整组通过率，避免开发集稀释盲测失败。`measurements.firstPassStructured` 列出实际调用的 valid/invalid/unknown/observed；重试恢复不抹掉第一次失败，缺少解析观察不算通过。实际推荐生成 P95 以推荐 revision 变化为准；本应更新却失败或澄清的请求另列 `requested_recommendation_operation` P95，也须满足 8 秒，不混入实际生成分母。

完整离线证据字段为 `llmReleaseEvidencePassed`，`releaseEvidencePassed` 为兼容别名。`productionReadinessEvidence` 始终为 false，并由 `integrationValidation` 明示真实 IM、PostgreSQL 和队列/投递仍需另外验收。

## 5. 主干接入影响

仍推荐使用 `POST /api/v1/special-scenarios/group-formation/events`，不设置 `fallbackToCore=true`，未命中再交给宿主旧意图系统。后续自由表达继续发送消息事件，或调用 `/api/v1/group-formations/{sessionId}/dialogue`；不用把用户输入转换成卡片预设文案。

API 新增内容均为可选观测字段。迁移需同步整个 `gmagent/group_formation/` 模块、相关测试与评测脚本，不只复制 Prompt；宿主仍负责鉴权、真实目录、持久化、Worker、Outbox Adapter 与客户端渲染。

未提供具体 IM 平台、测试租户和独立 PostgreSQL 测试库时，只交付接入契约、只读 readiness 检查和显式跳过的 PG 契约测试。不得使用生产库代替测试库，或把 Mock 群创建当作真实平台成功。
