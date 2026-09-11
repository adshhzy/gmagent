# 群名修复与验证（2026-09-12）

## 交付结果

本文记录修复完成时的开发验证快照，不是发布目录重新测评的结果。当时修复已加载到开发用 3034 模拟器，尚未更新远端；当前补丁交付和发布目录复测见 [2026-09-12 发布说明](../docs/group-formation-release-20260912.md)。未修改通用意图识别、其他服务、冻结语料或回归基线。公开版省略开发机器的绝对目录和进程标识，保留测试结果。

主要变化：

- 新增 `participant_names.py`，共享提取、等长名称值屏蔽、完整字段证据与本地名称建议。名字里的成员、Agent、数量和生命周期词不会被再当操作执行，也不会误选其他同名草稿。
- 支持首次“叫某某的群”、明确名称引号、常见语气词、英文逗号和换行；超过 40 字明确拒绝整批，不静默截断。
- 草稿新增 `nameSource=legacy/default/explicit/suggested`。显式名字不因改用途、加人或成员编辑被覆盖。缺少来源的旧草稿保守保留，不批量猜测或重命名。
- “建一个群讨论……”可提取用途并建议贴合主题的名字。普通明确起名请求复用用途本地生成，复杂命名请求可在已有小解析调用中使用受限 `set/name/suggest`，建议值必须非空且不超过 40 字。没有给每条消息增加模型调用。
- 超长名称等拒绝通过 `reason=name` 待办保留；修正名字不会抹掉同句尚未执行的成员要求，确认不会绕过待办。无法准确拆解的剩余要求标为 opaque，需明确撤回后继续。
- 更新 GF-13、当前 API 文档和集成手册。群名与用途、命名来源、失败恢复和前后端传递契约已写明。

## 最终验证

| 验证层 | 结果 | 证据 |
| --- | --- | --- |
| 建群相关 Python 全量选择 | **2273 passed，3 skipped**；另 2258 项非本轮模块测试未运行 | [JUnit](20260912_group_name_fix_regression_release.xml) |
| 前端卡片与状态测试 | **24/24** | `node --test tests/test_participant_formation_ui.mjs tests/test_group_formation_ui_state.mjs` |
| 原诊断连续用例 | **12 段、27/27 轮**，真实前轮 SQLite 状态，实际入口/响应/outbox 一致 | [逐轮报告](20260912_group_name_fixed_live_verified.json) |
| 强制真实 LLM 名称对照 | **12 例×2 次，24/24 状态契约通过** | [真实模型报告](20260912_group_name_llm_comparison_verified.json) |
| 已加载 3034 HTTP 流程 | **6/6 步通过**；包含成员编辑和最终 Mock 创建群名校验 | [HTTP 验收](20260912_group_name_http_loaded.json) |
| 冻结非退化门禁 | `noRegressions=true`；`allSuitesPassed=false`，旧失败不抹除 | [门禁报告](20260912_group_name_fix_gate_verified.json) |

新增 170 项离线名称相关测试：名称契约 42、路由 19、错误模型提案防御 86、名称待办 13、名称建议边界 10。它们已包含在 Python 总数内，不重复相加。

旧门禁仍为 core 98/99、boundaries 91/93、历史修复集 28/28，保留 3 个既有严格失败和 2 个原有执行器不支持场景。pytest 的 3 个 Postgres 环境跳过是另一层测试，不能当作通过。上述结果不是生产 IM 邀请验收，也不能推导全量自然语言准确率 100%。

### 模型与消耗

最终小解析 Prompt 为 1780 字符，输出预算仍为 256，单次超时仍为 3 秒，未增加自动重试。模型为 `deepseek:deepseek-v4-flash`。

- 普通入口 27 轮：26 轮走确定性解析，1 次真实模型调用；输入 1603、输出 87 token，模型调用 734ms。多数明确命名无需模型。
- 强制模型对照 24 次：输入合计 37920、输出合计 3304 token，模型调用合计 24220ms，无超时或提供方错误。该对照故意绕开普通入口可用的快速路径，用于验证模型与编译边界，不代表正常用户每轮时延。
- 对照包含负向、转述、超长名称，正确反应是不改状态；24/24 不能解释为 24 条都执行了修改，也没有锁定随机生成群名的唯一文案。

早期强制模型测次为 18/24，存在错误歧义、建议值 null 和一次结构错误，证据保留在 [初始对照](20260912_group_name_llm_comparison.json)。随后澄清了“群名包含操作词仍为数据”和“suggest 必须给出建议值”，最终对照通过。未通过修改测试期望接受这些错误。

全量预检还曾暴露强化字段证据后“用途还是……，不用换”的旧只读行为退化；已恢复该语义框架并通过原冻结金标。并行开发期间的中间 XML 保留为诊断，不作为最终通过依据。

## 运行加载与数据范围

- 验证对象为开发工作区的 `127.0.0.1:3034` 模拟器，不是生产部署或本补丁的发布目录。
- 保留原开发数据库；重启前待处理任务为 0，重启后健康检查通过。数据库与服务日志不随发布提交。
- 本轮 HTTP 验收只添加“群名修复验收（合成人员）”源会话和一个合成 Mock 群，没有操作真实用户草稿、邀请实际人员或更改已创建的历史群名。
- 现场依次验证名称：产品发布会规划群 → Agent创新营 → 移除测试乙 → 发布评审 → 成员编辑仍为发布评审 → 创建后仍为发布评审。

刷新模拟器即可使用修复；旧卡片历史内容和已创建群名不会被自动改写。来源不明的旧草稿可通过明确“群名改为……”或“帮我起个群名”更新，不能根据字面默认名批量推断用户意图。

## 复跑命令

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts/check_group_formation_regressions.py --output reports/20260912_group_name_fix_gate_verified.json
.\.venv\Scripts\python.exe -X utf8 -m pytest tests -q --tb=short -k 'participant or group_formation or group_provisioning or structured_output_token_budget'
node --test tests/test_participant_formation_ui.mjs tests/test_group_formation_ui_state.mjs
.\.venv\Scripts\python.exe -X utf8 scripts/diagnose_participant_names.py --output reports/20260912_group_name_fixed_live_verified.json
.\.venv\Scripts\python.exe -X utf8 scripts/smoke_participant_name_llm.py --output reports/20260912_group_name_llm_comparison_verified.json
.\.venv\Scripts\python.exe -X utf8 scripts/smoke_participant_names_http.py
```

后三条会使用本机 LLM 配置；前两条语义测试的状态库临时隔离，HTTP 脚本会在 3034 增加明确标记的合成 Mock 会话和群。

## 契约调整说明

保留了所有冻结语料、旧业务状态期望和失败豁免。唯一既有单测路径调整是：完整明确的 `群名叫「研发讨论」` 不再强制 `complete=False` 进入 LLM，改为验证安全的确定性完整解析、显式来源、同草稿、用途和成员不变；其他问题、复合和负向分支保留原断言。依据见 GF-13，不把“必须调用 LLM”当作业务质量目标。
