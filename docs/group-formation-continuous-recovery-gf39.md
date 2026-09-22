# GF39：失败查询不制造建群待办

2026-09-22。本轮不新增 API，不改变 GF38 的卡片唯一创建入口，不改默认模型、提示词、schema、1024 输出预算、3 秒时限或零重试策略。

## 修复的边界

既有 query 协议允许 `value=null`、单个正整数或非空正整数数组。以前编译器接受单整数，但失败只读判断只承认数组：合法查询不存在的方案时，`99` 会错误产生 opaque 待办，而 `[99]` 不会。这个待办会改变草稿版本并阻塞后续卡片。

现在两种合法表示遵循相同的客观协议：查询失败仍保留原始提案、拒绝原因、空执行记录，并返回澄清；不追加业务待办，不续期，不修改持久草稿。成功与否和是否修改草稿是不同维度，“不写入”不等于查询成功或模型理解正确。

空数组、负数、布尔、字符串编号、混合类型以及不完整提案不能证明符合纯查询协议。未知失败继续保留 opaque 原文。修改与查询的混合批次失败仍整体拒绝、保留未完成要求，不能丢掉错误操作只执行前缀。

## 连续流程

1. 查询不存在的方案：返回未执行解释，当前草稿保持原版本。
2. 用户继续查询或编辑：基于同一份真实持久状态继续。
3. 原有真正待办不会被查询清除、替换或重建 ID；必须通过明确关联的解决/撤回操作处理。
4. 就绪草稿只能在卡片点击后创建；身份、数量、权限、版本和未完成要求校验保持不变。

不扫描或自动清理旧用户会话：历史错误待办不能仅凭自由文本被后台认定可删除。生产历史数据迁移需要单独审查和授权。

## 测评与接入影响

- 同步同一建群包即可，不需要改通用意图识别或新增宿主接口。部署/重启不是本次代码同步的一部分。
- 固定提案测试证明执行层修复，不用于声明语言准确率。测试同时验证完整持久快照、revision/TTL、旧待办来源和 ID、原始提案、卡片实际注册名单。
- 新卡片契约连续测评保留历史原句、初态和旧报告，另列语言零注册、原始 create 意图、独立卡片事件和实际注册载荷；不能把错误 create 被门禁拦住当成语义正确。
- 无完整原始语义金标的全量语料不报告完整 rawSemanticAccuracy。部分名称/用途 oracle、未调用模型的快捷路径、首次失败和后续失败分别披露。
- 旧冻结门禁保持原定义，不能为了卡片新契约或本次修复覆盖旧失败。最终成绩及限制以本轮验证报告为准。

相关设计：[GF38 卡片接入](group-formation-card-confirmation-gf38.md)、[工程约束](group-formation-regression-contracts.md)。

## 可复用的测评工具

`scripts/evaluate_participant_card_continuations_gf39.py`以独立迁移清单加载8组旧连续语料，追加预定义卡片事件；普通语言不绕过生产场景入口。支持`--root`对照只读业务快照、`--repeat`重复次数、`--live`真实小解析、`--inventory-only`导出迁移审计。报告已存在时拒绝覆盖，不能自动接受新基线。

```powershell
python scripts/evaluate_participant_card_continuations_gf39.py --repeat 1 --output reports/gf39-new-offline-run.json
python scripts/analyze_participant_continuations_gf39.py --before reports/20260922_gf39_card_baseline_live_v1.json --after reports/20260922_gf39_card_candidate_live_v1.json --output reports/gf39-new-paired-analysis.json
```

对照工具校验语料、评分器、配置和运行结束冻结证据，报告逐轮通过/失败交换、首错、已失败轮风险变化、模型输入三哈希、已知与未知token；不重打原始分数。`scripts/compare_participant_pytest_gf39.py`对比JUnit，单列新增、移除与旧用例状态变化，不把新测试数量当作修复收益。

新增`conversations_query_recovery_gf39_20260922_v1.json`包含4段13轮语言和2个仅用于固定非法协议的负例，后者不得计入真实模型分母。完整结果与未解决问题见[验证报告](../reports/20260922_gf39_validation.md)。GF39仅为开发候选：旧门禁仍失败，真实连续测试仍有逐例退化，不能据此通过商用验收。
