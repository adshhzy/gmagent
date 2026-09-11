# 自然语言建群：2026-09-11 集成交付说明

本文记录初始交付；后续群名修复、来源字段和名称待办见 [2026-09-12 补丁说明](group-formation-release-20260912.md)。当前接口以最新集成手册和 API 参考为准。

交付分支：`codex/group-formation-integration-20260911`。

同事请从 [最新集成手册](group-formation-integration-current.md) 开始，再阅读 [API参考](group-formation-api-current.md) 和 [成员编辑契约](group-formation-member-editor.md)。各阶段文档是历史演进资料，部分链接指向开发机器上的旧测评报告，不作为本次包内证据或当前接口合同。

## 范围与主干集成方式

本分支从当前开发基础提交 `e2ff39c2` 分离建群能力，包含2026-09-11最新统一成员草稿、续聊与语义操作、Agent推荐、成员增删弹窗、普通/严格数量策略、必要宿主API/存储/异步队列适配、测试和合成数据集。

发布使用隔离工作目录构建，没有改变原开发分支、清理用户工作区或重启原3034服务。建群领域目录和WebUI卡片与最新开发版本一致。共享 `core_service.py` 排除了无关Agent执行结果投影；`api.py` 排除了未提交可视化改造；通用意图模型、Prompt、任务策略、共享业务状态schema及可视化模块保持基础提交版本。OpenAI兼容客户端仅移植本次需要的输出预算和截断保护，不带无关的实验流式延迟测量。

这不是给主干直接整分支合并的指令：分支仍含参考宿主既有代码历史。推荐独立服务HTTP集成（`fallbackToCore=false`），主干不必升级意图模块。需要进程内移植时，请按手册接窄端口并评审共享文件，不整份覆盖主干。

不发布 `.env`、数据库、真实会话、生产名录、日志或整个历史报告目录。合成评测数据集不改金标。隔离测试创建的运行数据也不在提交中。

## 已验证

所有下列“交付分支”测试都在隔离发布工作目录运行，不借用开发目录未提交的意图/可视化实现：

| 检查 | 结果 |
| --- | --- |
| 建群相关全量pytest（participant/group_formation/provisioning/场景/页面） | 2055通过，3跳过，139.07秒 |
| 输出预算与异步处理补充pytest | 63通过，1跳过 |
| Node卡片/状态测试 | 24通过 |
| 成员编辑连续数据集 | 8段23轮全部通过，真实前轮SQLite状态、离线 |
| 冻结回归门禁 | `noRegressions=true`；98/99、91/93、28/28 |
| 隔离4035启动/OpenAPI/HTTP异步冒烟 | 健康正常；202→completed；participant-draft/2、2名合成人员、outbox回填；未确认创建 |

3个全量pytest跳过是未配置真实PostgreSQL测试环境。补充测试的1个跳过仅对应被刻意排除的实验benchmark streaming传输；保留显式条件和原因，常规非流式预算/截断38项正常验证，不将其伪装成流式验证通过。

冻结语料原有3轮已知失败仍存在，2个评估器不支持的场景保持跳过；`allSuitesPassed=false`，不将无新增退化写成全量严格验收。门禁报告：[release gate](../reports/group-formation-release-gate.json)；成员连续回放：[release editor](../reports/group-formation-release-editor.json)。

此次交付整理不修改语义Prompt或建群领域代码。整理前最新开发版本已跑真实LLM合成“加两个Agent→选方案→删1→建群”5步、严格目标卡片按钮真实浏览器测试，以及6步成员编辑浏览器测试，均通过。隔离发布的本次启动冒烟使用Mock模型，仅验证打包/异步HTTP闭包，不冒称在发布分支重新做过完整LLM准确率测评。

## 尚未达到的生产条件

- 统一participant路径仍仅Mock创建，真实IM创建/邀请/成员回调尚待专项实现。
- BFF/网络隔离、receipt/outbox对象级授权、企业通讯录权限与目录连接需宿主落实。
- 无独立草稿GET/LIST/confirm REST接口；终态从receipt/outbox恢复，卡片编辑通过candidates/actions。
- 无服务端自动过期群通知、无内置429配额合同、无平台exactly-once保证。
- 历史保留集仍有语言质量欠账，离线与少量成功实测不能代替完整盲测、P95/故障注入或真实多副本验收。

## 复现命令

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install pytest
$formationTests = @(Get-ChildItem tests -File | Where-Object { $_.Name -match '^test_(participant|group_formation|group_provisioning).*\.py$|^test_special_scenario_group_formation\.py$|^test_chat_simulator_page\.py$' } | ForEach-Object { $_.FullName })
.\.venv\Scripts\python.exe -X utf8 -m pytest @formationTests -q
.\.venv\Scripts\python.exe -X utf8 -m pytest tests/test_structured_output_token_budget.py tests/test_async_processing.py -q
.\.venv\Scripts\python.exe -X utf8 scripts/check_group_formation_regressions.py --output reports/integration-gate.json
.\.venv\Scripts\python.exe -X utf8 scripts/evaluate_participant_member_editor.py --output reports/integration-editor.json
node --test tests/test_participant_formation_ui.mjs tests/test_group_formation_ui_state.mjs
```

本机演示：`python scripts/run_participant_demo.py --port 3034 --profile integration-demo`。不要拿这个强制development/Mock/空token的loopback启动器做生产部署。
