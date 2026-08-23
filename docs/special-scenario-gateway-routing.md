# SpecialScenarioGateway 统一前置路由设计与接入说明

`SpecialScenarioGateway` 是主 IM 消息进入通用意图识别之前的轻量分支入口。它只回答一个问题：
“这条消息是否应由某个已安装的特殊场景模块独占处理？”它不做通用任务拆解，也不取代固定 SOP 的
持久化执行系统。

当前注册模块：

| `scenarioType` | 模块 | 状态所有者 | 命中后的执行方式 |
| --- | --- | --- | --- |
| `collaboration.group_formation` | 自然语言 Agent 建群 | `GroupFormationService` | 专用推荐、反馈和建群 Saga |
| `meeting.daily_standup` | 项目晨会 | `ScenarioService` | 固定 SOP 生成并持久化 MAOS DAG |
| `report.daily_project_status` | 项目日报 | `ScenarioService` | 固定 SOP 生成并持久化 MAOS DAG |
| `report.weekly_project_status` | 项目周报 | `ScenarioService` | 固定 SOP 生成并持久化 MAOS DAG |

## 1. 总体流程

```mermaid
flowchart LR
    IM["IMMessageEvent"] --> Batch["微批纯规则预检"]
    Batch --> Gateway["SpecialScenarioGateway"]
    Gateway --> Precheck["所有模块只读 precheck"]
    Precheck -->|"强规则命中"| Arbitrate["确定性仲裁"]
    Precheck -->|"只有弱候选"| Compact["最多 1 个小 Prompt 精判"]
    Compact --> Arbitrate
    Arbitrate -->|"唯一胜者"| Winner["仅胜者 handle"]
    Arbitrate -->|"同强度冲突"| Clarify["澄清且零副作用"]
    Arbitrate -->|"无候选"| Intent["现有通用意图识别"]
    Winner --> Formation["建群专用状态机"]
    Winner --> SOP["Scenario Service 固定 SOP"]
    SOP --> Dispatcher["Task Dispatcher"]
    Dispatcher --> Execution["持久化 Execution Core"]
    Execution --> Dispatcher
    Dispatcher -->|"execution-events"| SOP
    Dispatcher --> IM["主 IM Outbox"]
```

硬约束：

- `precheck` 和 `refine` 只产生 `ScenarioClaim`，不得写状态或调用外部执行接口；
- 只有仲裁胜出的一个模块可以执行副作用；
- `dispatch_async()` 返回 `None` 是进入通用意图识别的唯一条件；
- 澄清、权限拒绝、参数缺失、下游失败都属于已处理结果，不能回落通用意图；
- 同一消息不能既启动特殊场景，又被通用意图链路生成 Task/Goal。

## 2. 低成本判定策略

### 2.1 第一层：零 LLM 规则

网关对所有模块执行便宜的本地规则：发送者类型、附件、显式动词、场景词、否定、询问、假设、引述、
reply/session 关联和建群反馈格式。明确的“现在发起屏幕项目晨会”“每天 18 点生成屏幕项目日报”直接
成为 `ready` claim，不调用触发 LLM。

“晨会几点开？”“今天不要开晨会”“如果以后开周报……”不会成为特殊场景 claim，而是原样进入通用
意图链路。存在活跃建群会话本身也不是 claim；只有明确 reply/session 关联或能被窄规则解释的建群反馈
才会被建群模块接收。

### 2.2 第二层：最多一个紧凑语义精判

只有规则判为窄语义候选、且当前没有任何强 claim 时才允许精判。默认每条消息最多精判一个候选，硬上限
为两个。晨会/日报/周报共用 `CompactStatusTriggerInterpreter`，输入只包含：

- 当前消息，截断至 2,000 字符；
- 候选 `scenarioType` 和动作；
- 最多 8 个可信项目显示名；
- 当前时区；
- 严格输出 Schema 和简短路由说明。

它不读取完整聊天历史、任务图、Agent 描述、SOP 内容或通用 Intent Prompt；`retry_limit=0`，低推理强度，
默认置信度阈值为 `0.86`。LLM 只能确认或否决候选并抽取原文参数，不能发明项目或启动执行。

自然语言建群继续使用自己的结构化解释器，因为它需要解析团队能力和人数。强建群请求是否进行 LLM 丰富
可用独立开关控制；确定性建群规则仍是失败回退基线。

### 2.3 第三层：确定性仲裁

claim 按以下顺序排序：关联强度、模块优先级、置信度、规则分。强度从低到高为：

```text
semantic_candidate < deterministic_feedback < explicit_action
                   < correlated_session < signed_action
```

前两名同强度、同优先级且分差不超过 `0.05` 时，网关只返回场景选择澄清，不执行任何候选模块。该策略
防止“帮我建个 Agent 群并发起晨会”同时建群并创建晨会运行。

## 3. 晨会等固定 SOP 的执行边界

状态收集模块只负责把胜出的 claim 转换成经校验的
`StartScenarioRunRequest`/`CreateScenarioScheduleRequest`，然后调用独立 Scenario Service。模块必须从可信的
群或项目上下文解析稳定 `project.id`，不能把用户原文中的任意项目名当作 ID。

Scenario Service 冻结参与者、时间窗、SOP 版本和 SHA，并确定性生成：

- 与合资格 Agent 数量相同的并行汇报节点；
- 一个依赖全部汇报节点的汇总节点；
- 持久化执行所需的图身份、幂等键和 Outbox 事件。

参与者选择也属于固定场景参数，而不是临时任务拆解结果：

| 自然语言/产品输入 | `participantScope` | 配套字段 |
| --- | --- | --- |
| 未指定成员 | `all_active_group_agents` | 无 |
| 仅项目成员 | `project_agents` | 无 |
| 明确 `@Agent` 或多选成员 | `selected_agents` | `participantIds` |
| 指定角色 | `role_filtered_agents` | `participantRoles` |

模块只把能够解析到当前群稳定成员 ID 的 `@` 提及传给 Scenario Service；未知成员不会被当作文本名称
猜测。四种范围都可以叠加 `excludedParticipantIds`。

Gateway 不改造 Execution Core，只把已选中的固定任务图交给现有 Dispatcher/Execution Core。缺少项目、权限
或可执行 Agent 时返回澄清/阻断，不创建运行。当前状态收集澄清采用安全的一次性补全：用户需把缺失参数
补进一条新消息重新发起；没有可靠 reply 或签名关联时不会维持一个会吸收普通消息的活动草稿。

执行开始后不再经过 Gateway。Dispatcher 会把 queued/running/terminal 快照和节点结果回写 Scenario
Service，由后者更新参与者、汇总、审批状态和业务终态；IM 消息继续通过主 Outbox 投影。`amend`、改期
和取消也通过独立的 Scenario execution control 事件进入 Dispatcher，不回到通用意图或通用拆解。

## 4. 与异步微批的关系

异步 Inbox 在组成通用意图微批前，使用同一组零 LLM 候选规则检查消息。只要批中存在可能的特殊场景，
该批就改为逐条处理，每条都先过 `SpecialScenarioGateway`。这避免微批入口绕开网关，也不会为了批次预检
增加 LLM 调用。

## 5. 主 API 与观测

模块发现：

```http
GET /api/v1/special-scenarios/modules
```

进程内 Gateway 计数器：

```http
GET /api/v1/special-scenarios/gateway
```

示例：

```json
{
  "schemaVersion": "1.0",
  "maxLLMRefinementsPerMessage": 1,
  "ambiguityGap": 0.05,
  "counters": {
    "messages": 120,
    "ruleClaims": 8,
    "llmRefinements": 2,
    "handled": 7,
    "ambiguous": 1,
    "fallbackToIntent": 112
  },
  "rates": {
    "llmRefinementsPerMessage": 0.016667,
    "fallbackToIntentRate": 0.933333
  }
}
```

这些计数器是单进程、启动后累计的运行指标，适合健康检查和压测，不是持久审计账本。
`llmRefinements` 只统计 Gateway 的弱候选精判；建群胜出后进行的团队语义丰富记录在
`brief.interpretationTrace`，不重复记入这个计数器。

命中后的 IM `analysis` 包含：

- `specialScenario`：统一实例投影；
- `specialScenarioOutcome`：`handled`、`needs_clarification` 或 `blocked`；
- `routing.route`：实际分支；
- 各模块自己的兼容领域对象。

## 6. 配置

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `GM_SPECIAL_SCENARIO_MAX_LLM_REFINEMENTS` | `1` | 每消息 Gateway 精判上限，范围 `0..2`；设 `0` 为纯规则 |
| `GM_SPECIAL_SCENARIO_TRIGGER_LLM_ENABLED` | `true` | 是否启用状态收集弱候选精判 |
| `GM_SPECIAL_SCENARIO_TRIGGER_MODEL` | 复用 `GM_AGENT_MODEL` | 精判模型 |
| `GM_SPECIAL_SCENARIO_TRIGGER_MIN_CONFIDENCE` | `0.86` | 精判接受阈值 |
| `GM_SPECIAL_SCENARIO_TRIGGER_TIMEOUT_SECONDS` | `8` | 精判超时 |
| `GM_SPECIAL_SCENARIO_ENRICH_STRONG_GROUP_FORMATION` | `true` | 强建群请求是否做专用 LLM 丰富；设 `false` 使用确定性快路 |
| `GM_SCENARIO_API_BASE` | `http://127.0.0.1:3050` | 固定 SOP 服务地址 |
| `GM_SCENARIO_API_BEARER_TOKEN` | 空 | 内部服务令牌 |
| `GM_SCENARIO_API_TIMEOUT_SECONDS` | `15` | Scenario HTTP 超时 |
| `GM_SCENARIO_EXECUTION_CALLBACK_ENABLED` | `true` | Dispatcher 是否向 Scenario Service 回写执行快照 |

建议先以默认值上线，通过 `llmRefinementsPerMessage` 和误判集观察；只有可接受规则召回率已经验证时才将
精判上限设为 `0`。多副本部署应在监控系统中按实例采集并聚合计数器。

## 7. 独立接入旧意图主干

主干只需要在原意图入口前调用 Gateway，不需要合入或修改旧 Intent Prompt/Schema：

```python
special = await gateway.dispatch_async(context, force_mock=False)
if special is not None:
    return render_special_scenario(special)
return await existing_intent_pipeline.handle(original_message)
```

移植时合入 `gmagent/scenarios/`、建群领域依赖及宿主 Adapter；固定 SOP 仍独立部署
`scripts/run_scenario_service.py`。更完整的 HTTP、成员快照、授权、幂等和 Outbox 契约见
[特殊场景独立接入主干 IM 指南](special-scenario-standalone-im-integration.md)与
[特殊场景 API 与事件契约](special-scenario-api-reference.md)。
