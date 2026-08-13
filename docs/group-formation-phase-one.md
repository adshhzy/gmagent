# 自然语言组队第一阶段

第一阶段提供只读的 Agent 团队推荐。它可以由版本化 API 直接调用，也可以由普通 IM 消息中的明确
“拉群、组队、推荐一组 Agent”意图触发。该阶段不会创建外部 IM 群、邀请成员、生成 Task/Goal，
也不会向执行引擎派发任务。

## 组件

- `gmagent/group_formation/intent.py`：显式建群/Agent 组队意图的确定性前置识别，处理否定、假设和转述。
- `brief.py`：将目的解析为 `GroupBrief`，包括必需/可选能力、人数、预算、数据等级和联网限制。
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

- `brief`：确定性的结构化目的和约束。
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

`POST /api/v1/im/events` 收到明确的组队消息时，会在通用 MessageAct/TaskIntent 之前进入
`group_formation` 路由，结果位于 `analysis.groupFormation`。Core 仍在同一事务中记录原消息、决策、
memory outbox 和 `gm.collaboration.requested` 群回复，因此异步 worker、幂等和 Relay 契约保持不变。

包含 Group Formation 消息的微批会回退到严格串行处理，避免通用批量意图技能生成 Task 或 Goal。

## 推荐策略

硬过滤依次检查：状态、健康、容量、租户、平台、可见范围、请求者权限、数据等级、区域、联网限制、
工具副作用、明确排除和单 Agent 预算。硬约束不参与加权，任何推荐分数都不能绕过它。

合格候选按必需能力、可选能力、目的语义、历史质量、可用性和信任度排序。团队搜索最多使用前 20 个
候选和 120 个 beam 状态，随后按能力覆盖、互补性、可靠性、成本和冗余评分。推荐结果会明确列出覆盖
能力和缺口。

## 离线评估

运行：

```powershell
.\.venv\Scripts\python.exe scripts\evaluate_group_formation.py
```

输出意图 precision/recall、能力 recall、Agent Recall@3、完整覆盖率、排除 Agent 违规数及逐案例诊断。
新增领域或能力时，先扩展目录和评估集，再调整 Brief 规则或未来的结构化 LLM 提取器。

## 后续扩展边界

第二阶段可以在不改变推荐核心的情况下新增 Formation Session、反馈 Patch、推荐 revision 和最终选择。
如果切换到 LLM Brief 提取，应继续输出同一个 `GroupBrief` 严格 Schema，保留确定性校验，并且不得把
租户、权限、安全或可用性判断移入模型。真实建群只能在后续 provisioning outbox 和用户最终确认之后
实现。
