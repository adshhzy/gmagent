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
