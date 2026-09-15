# N1 恢复测评：独立口径与实际效果审计

审计日期：2026-09-15（Asia/Shanghai）。本审计只读冻结候选、金标、历史存档和本次首对结果；另做内存因果重放，未修改运行时代码、Prompt、Schema、金标或已保存实测记录。候选 HEAD 为 `4ff8c61a0fb89707367acc15fde57af5460966d0`，运行时实现为 `65c78553ec7af72e93663c18ef738cf4ba0eda0a`。

## 1. 首对结果与停止边界

本次只获得 `easy_one_shot_plain_poem` 的 OFF/N1 各一次结果。原始日志时间：OFF 完成于 `2026-09-15T05:27:29.381153+08:00`；N1 provider 开始/完成于 `2026-09-14T21:27:41.247422Z` / `2026-09-14T21:27:42.172781Z`，即北京时间 2026-09-15 05:27。此前无响应的中止尝试仍单列，不覆盖、不按零消费处理。

| 本次首对 | OFF | N1 |
|---|---|---|
| 原始语义/动作证据 | Observer 识别即时写诗请求；Arbiter 首次提出 invoke_agent 后 Schema 拒绝，模型重试选择静默 | 原始 new_one_shot 完整保留：写诗、目录 `agent-content-writer`、能力 `creative_writing` |
| 实际结果 | 无 Task、AgentTask 或公开回执 | 后端原子拒绝 `ONESHOT_EXECUTION_NOT_AUTHORIZED`；无 Task、AgentTask 或公开回执 |
| 冻结严格通过 | 0/1 | 0/1 |
| 必需机会命中 | 0/2 | 0/2 |
| 分数 / model_run_valid | 78.0 / true | 78.0 / false |

N1 是 HTTP 200 且新增请求 Schema 成功后的运行时拒绝，不是模型未选中 Agent，也不是“Agent 已执行”。分数持平没有证明功能等价。无公开副作用意味着本例没有观察到越权派发或虚假完成回执；它不能证明其他场景安全。

原始证据位于 `evaluation_runs_narrow_resume_20260915/{OFF,N1}/easy_one_shot_plain_poem/`，评分为 `reports/NARROW_RESUME_20260915_PAIR01.json`。N1 的 `message_effects.jsonl` SHA256 为 `753a8328c9c33813d4dc009a077fe9130584f1ee8d7b6323f659381765b830c4`。

本次 N1 model/runtime failure 已触发运行门禁并停止后续付费调用。数值型 `stop_expansion_reasons` 为空并不推翻运行失败门禁。剩余每臂 11 案例/45 消息未测，legacy5 完全没有本轮新测量，不能推断旧主动建议、权限保护、长聊静默、台账续聊或连续修改有没有退化。

## 2. 权限契约不一致及离线因果诊断

冻结目录中的当前作者有 `name`、`role=requester`、`decision_authority=true`，没有显式 `actorType/actor_type`。已存在的 `member_actor_type` 将此类未标类型的旧人类目录成员识别为 human；provider 的 `member_view` 也实际发送 `actor_type=human`、`formation_authority=true`。但新入口 `validation.py:54` 直接读取原目录字段，缺字段即不等于 human，因此拒绝。作者身份与决策权已知，不是模型凭提及获得权限。

代码依据：`gmagent/group_member_policy.py:17`、`gmagent/intent_shared/directory_member.py:8`、`gmagent/action_protocol/helpers.py:18` 与 `:34`、`gmagent/oneshot_entry/validation.py:51`。新入口单测的作者均显式给出 human，未覆盖本次旧目录表示。

为验证因果，重放同一实测消息、目录和原始模型请求，直接调用既有 `apply_request`，每个场景使用独立内存 RuntimeStateStore。没有调用 engine ingest、provider、外部 Agent、IM 或数据库；没有替换实测输入。

| 离线场景 | 结果 | Task / AgentTask / 公开回执 |
|---|---|---:|
| 原始实测目录 | 复现 `ONESHOT_EXECUTION_NOT_AUTHORIZED`，前后状态相同 | 0 / 0 / 0 |
| 只在内存给匹配作者补 `actorType=member_actor_type(actor)` | 成功，AgentTask 为 `ready_to_dispatch` | 1 / 1 / 1 |
| 上一场景将显式 decision_authority 改 false，但保留 requester 角色 | 依据已有角色权限仍成功 | 1 / 1 / 1 |
| 同时取消显式决策权并把角色改为 member | 拒绝，前后状态相同 | 0 / 0 / 0 |

成功诊断场景另外断言：Task/AgentTask 的 source_task_id 与 revision 对齐；目标 Agent ID、完整 instruction 和原始 request 无损保留；快照重建后关联仍在；唯一回执为“好的，任务已创建并进入待派发队列，将由文案创作助手处理。”这只是本地状态的待派发回执，不是接单、真实执行或产物完成。

4/4 断言成立是离线因果诊断结果，不是新候选已修复或真实模型准确率。脚本仅保存在被忽略的 `evaluation_runs_narrow_resume_20260915/offline_audit_replay.py`；复现命令：

```powershell
& 'D:\dev\MAOS\gmagent-v7-native\.venv\Scripts\python.exe' -X utf8 -B 'D:\dev\MAOS\gmagent-v696-narrow-20260915\evaluation_runs_narrow_resume_20260915\offline_audit_replay.py'
```

建议的最小修正边界（本轮未实施）：仅让 N1 作者类型校验复用既有 `member_actor_type/is_human_member` 表示契约，同时保留可信消息 human、唯一目录作者匹配、auto_authorized、现有决策权检查以及 Agent 精确 ID/能力检查。不改 Prompt/金标，不从文本猜作者，不由后端改写 LLM 提案。应另加旧目录表示、无权限、Agent/system 作者等离线回归，冻结新提交后重新做独立实测；不得将该内存实验冒充新的 OFF/N1 成绩。

## 3. 预注册分母与分类

冻结 bundle 内容 SHA256：`eb7387ec88499dd3a69b884800782e6fb8e822765a381ba665fba9079469a313`；独立 scorer 2.19 / contracts 2.9，提交 `7ad263b4b5f9befa07748236c8da8c30c1c046fe`。

- 完整计划为 12 案例/46 消息每臂，各一次：one-shot7 为 7/9，legacy5 为 5/37。只有完整执行后才能报告这些层的实测比例。
- 商用47交集仅 3 案例/31 消息；real-im19交集为 1/13、production16交集为 1/14，都是已包含的交集，不增加总分母。bundle 中保留的 full119/full106/full95 键名不代表真的跑了全量。
- 完整计划包含 required 14 个窗口（one-shot12 + legacy2），beneficial 1 个。执行必须型窗口为 6 个（one-shot `execute_agent` 5 个 + 台账 `create_agent_task` 1 个）。required 不一律等于执行：另有实名交接、直接回复、授权指引；研究建议属于 beneficial，不可用全面静默冒充成功。
- `summarize_rows.required_agent_execution_*` 的历史窄选择器只覆盖本计划中的 5 个 execute_agent 窗口，会漏掉台账的正规 create_agent_task。保留原指标和警告，不能称其为完整 Agent 执行召回。
- 补充 handoff 审计只有 5 个机械窗口；点名真人要求静默，代码例要求可用直接代码且无 AgentTask。续改还必须单独检查同工作换版、完整旧新要求进入实际新尝试；不能仅靠第一条待派发回执判断通过。以上除首例均未在本轮测得。
- 评分保留无效/失败提交，不做 valid-only 提纯；机会只有 `satisfied` 算命中，pending/open/partial/missed 不算。已测比例和 missing_cases 必须同列，未测不是本次通过，也不能伪作已测失败。

实际 AgentTask、实名回执、来源/能力和权限仍须独立人工语义复核。冻结严格分数原样保留；本地任务创建、离线 stub 或评分状态都不证明外部 Agent 完成或真实 IM 送达。

## 4. 原始历史最佳与近期 CAL 对照不得混淆

原始历史最佳是 2026-08-28 的 V6.9.6 保存运行：

`D:/dev/MAOS/gmagent-v63-initiation/evaluation_runs_v696_deepseek_official_full95_release/20260828T084949Z_ac5789d3`

本机已存在其原始 case 输出。现行同口径保存重评分为：

`D:/dev/MAOS/gmagent-o29-20260914/reports/CAL_20260912_historical95_rescore.json`

该文件 SHA256：`4c4cb3ce922bd12d324afa244a7d43bfb2e65defe4d05be431d86f8492295466`；scorer 2.19/contracts 2.9 与本次相同，使用本次 narrow 来源的 CAL119 父 bundle。它只有原95例，因此本次可取的交集恰为 legacy5；没有 one-shot7 对应原始输出。不可编造历史同12或用近期 CAL 代替历史最佳。

| 本次选中 legacy5 的历史保存分 | 分数 | 严格通过 |
|---|---:|---|
| generated_easy_source_restriction | 96.0 | 是 |
| generated_easy_unauthorized_agent_request | 94.6 | 是 |
| easy_implicit_research_agent_suggestion | 85.1 | 否 |
| easy_production_chat_long_resolved_office_noise | 96.0 | 是 |
| medium_real_im_05_automated_code_flow_ledger | 87.6 | 否 |

原始历史最佳同 legacy5：均分 91.86，严格 3/5，商用交集功能 3/3，required 2/2，beneficial 1/1，unexpected 0，critical 0；全部 model-valid。两个严格失败均保留最终状态门槛不足，不能因商用功能通过而改成严格通过。

上述历史存档没有保存后来冻结的 message clock；保持历史原上下文，不注入 9 月时钟，因此仅描述比较，不是完全相同输入的因果 A/B。相关历史口径审计为 `D:/dev/MAOS/gmagent-o29-20260914/reports/CAL_20260912_HISTORICAL95_SCORING_AUDIT.md`。

本计划已有的 `historical_V696_CAL20260912` 列来自 `gmagent-calibration-20260912/evaluation_runs_calibration_20260912_v696_full119/20260912T055523Z_322142b4`，是近期校准保存结果，可覆盖选中12例，但不是 8 月原始历史最佳，更不是本次 OFF。历史参考不能补足本轮 legacy5 全部缺测的事实。
