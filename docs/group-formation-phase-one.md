# 自然语言组队第一阶段

> 主干集成说明：当前三阶段能力已经收敛为独立的
> `collaboration.group_formation` 特殊场景子模块。主干仍使用旧版意图识别时，不需要把本阶段 Prompt
> 合入旧 Prompt；应按[主干 IM 独立集成指南](group-formation-standalone-im-integration.md)在旧意图链路
> 之前接入专用网关。

第一阶段提供只读的 Agent 团队推荐。它可以由版本化 API 直接调用，也可以由普通 IM 消息中的明确
“拉群、组队、推荐一组 Agent”意图触发。该阶段不会创建外部 IM 群、邀请成员、生成 Task/Goal，
也不会向执行引擎派发任务。

## 组件

- `gmagent/group_formation/intent.py`：显式建群/Agent 组队意图的高精度确定性前置识别，处理否定、假设和转述。
- `brief.py`：生成规则基线 `GroupBrief`，包括必需/可选能力、人数、预算、数据等级和联网限制。
- `llm_interpreter.py`：使用严格结构化输出理解规则外表达、补全 Brief、评估 Agent 语义相关性，并在失败时回退规则基线。
- `directory.py`：版本化 JSON Agent Directory；设置 `GM_AGENT_DIRECTORY_PATH` 可替换默认快照。
- `recommender.py`：权限和安全硬过滤、能力/语义召回、组合覆盖和精简/均衡/增强推荐。
- `service.py`：API 和 IM 入口共用的应用服务及推荐消息渲染。
- `group_formation_eval/cases.json`：第一阶段离线评估集。

默认目录位于 `agent_directory/agents.json`。目录中的描述文本仅用于召回和解释；租户、权限、数据等级、
联网、工具副作用和可用性字段作为系统可信策略字段参与硬过滤，不能被描述文本覆盖。

## API

直接获取推荐：

```http
POST /api/v1/group-formations/recommendations
Content-Type: application/json
```

```json
{
  "tenantId": "company-a",
  "platform": "teams",
  "purpose": "帮我拉一个 Agent 群分析退款上涨原因并给出改进方案",
  "requesterId": "user-1007",
  "requesterPermissions": [],
  "maxRecommendations": 3
}
```

响应中的关键字段：

- `brief`：规则基线与 LLM 结构化增强合并后的目的、能力、约束和可审计解析轨迹。
- `recommendations`：精简、均衡和增强组合，以及逐 Agent 匹配原因。
- `filterSummary`：目录总量、可用数量和硬过滤原因聚合。
- `capabilityGaps`：当前组合无法覆盖的必需能力。
- `readOnly=true`、`createGroupSupported=false`：第一阶段副作用边界。

查看对当前调用者可见的目录摘要：

```http
GET /api/v1/agent-directory?tenantId=company-a&platform=teams&requesterId=user-1007
```

需要权限的 Agent 通过重复的 `requesterPermission` 查询参数传入。真实部署中应由认证中间件生成
`requesterId` 和权限；第一阶段接口字段用于连接认证系统前的契约验证。

## IM 触发

完整 Core 的 `POST /api/v1/im/events` 收到明确的组队消息时，会在通用 MessageAct/TaskIntent 之前进入
`group_formation` 路由，结果位于 `analysis.groupFormation`。独立接入旧版主干时应优先调用
`POST /api/v1/special-scenarios/group-formation/events`：该入口默认 `fallbackToCore=false`，未命中只返回
`handled=false`，由宿主决定是否把原消息交给旧意图链路一次，因而不要求改造旧 Intent Prompt 或 Schema。

Core 仍在同一事务中记录原消息、决策、memory outbox 和 `gm.collaboration.requested` 群回复，因此异步
worker、幂等和 Relay 契约保持不变。

包含 Group Formation 消息的微批会回退到严格串行处理，避免通用批量意图技能生成 Task 或 Goal。

生产 IM 推荐使用专用入口的异步 receipt：入队后立即确认已受理，Worker 后台调用专用 LLM，完成后从
receipt 的 `result.analysis.groupFormation` 或 IM outbox 回填推荐卡片。客户端优先订阅
`GET /api/v1/im/events/{receiptId}/stream`，断线时用 `GET /api/v1/im/events/{receiptId}` 补查；页面恢复可先
通过 `GET /api/v1/special-scenarios/group-formation/receipts?groupKey=...` 找回未完成 receipt。即时受理不改变
推荐逻辑，也不要求通用意图模块理解建群语义。

## 推荐策略

当前采用混合解析链路：规则先建立高精度基线；专用结构化 LLM 再理解隐含目标、专业能力、交付物、
自然语言约束和 Agent 角色互补性。LLM 只能返回目录中存在的能力 ID 和 Agent ID，其输出经过 Schema
验证和目录白名单清洗后，作为有限权重的语义信号进入推荐器。调用失败、超时、无凭证或低置信时，
系统保留规则结果，并在 `brief.interpretationTrace` 中记录 `deterministic_fallback`。

大目录不会完整塞入 Prompt。服务先按状态、租户、平台、可见性、请求者权限和当前安全约束生成
LLM-safe 目录投影，确保不可访问 Agent 的名称、描述和能力不会发送给模型；再按确定性相关度截取候选
摘要，默认最多 20 个，可通过 `GM_GROUP_FORMATION_LLM_CATALOG_LIMIT` 调整。最终推荐器仍从最新完整
目录开始重新执行硬过滤、覆盖校验和团队搜索。

硬过滤依次检查：状态、健康、容量、租户、平台、可见范围、请求者权限、数据等级、区域、联网限制、
工具副作用、明确排除和单 Agent 预算。硬约束不参与加权，任何推荐分数都不能绕过它。

合格候选按必需能力、可选能力、目的语义、LLM 有界相关度、历史质量、可用性和信任度排序。团队搜索
最多使用前 20 个候选和 120 个 beam 状态，随后按能力覆盖、互补性、可靠性、成本和冗余评分。默认卡片
只保留非支配方案；如果某团队加入成员后既不增加能力覆盖、得分也不提升，会被视为纯填充组合并删除。
用户明确要求四到五套时可以扩大到其他有实际贡献的候选，但返回数量是上限而不是凑数目标。

## 离线评估

运行：

```powershell
.\.venv\Scripts\python.exe scripts\evaluate_group_formation.py
.\.venv\Scripts\python.exe scripts\evaluate_group_formation.py --llm
```

第二条命令使用真实专用模型；本地契约测试可追加 `--force-mock`，生产评估不得使用 Mock。输出意图
precision/recall、能力 recall、Agent Recall/Precision@3、首选方案命中率、完整覆盖率、平均方案/团队规模、
无关 Agent、排除 Agent、被支配方案、LLM 覆盖率和 fallback 率及逐案例诊断。评测器带质量门禁；任一
门禁失败时脚本以非零状态退出，可直接接入 CI。当前对抗集覆盖真实请求、礼貌条件句、教程问句、否定、
延期、引述、真人/Agent 混合成员和推荐-only 等 24 个案例。
新增领域或能力时，先扩展目录和评估集；结构化 LLM 可直接理解目录中的新能力，规则层只需补充需要
确定性保障的高频或安全敏感表达。

## 后续扩展边界

第二阶段可以在不改变推荐核心的情况下新增 Formation Session、反馈 Patch、推荐 revision 和最终选择。
LLM Brief 提取继续输出同一个 `GroupBrief` 严格 Schema；租户、权限、安全和可用性判断仍完全位于
确定性代码中。真实建群只能在后续 provisioning outbox 和用户最终确认之后实现。
