# 工作轨迹脑图 · 首轮优化（1.4）

## 范围与数据边界

本轮完成可信数据源、确定性工作轨迹聚合、议题分区环图、原话聚焦与只读预览。没有新增 LLM 调用，没有修改意图识别器，没有写回群聊或补造状态历史。完整事件回放、SSE 和新的结构化变更识别协议仍属后续迭代。

完整 GM 服务的任务中心使用 `representation=workstreams`。该接口直接从持久化 `group_state` 的同一行读取群元数据和已提交快照，不恢复可变 Agent 运行时，不触发迁移、任务入队或模型调用。原有 `representation=records` / schema 1.3 接口保持兼容，其读取路径仍是旧运行时接口。

## 如何查看

推荐验证已有数据时启动只读预览（端口应为空闲端口）：

```powershell
D:\dev\MAOS\gmagent\.venv\Scripts\python.exe D:\dev\MAOS\gmagent\scripts\run_visualization.py --code-root D:\dev\MAOS\gmagent --db-path D:\dev\MAOS\gmagent\data\gmagent.db --port 3030 --read-only
```

打开 `/agent-tasks?view=map&groupKey=grp_d72712e1b33e16379acf&scope=all&layout=orbit&includeEvidence=true` 查看已存储的 HC Developer Day 示例。该群聊是构造的模拟群聊，经系统识别后存储，不应声称是真实用户会话或独立准确率评测。

- “布局”切换分叉列表与环状轨道；“聚焦”选择一条轨迹，或直接点内环卡片。
- 内环是工作轨迹，外环是原始消息。共享消息只画一个证据节点，并保留全部关联。
- “原话脉络”仅控制外环，详情里的原话始终可读。“回到全景”解除聚焦。
- 详情区分别展示工作进展、意图确认程度和 GM 执行状态；可收起详情扩大画布。
- 只读预览不提供协作流、群聊编辑或执行功能。完整服务部署时可使用相同启动命令去掉 `--read-only`；该操作会恢复常规服务生命周期，可能初始化/迁移数据并启动后台处理，不属于只读预览。
- `--no-workers` 只关闭后台处理，不能替代 `--read-only`。不要覆盖已有端口上的其他服务。

## 数据源与版本保障

启动器要求绝对 `--code-root`、绝对且已存在的 SQLite `--db-path`，拒绝不存在/未初始化的数据库，拒绝与 `GM_AGENT_DATABASE_URL` 冲突的隐式选择。可使用绝对 `--env-file` 指定单一配置文件。完整服务的 dotenv 加载也遵循该选择。

`GET /api/v1/visualization/info` 返回脱敏 `sourceId`、`storageKind`、`frontendVersion`、`projectionVersion`、内容摘要 `buildId` 和一致性警告；不返回数据库路径、DSN、用户名或密码。构建信息在服务启动时计算，修改代码后应重启相应可视化服务。

页面首次验证后在 URL 中绑定 `sourceId`。后续出现来源变化、前后端版本不一致或指定群不存在时停止读取并说明原因，不自动换源或切到第一个群。确认有意迁移后，可重新打开不含旧 `sourceId` 的链接以验证并绑定新来源。

版本：前端 `20260906-1`；工作轨迹投影 `workstreams-1`；schema `1.4`。发布时需把本轮 Python 投影、API、静态资源一起发布，不能只复制 HTML/JS。

## 聚合与可信状态规则

仅通过 `canonical_work_id` / `work_intent_id`、Candidate→Task、Task/Candidate→AgentTask 的明确关联聚合。不使用标题相似度、关键词或同一条消息作为工作身份。存在稳定 canonical ID 时优先使用它，否则保留来源 Candidate / Task 身份；缺失引用进入诊断。

每条轨迹保留 `recordRefs`、`lifecycle`、`evidenceMessageIds` 与可读证据。明确 `topicId` 存在时按主题组织；否则按每条工作轨迹单独分区，不伪造更高层语义主题。

- `progressStatus`：明确结构化业务状态。`Task.status=active` 仅表示已有正式任务，不能证明工作正在执行，也不能因一句“全部完成”自动转成完成。
- `recognitionStatus`：意图形成/确认程度。
- `executionStatus`：GM 任务执行记录，不能替代群成员的业务进展。
- `latestUpdate`：已存储 scope 中的最新陈述，原样展示，不等同于结构化状态判定。
- 依赖、风险保持已提交字段内容，不根据原话批量解除。旧记录字段与最新陈述存在差异时，保留可追溯内容并提示当前状态尚未结构化。

HC 旧数据的五个 Task 均为 `active`，没有 GM AgentTask。因此新图应显示五条已确认轨迹、最新陈述和原话证据，同时明确业务进展未结构化、未记录 GM 执行；不得为了示范好看强行赋予完成/运行状态。

## API 与缓存

```text
GET /api/v1/groups/{group_key}/state-graph
  ?representation=workstreams
  &scope=all|active|attention
  &includeEvidence=true|false
  &maxNodes=180
  &expectedSourceId=source-...
```

响应附带 `runtime` 与 `projectionVersion`。ETag 纳入源内容 token、数据源、构建、投影版本与筛选参数，在生成图之前判断 304；服务层另有有界投影缓存。仍需读取/哈希快照，尚未实现提交 revision 的常数成本检查。节点配额优先保留工作轨迹，证据不能挤掉工作节点；截断数显式返回。

## 回归验证

Python：`test_group_state_visualization.py`、`test_workstream_visualization.py`、`test_workstream_graph_api.py`、`test_visualization_runtime.py`、`test_visualization_preview.py`、`test_agent_task_center_page.py`。

Node：`node --test tests/test_task_center_state.mjs tests/state-map-layout.test.mjs tests/state-map-renderer.test.mjs`。覆盖群不存在不回退、源/版本变化、过期请求与渲染隔离、生命周期聚合、否定/跨主题不误判、三轴状态、证据开关和轨道几何。测试使用临时库；存量案例验收使用 SQLite `mode=ro`。

这些测试验证投影忠实度和交互行为，不等同于上游意图识别在真实会话中的准确率。后续需逐消息独立标注并分别评估识别与展示。
