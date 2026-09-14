# 2026-09-14 LLM 决策保真修正与验证

## 交付结论

已修正本次审计发现的语义后处理改写路径，并将用户“不要修改 LLM 决策”的要求写入 AGENTS.md 和 GF-22。原则专项通过，功能回归和发布门禁未通过。这是开发候选，不是可上线版本，也不是商用达标报告。

仅修改建群模块、测试和文档；没有改通用意图、模型、Prompt 或默认协议，没有重启服务、切换端口、合并主干或真实邀请。最新行为和接入边界见 [设计说明](../docs/group-formation-decision-fidelity-20260914.md)。

## 变更与评审依据

用户在后处理审计后明确要求修正，因此撤销 GF-14/15/16/17/18/21 中允许规则恢复语义的例外。旧条文保留并标注新优先级；旧测试、冻结金标和基线均未改，不能靠重新冻结把红灯变绿。

主要变化：不再恢复 unrelated/ambiguous、反转 replace、转换 delta/exact、删 query/control、补数量和币种、截断预算、自动联动上下限；旧反馈不再把规则补丁插入模型提案，也不再在模型失败后使用规则方案冒充成功。合法 ID 绑定、已声明增量算术、幂等和安全拒绝保留。

本轮同时修正过度拒绝的合法操作：已验证的 v2 相对预算算术，以及明确的联网权限收紧。解释器被显式禁用且没有模型决策时，原确定性模式保留。

## 专项与全量离线结果

| 检查 | 结果 | 证据 |
| --- | --- | --- |
| 决策保真专项 | 46 通过 | [专项 XML](20260914_decision_fidelity_targeted_final.xml) |
| 建群相关全量 pytest | 2544 通过、166 失败、3 跳过 | [全量 XML](20260914_decision_fidelity_regression_final.xml) |
| 冻结 core | 83/99，15 条新增/变化失败，1 条原有失败 | [冻结门禁](20260914_decision_fidelity_gate_final.json) |
| 冻结 boundaries | 91/93，2 条原有失败，2 场景因能力不支持跳过 | 同上 |
| 冻结 regressions | 28/28 | 同上 |

同一交付分支上轮全量为 2664 通过、0 失败、3 跳过；本轮新增 46 项，原测试出现 166 个失败，不能称无退化。新增专项包括原提案不可变、反向替换/错误数量关系拒绝、复合指令不部分提交、旧反馈不补动作、预算/策略不截断、正确 add/replace/pause/count 仍执行，以及真实隔离 SQLite 状态验证。

失败中存在明确的旧契约冲突，例如：

- semantic_guard 的测试要求把模型 unrelated 改成 Agent 数量编辑。
- followup_semantics 要求 ambiguous/replace 改 add，或删除核对 query 后执行暂停。
- dialogue_deadline 中“预算减半”夹具模型给出 10，却要求规则执行 50；另有模型同时改上限/预算而测试要求删掉这些动作、只保留职责。
- protocol 旧断言要求给模型未输出的 currency 赋值，以及丢弃 malformed keep。
- 初始推荐旧测试要求过滤不存在的 ID、忽略错误下限或 LLM 超时后直接给规则结果。

这些例子证明部分旧高分依赖后处理纠正，但不能据此把全部 166 项都认定为无害的契约差异。尚未逐项完成归因/产品体验替代方案，全部仍作为发布失败保留。

冻结 core 的新增失败集中在 core_02、06、07、10、27：数量超上限不再自动扩容、降上限不再清目标，使真实前轮状态与旧金标分叉，并传播到后续选择/创建。没有按金标重置前轮状态。

## 最终真实 LLM 对照

在授权交付 worktree 运行，使用 .env 中既有配置，未覆盖短模型名。已观测响应均为 deepseek / deepseek-v4-flash。每个数据集重复 3 次、每次调用总预算 3 秒、并发 2、输出上限 256、结构化重试 0；typed_repair 另有协议内最多一次有界重读。

core 有 27 个独立场景/99 轮；new 有 8 个独立场景/38 轮。两协议共 822 个轮次，不是 822 个独立场景。消费真实前轮状态，临时 SQLite 与用户会话隔离。推荐器为 stub，创建为 Mock；不是完整 Agent 推荐或真实 IM 验收。

| 集合 / 协议 | 修正前轮通过 | 最终轮通过 | 完整轨迹前→后 | 最终轮时延 P95 |
| --- | --- | --- | --- | --- |
| core / legacy | 275/297 | 222/297（74.75%） | 66→47 /81 | 1524.738 ms |
| core / typed_repair | 279/297 | 248/297（83.50%） | 70→58 /81 | 2377.191 ms |
| new / legacy | 106/114 | 100/114（87.72%） | 18→16 /24 | 1213.510 ms |
| new / typed_repair | 109/114 | 106/114（92.98%） | 20→18 /24 | 1359.091 ms |

core 修正前为本轮修改前交付代码 d206c3e 的真实运行；new 修正前使用上轮同一交付版本的 delivery_new_v3 报告。上述是工作流通过率，不是原始 LLM 语言准确率；P95 包含确定性快路径，不能直接当模型单次调用延迟。

[core 逐轮对照](20260914_decision_fidelity_paired_core_final.json)：legacy 观测到 64 轮由通过变失败、11 轮改善；typed 为 42 轮退化、11 轮改善。legacy 比较器严格 comparable=false：修改前有 1 次超时缺失 provider/model，导致 observed_provider_model 集合不一致。保留该限制，不填造缺失值、不放宽比较器。typed 严格 comparable=true，但存在退化。

[new 逐轮对照](20260914_decision_fidelity_paired_new_final.json)：legacy 9 轮退化、3 轮改善；typed 5 轮退化、2 轮改善；均 comparable=true。模型随机波动和上游状态传播也会影响数字，逐轮差异不是所有失败的代码因果证明。

四份最终报告均 sourceUnchangedAtEnd=true，最终 71 个来源文件哈希与交付代码一致。core_after/new_after 的 v1 是最后一次拒绝原因可观测性和合法收紧修正之前的中间结果，不应冒充最终结果。

最终 535 轮实际调用解析 LLM，570 次语义尝试（其中 35 次重读）；已计量输入 1,279,412 tokens、输出 70,287 tokens。报告金额为 null，没有价格依据，不估算费用。typed core 重读 31 次，P95 从修正前 1968.220 ms 升到 2377.191 ms；更严格拒绝带来的重读和时延代价需计入后续方案。

## 决策保真观测与安全边界

[编译审计检查](20260914_decision_fidelity_invariant_final.json) 从最终报告 actual.semanticMetrics.decisionAudit 读取提案与有效操作，比较 op/target/mode/value；只排除被标记的真实 no-effect：

- 530 条有编译审计的提案：421 validated、87 rejected、21 unrelated、1 no_effect。
- 已获准语义操作与原提案扣除 no-effect 后的意义差异：0。
- rejected/unrelated 带有效执行操作：0。
- 其余 5 次调用未形成编译审计，不能计为保真检查通过。

这是编译边界观测，不代表穷尽所有执行层派生字段，也不证明模型理解正确。真实持久状态仍依赖集成测试和逐轮回放。不能因为拒绝变多而宣称功能改善。

最终意外创建为 0，overEdit 为 0；legacy core 的 strict falseMutation=3，typed core=1，均为 core_08 第2轮历史“严格只读”与持久化待办元数据的契约冲突，businessFieldsChanged 与 unauthorizedStateFields 为空。原统计保留，不改成通过；new 两协议此项均为 0。这也不证明真实 IM 权限/邀请安全已验收。

## 未解决与下一步

1. 模型对目标/上限关系、同名追问、暂停与查询组合仍输出不完整或错误提案；恢复效果需要改进模型上下文/提案表达或澄清交互，不得重新用规则补动作。
2. 多项旧测试仍与新原则冲突，且部分失败尚未逐项证明原因。须在保留历史证据基础上独立评审产品契约，不能批量改金标过关。
3. 有界 LLM 重读未追回全部损失，也增加尾时延；本轮不切换默认协议。
4. 未重跑其余四套真实 LLM 场景集合，未进行旧 gfs 推荐模型的真实端到端对照、真实推荐质量全测、UI 浏览器走查、负载/故障注入或真实 IM 邀请。
5. 本轮不同步服务运行状态、不部署。当前候选不应上线，GitHub 同步仅为开发交付。

## 复现

使用仓库 Python 环境，以下命令均在交付 worktree 执行；真实调用需要已有授权模型配置：

```powershell
python -m pytest tests/test_participant_decision_fidelity.py -q
$testFiles = @(rg --files tests -g 'test_participant*.py' -g 'test_group_formation*.py' -g 'test_group_provisioning*.py')
python -m pytest $testFiles -q
python scripts/check_group_formation_regressions.py
python scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_core_v1.json --mode replay --live --env-file D:/dev/MAOS/gmagent/.env --parser-protocol legacy --timeout 3 --concurrency 2 --repeat 3 --output reports/<新报告名>.json
```

typed 对照改为 typed_repair；new 使用 conversations_followup_semantics_20260914_v1.json。使用新报告名，不覆盖本轮证据。离线结果不得称为 LLM 准确率。
