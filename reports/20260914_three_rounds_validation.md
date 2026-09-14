# 三轮迭代交付记录（2026-09-14）

基线提交：480a4bc3。用户明确授权先修订“注入错误模型输出却要求后端纠正”的 pytest，再执行三轮代码迭代。不改通用意图、不切默认协议、不重启服务，不改冻结语言数据、基线或历史报告。

## 前置：测试契约修订（不是产品收益）

46 个测试函数逐项审查，原函数和理由保存在 20260914_three_rounds_test_contract_review.json；错误提案不执行替代动作，正确提案仍验证真实前轮、待办和 CAS。没有删除测试或 xfail。

全量结果：2697 passed / 46 failed / 3 skipped（原来 2579 / 164 / 3，总数 2746 不变）。118 个节点转绿来自用户授权的契约修订，不能计为模型或产品改善。

冻结门禁仍失败：core 86/99、boundaries 91/93、历史专项 28/28；既有两个能力场景仍未执行。没有扩大豁免。

重新实测同一 core 集：legacy 65/99，typed_repair 75/99，各 27 段/99 轮、单次重复、推荐桩/Mock 创建。legacy 有 7 次 timeout/4 次 provider_error，typed 有 6 次 timeout/4 次 provider_error；仅作为本次观测基线，不能直接与上次三重复测评作因果比较。P95 分别 3272/3273 ms（整轮观测含框架开销）。

原始证据：20260914_three_rounds_contract_full.xml、20260914_three_rounds_contract_gate.json、20260914_three_rounds_baseline_legacy.json、20260914_three_rounds_baseline_typed_repair.json。

## 代码迭代

### 第一轮：执行完整性与名单保护

修复通用“名单不动/留着”未保护 Agent 的漏洞；纯真人保护仍允许调整 Agent。旧反馈模型漏报明确预算修改时整批拒绝，不能只执行角色要求。目标与上限冲突返回两项实际数值和未执行声明，不改写模型目标。

专项 96/96；全量 2715 passed / 43 failed / 3 skipped（增加 15 个安全测试）。原失败中 2 项名单保护由代码修复，另 1 项预算部分成功断言改为拒绝且状态不变；后者属于契约修订，不计入语义准确率收益。冻结门禁仍为 core 86/99、boundaries 91/93、历史专项 28/28，未通过。

真实 typed_repair core 单次 86/99 轮、20/27 段，P95 2253 ms；77 次语义请求、87 次实际尝试（10 次重读），input/output 241620/10768 tokens。本轮没有 provider_error/timeout，而本次基线存在这些错误，因此 75→86/99 不是可归因的代码提升。无越权落库、无意外建群；推荐和 IM 创建仍使用桩。

证据：20260914_three_rounds_r1_safety.xml、r1_full.xml、r1_gate.json、r1_typed_repair.json（均带相同日期与 three_rounds 前缀）。

### 第二轮：原生身份回答与总时限

新增 typed answer_identity(question,candidate,evidence)，绑定当前作用域/版本/人选；校验与落库各检查一次。保留原模型动作，不把 replace/ambiguous 改成 add。候选裁剪优先当前追问，完整名录负责唯一性验证。支持“测试那个”等短回答，旧 people/add 与 legacy 协议继续兼容。没有新增 HTTP 入口或修改默认协议。

最多一次语义重读共用首次调用总时限；明确数量冲突与来源保护冲突不再重读。每次尝试记录独立决策审计与用量，超时不重试、不落库。

专项 181/181；全量 2745 passed / 43 failed / 3 skipped（新增 30 个测试，原失败节点未增加）。冻结门禁未变。

真实 typed_repair：core 87/99 轮、19/27 段，P95 1695 ms；77 次请求/81 次尝试，4 轮重读，1 次 timeout、1 次 schema_invalid，已知 input/output 225717/9741。core 比第一轮多通过 1 轮但完整对话少通过 1 段，不能只看总分。followup 35/38 轮、6/8 段，P95 1593 ms，13 次请求/14 次尝试、41483/1647 tokens；身份回答用例通过，暂停误解及其下游影响、假设提问与旧路由金标差异尚在。两套均无越权落库、无意外建群，非真实 IM 验收。

证据：20260914_three_rounds_r2_targeted_final.xml、r2_full.xml、r2_gate.json、r2_core_typed.json、r2_followup_typed.json（后四个均带相同日期与 three_rounds 前缀）。

### 第三轮：旧契约收口、接入错误与测评观测

补审 33 个测试函数（原函数/理由另存 r3_contract_review）；其中包含一次性修正初始 fixture，使评测器/CAS/数量复用测试不再依赖自动放宽上限。保留原非法提案拒绝对照，不改冻结语言集。加入准备错误 FormationPreparationError，超时/供应商失败/非法提案不再作为不透明异常提供给 Python 适配方，也不回退成规则推荐。HTTP 封装仍需主干宿主适配。

typed schema 拒绝单独 defer，Prompt 区分人的核对理由与真正查询，不后处理改成 pause。修复 clear_target 未列入数量缓存复用条件的问题；正确明确“撤回目标并降低上限”不再额外解释用途。新增执行校验逐次统计及未调用/用量未知分离，不能把 schema 合法等同于意图正确。

最终全量 **2791 passed / 8 failed / 3 skipped，总数2802**。旧总数2746，本轮新增56测试全部通过。通过节点增加212，其中154来自契约相关修订（118+1+35），2来自第一轮旧名单用例的直接代码修复，56为新增用例；不能把212说成产品修复数量。clear_target缓存复用是真实发现并修复的问题，其正例也经历契约修订，保守不另计入旧失败归因。

冻结门禁仍失败：core86/99、boundaries91/93、历史专项28/28；两项边界场景仍因评测器未支持跳过，跳过不算通过。没有改金标、接受新基线、删测或加xfail。

| 最终真实模型集 | 严格逐轮 | 完整对话 | P95整轮 | 语义请求/实际尝试 |
| --- | --- | --- | --- | --- |
| typed_repair core，3次 | 256/297（86.20%） | 58/81 | 2273ms | 231/263 |
| typed_repair followup，3次 | 107/114（93.86%） | 20/24 | 1216ms | 36/37 |
| typed_repair execution，3次 | 46/48（95.83%） | 22/24 | 1392ms | 33/35 |
| legacy core，1次 | 73/99（73.74%） | 13/27 | 1469ms | 77/77 |

typed core已知input/output=762367/32290，1次调用用量未知，另66轮根本未调用；1次timeout、1次schema_invalid。首轮被宿主执行校验接受187/231；44轮拒绝，17轮经重读变为校验接受，仍不等于语义金标通过。followup用量112087/4391，execution100809/4621；legacy138311/9750。调用外框架开销计入表中P95，不能当供应商单次耗时或真实IM端到端时延。

比较上轮已有同集三重复v5：core258→256/297，完整段60→58/81，P95 2247→2273ms；同轮配对7改善/9退化，**整体没有提升**。followup仍107/114，完整段19→20/24，P95 1478→1216ms，4改善/4退化。与本次最初遭遇多次供应商故障的基线相比变好不能全部归因代码。第一轮→第二轮3改善/2退化；第二轮→第三轮仅比较repeat1，3改善/4退化。详见paired_comparison.json。

### 剩余问题与失败披露

1. **8个pytest仍失败**：旧60段回放与两个CLI聚合测试（3）；冻结门禁聚合（1）；初始mock评测/目录前置出现 unknown_model_reference（2）；冻结单轮/模拟器数量语料聚合（2）。没有把这些改为“允许失败”。
2. 核心失败主要集中在legacy上限3与目标4/5、降低上限时保留旧目标的契约差异，以及数量基数、更多方案、选择/暂缓的模型误解。新草稿default来源已不被默认3阻塞，但旧来源不能自动迁移为default。冻结旧案例不会随本次断言迁移改变。
3. followup的7失败中，3次“如果选季晨-测试会怎么样”被模型识别为只读query，而旧金标要求澄清；另一次身份回答重复输出两个操作，第二个用了通用问题ID而非iq ID，重读仍错，原子拒绝后污染后续3轮。**没有丢掉错误兄弟动作强行执行。** 下一步应收紧模型可引用问题ID空间与重复指代表达，不靠后处理补救。
4. execution两次失败仍是“加人/查名单/不创建”复合操作与defer理解/证据绑定不稳；未提前创建。
5. core严格口径记录2次false_mutation，legacy记录1次：均为只新增不可执行数量待办及关联revision/问题元数据，businessFieldsChanged=[]、unauthorizedStateFields=[]。既有兼容口径会分别变成258/297及74/99；本报告保留严格分数，不用兼容分数覆盖失败。没有观察到错误人数/名单落库或意外创建，但不是零风险证明。
6. 所有真实结果均为公开合成开发集、真实小解析LLM、推荐器桩与Mock创建、临时SQLite。未做真实IM、生产通讯录、盲测、负载与真实推荐器全链路验收。没有切默认协议、重启/部署任何服务。

### 复现与交付

主要命令在隔离交付worktree执行：

```powershell
$taskTests = @(rg --files tests -g 'test_participant*.py' -g 'test_group_formation*.py' -g 'test_group_provisioning*.py')
python -X utf8 -m pytest $taskTests -q --junitxml=reports/20260914_three_rounds_r3_full_final.xml
python -X utf8 scripts/check_group_formation_regressions.py --output reports/20260914_three_rounds_r3_gate.json
python -X utf8 scripts/evaluate_participant_conversations.py --cases group_formation_eval/conversations_core_v1.json --live --parser-protocol typed_repair --env-file <本机.env绝对路径> --concurrency 2 --repeat 3 --output <新报告路径>
```

全量历史候选结果均保留；r1_targeted曾有测试参数命名/作用域候选错误，r2_targeted曾有新测试审计枚举断言错误，均已在随后final专项解决；r3_integration暴露clear_target缓存漏项，已修复并通过55项对应测试。不是通过改冻结期望掩盖失败。

Git：测试迁移eff8b074、第一轮d538dbcb、第二轮35cea132、第三轮1896d5e5均已提交并推送。期间GitHub HTTPS多次连接失败、连接器无法访问仓库，保留本地提交后重试；最终网络恢复，git ls-remote确认交付分支指向1896d5e55f78615295ee602a179172435172fe52。本段同步回执为随后文档提交，不改变已测代码。没有强推或覆盖他人提交。

本轮38项代码/测试/文档已同步回当前主工作区。回写前核对既有文件与交付基线一致，仅应用本轮差异；主工作区未提交的通用意图、可视化等修改保留。主工作区专项110/110通过，冻结门禁与交付worktree相同。主工作区证据为20260914_three_rounds_main_safety.xml与main_gate.json（后者带相同日期/three_rounds前缀）。未重启运行服务。
