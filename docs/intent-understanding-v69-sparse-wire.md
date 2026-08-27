# GM Agent V6.9 稀疏 Wire

## 目标与边界

V6.9 不创建第三套意图引擎，也不改变持久化领域合同。运行时仍以 V6.5 的
`SemanticObservation`、`ActionDecision`、`TaskDelta` 和 `ActionPlan` 为唯一合同；
V6.9 只缩减 LLM Provider 需要生成的传输字段，降低输出 Token、首字延迟和结构化失败率。

核心边界是：

- LLM 仍负责所有自然语言语义、工作归属、任务事实、协作时机和执行动作判断。
- 投影器只补充请求中已知的当前消息 ID、默认 evidence、稳定 proposal ID、兼容诊断值和空摘要。
- Validator 可以接受或驳回合同，但不得把一种 LLM 动作改成另一种动作。
- V6.9 Wire 可以独立回退到 6.5 rich wire，不迁移数据库、不改变历史状态。

## 调用链

```mermaid
flowchart LR
    M[IM 微批] --> S[Semantic Wire Runtime]
    S --> SS[V6.9 Sparse Semantic Schema]
    SS --> L1[Semantic Observer LLM]
    L1 --> SP[Schema 校验与逐消息解析]
    SP --> P1[确定性领域投影]
    P1 --> O[SemanticObservation V6.5]
    O --> G{Action Gate}
    G -->|需要动作判断| AS[V6.9 Sparse Action Schema]
    AS --> L2[Action Arbiter LLM]
    L2 --> P2[确定性动作投影]
    P2 --> D[ActionDecision V6.5]
    D --> C[有限合同校验与 Compiler]
```

## 稀疏字段设计

Semantic Wire 删除每个事实中重复出现的当前消息 evidence、`operation=propose_update`、
可由链接类型确定的 `work_relation`、冲突键、空 reason/summary 和诊断 reason codes。
`field_ops` 保留 `field / operation / value / semantic_key / target_fact_ids`，因此 LLM 对
“写什么、覆盖什么、删除什么”的语义权力没有变化。

Action Wire 保留：

- Participation：`disposition / basis / human_coverage / silence_risk / interruption_cost`；
- Readiness：逐 Delta 的 `status / collaboration_state / gaps`；
- Interaction：动作、用途、时机、目标、关联 Delta、Agent 和真实回复草稿；
- Execution：动作、关联 Delta、Agent、效果级别和指令。

其中 `silence_risk` 与 `interruption_cost` 仍由模型输出。它们是主动协作中“漏掉帮助”与
“打扰群聊”的真实语义权衡，不属于可从最终动作倒推的镜像字段。

## 模块职责

| 模块 | 职责 |
|---|---|
| `wire_version.py` | Provider wire 版本开关，不控制领域版本 |
| `semantic_wire_runtime.py` | 选择 Schema、Prompt、Parser 和输出预算 |
| `semantic_wire_schema_v69.py` | 构造动态、身份受限的稀疏 Semantic Schema |
| `semantic_wire_v69.py` | JSON 解析、逐消息验证和局部失败隔离 |
| `semantic_wire_projection_v69.py` | 将稀疏结果无损映射到 V6.5 领域合同 |
| `semantic_provider_payload_v692.py` | 生成稳定前缀优先、去重的 V6.9.2 Semantic Provider 输入视图 |
| `action_wire_v69.py` | 复用既有动作能力裁剪，再生成稀疏 Action Schema 与投影 |
| `action_payload_builder.py` | 构造供内部校验与回退使用的完整 Action 上下文 |
| `action_provider_payload_v691.py` | 为 Provider 生成稳定前缀优先、去重的 V6.9.1 Action 输入视图 |
| `collaboration_context.py` | 投影每个 Delta 的人类/Agent 执行覆盖类型事实，不选择动作 |
| `output_budget.py` | 按消息数或 Delta 数提供保守输出上限 |
| `observation_evidence.py` | 统一新旧 Wire 的 evidence 边界校验 |

架构测试为这些文件设置代码量上限，防止 Wire、Parser 或 Provider Adapter 再次长成全能模块。

## 配置与回退

默认：

```dotenv
GM_AGENT_SEMANTIC_WIRE_VERSION=6.9
GM_AGENT_ACTION_WIRE_VERSION=6.9
```

只回退 Semantic 或 Action Wire：

```dotenv
GM_AGENT_SEMANTIC_WIRE_VERSION=6.5
GM_AGENT_ACTION_WIRE_VERSION=6.5
```

输出上限通常无需配置。需要为特殊模型调整时使用：

```dotenv
GM_AGENT_SEMANTIC_MAX_OUTPUT_TOKENS=
GM_AGENT_ACTION_MAX_OUTPUT_TOKENS=
```

默认 Semantic 预算随消息数增长，Action 预算随 Delta 数增长，并设置总上限。每次调用元数据
会记录 `semantic_wire_version` 或 `action_wire_version`、`max_output_tokens`、实际 usage、重试次数
和首轮/有界结构化成功状态。失败后重试产生的 Token 也计入总 usage。

## V6.9.1 输入缓存布局

Provider Prompt 按“稳定在前、变动在后”排列。System Prompt 和 Schema 保持稳定；Action 用户 JSON
先放全局策略、群成员目录、可信事实和工作索引，再放 Semantic Observation，当前消息与重试反馈放在最后。
Provider 视图不再重复传输已可从 work items/typed facts 获得的证据、诊断镜像和空默认值。

完整 payload 仍保留在进程内，Schema Scope、Validator 和 Compiler 使用它；只有发往 LLM 的视图被压缩，
因此这不是语义裁剪或规则改动。缓存应优先观察 `cache_read_tokens / input_tokens` 的 Token 加权命中率；
`cache_request_hit_rate` 只表示请求命中了任意前缀，不能单独用于成本判断。报告同时记录 `cache_miss_tokens`、
telemetry coverage 和分阶段 Prompt 大小，以区分“真正减少计费 Token”与“仅有部分请求命中”。

## 验证基线

DeepSeek 官方 `deepseek-v4-flash` 的同例 A/B 中，V6.9 与 rich wire 得分一致，输出 Token
下降约 33%。六个代表性核心场景与 V6.8 历史运行对比，输出 Token 下降约 38%，结构化有界
成功率从 97.7% 提升到 100%，P50/P95 分别下降约 35%/41%。旧报告没有累计失败结构化
尝试的 Token，因此旧版本成本是偏低估计，V6.9 起已修正该观测口径。

V6.9.1 的 DeepSeek 官方 Full95 为 87.0 分，必需协作 64/67，介入精度 93.85%，Action 有界结构化
成功率 99.41%。Token 加权缓存命中率为 85.10%，相对 V6.9 Full95 的 82.91% 提升 2.20 个百分点，
缓存未命中 Token 下降 12.77%。详见 `reports/20260827_v691_collaboration_cache.md`。

## V6.9.2 Semantic 输入与输出瘦身

V6.9.2 将 V6.9.1 已在 Action 阶段验证过的“内部完整合同 / Provider 精简视图”边界扩展到 Semantic：

- 进程内完整 payload 继续供身份 Scope、Schema、Validator 和领域投影使用；发给模型的 JSON 才做稳定排序、空值清理和工作索引去重。
- Provider 输入按照策略与外部事实、群成员、工作项、历史、当前微批、重试反馈排列；重试信息固定在末尾，避免破坏正常请求的缓存前缀。
- Wire 用 `message_index` 代替长消息 ID，并由投影器从权威输入恢复真实 ID；顶层不再要求模型重复 `schema_version`。
- `field_ops` 只传 `field / operation / value`；`semantic_key=field`、空 `target_fact_ids`、当前消息 evidence 和技术冲突键由确定性投影恢复。
- V6.5 rich 与 V6.9 sparse 共用语义政策，但拥有独立输出协议；契约修订提示只在真实重试时追加。
- Semantic/Action 默认输出上限分别收紧为 `1536 + 768 × 消息数`（上限 9600）与
  `1024 + 384 × max(1, Delta 数)`（上限 2400）。

DeepSeek 的 strict tool Schema 要求对象的 `required` 必须覆盖全部 `properties`。因此 V6.9.2 没有通过
“把空数组字段改成 optional”继续压缩，否则 Provider 会直接返回 HTTP 400；可靠性优先于极限省 Token。

最终 Full95 实测相对 V6.9.1：输入 Token -2.67%，输出 Token -10.96%，缓存未命中 Token -20.49%，
P50/P95 -10.35%/-11.28%；95/95 有效，Action 有界成功率 99.44%。但平均分 86.8、必需机会 64/67、
介入精度 90.91%，未通过 V6.9.1 的主动协作发布门禁，故当前定位为实验候选，不替代 V6.9.1 阶段基线。
详见 `reports/20260827_v692_semantic_sparse_wire.md`。

## V6.9.3 短键实验与发布结论

V6.9.3 试验了 Provider Wire 的短键别名，并保持 V6.5 领域模型、数据库/API 合同和确定性校验不变。
新增模块均被限制在传输边界：`compact_wire_schema.py` 只改 Schema 键，
`semantic_wire_codec_v693.py` / `action_wire_codec_v693.py` 只做无损编解码，
`semantic_work_ref_v693.py` 把 `link_type + link_id` 合成原子 `work_ref`，防止类型与 ID 交叉组合。

DeepSeek 官方 Full95 揭示了关键边界：确定性 Codec 虽然无损，但 LLM 并不把字段名当作纯序列化噪声。
全单字母 Semantic+Action Wire 造成动作行为和身份选择退化；恢复可读 Action、引入原子 work_ref 后，
输出 Token 相对 V6.9.2 下降 14.36%、P50 下降 6.29%，但 95 例只有 92 个有效模型运行，
必需机会命中从 64/67 降为 55/64，介入精度从 90.91% 降为 88.33%，P95 上升 12.37%。
13 例 `post_dispatch_lifecycle` 仍为 119/140（85.0%），说明主要退化位于上游 Semantic 事实理解，
不是持久执行生命周期投影。

因此 V6.9.3 未通过发布门禁，默认值继续为：

```dotenv
GM_AGENT_SEMANTIC_WIRE_VERSION=6.9
GM_AGENT_ACTION_WIRE_VERSION=6.9
```

仅在实验环境显式开启 Semantic 短键；Action 短键需另行显式开启：

```dotenv
GM_AGENT_SEMANTIC_WIRE_VERSION=6.9.3
GM_AGENT_ACTION_WIRE_VERSION=6.9.3
```

下一轮不再全面缩短语义字段名，而应保留 `event_type/work_ref/formation_signal/commitment_evidence`
等可读决策骨架，只压缩可机械恢复的值、重复 ID 和确定性静默结果。完整数据与失败分析见
`reports/20260827_v693_compact_wire_experiment.md`。
